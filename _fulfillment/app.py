"""WSGI app for one Waffo Pancake store and environment per deployment."""
from dataclasses import dataclass, replace
from decimal import Decimal
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit
from zipfile import is_zipfile

from flask import Flask, abort, redirect, render_template, request, send_file, url_for
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.exceptions import HTTPException

from gen_site import BUNDLE_ID, BUNDLE_PRICE, PACKS
from .ledger import Ledger
from .pancake import Pancake, ProviderError, SESSION_LIFETIME

ROOT = Path(__file__).resolve().parents[1]
ACCESS_SECONDS = 24 * 3600
TICKET_SECONDS = 600


@dataclass(frozen=True)
class Offer:
    product: str
    title: str
    price: Decimal
    files: tuple[str, ...]


OFFERS = {p.number: Offer(p.product_id, p.name + " · Printable Pack", p.price, (p.number,))
          for p in PACKS}
OFFERS["bundle"] = Offer(BUNDLE_ID, "Vintage Printables Complete Collection · 9 Packs",
                         BUNDLE_PRICE, tuple(OFFERS))


def origin(value):
    parts = urlsplit(value)
    if not (parts.scheme == "https" and parts.hostname and not parts.username
            and value == "https://" + parts.netloc and re.fullmatch(r"[A-Za-z0-9.-]+(:\d+)?", parts.netloc)):
        raise ValueError("An HTTPS origin without a path is required")
    return value


def private_path(name):
    path = Path(os.environ[name])
    if not path.is_absolute() or path.resolve().is_relative_to(ROOT):
        raise ValueError("Use an absolute path outside the application tree")
    return path.resolve(strict=True)


def offers_for(mode):
    if mode == "prod":
        return OFFERS
    mapping = json.loads(private_path("WAFFO_TEST_PRODUCTS").read_text(encoding="utf-8"))
    if (not isinstance(mapping, dict) or set(mapping) != set(OFFERS)
            or not all(isinstance(v, str) and re.fullmatch(r"PROD_[A-Za-z0-9]+", v)
                       for v in mapping.values())
            or len(set(mapping.values())) != len(OFFERS)):
        raise ValueError("Expected a unique test product for each SKU")
    return {sku: replace(offer, product=mapping[sku]) for sku, offer in OFFERS.items()}


def create_app():
    mode = os.environ["WAFFO_MODE"]
    store = os.environ["WAFFO_STORE_ID"]
    public = origin(os.environ["DELIVERY_ORIGIN"])
    shop = origin(os.environ["SHOP_ORIGIN"])
    if mode not in {"test", "prod"} or not re.fullmatch(r"STO_[A-Za-z0-9]+", store):
        raise ValueError("Invalid mode or store")
    archives_only = os.environ.get("DELIVERY_ARCHIVES_ONLY") == "1"
    offers = {} if archives_only else offers_for(mode)
    provider = Pancake(os.environ["WAFFO_MERCHANT_ID"],
                       private_path("WAFFO_PRIVATE_KEY_FILE").read_bytes(),
                       private_path("WAFFO_WEBHOOK_KEY_FILE").read_bytes())
    secret = private_path("DELIVERY_SECRET_FILE").read_bytes()
    if len(secret) < 32:
        raise ValueError("Use at least 32 random bytes")
    tickets = URLSafeTimedSerializer(secret, salt=f"printables-{store}-{mode}")
    resume_links = URLSafeTimedSerializer(secret, salt=f"resume-{store}-{mode}")
    files = private_path("DELIVERY_FILES") / mode
    state = private_path("DELIVERY_STATE")
    if not files.is_dir() or files.is_symlink() or files.resolve().is_relative_to(ROOT):
        raise ValueError("Missing private files")
    file_map = {}
    for pack in (() if archives_only else PACKS):
        path = files / f"pack-{pack.number}.pdf"
        if path.is_symlink() or not path.is_file() or path.resolve().parent != files.resolve():
            raise ValueError("Invalid pack file")
        with path.open("rb") as stream:
            if stream.read(5) != b"%PDF-":
                raise ValueError("Invalid pack format")
        file_map[pack.number] = path

    ledger = Ledger(state / f"sales-{mode}.sqlite3", store, mode)
    app = Flask(__name__, static_folder=None)
    app.config.update(MAX_CONTENT_LENGTH=128 * 1024, MAX_FORM_PARTS=4)

    @app.context_processor
    def support():
        return {"help_url": shop + "/terms.html#contact", "shop_url": shop + "/"}

    @app.after_request
    def private(response):
        response.headers.update({
            "Cache-Control": "private, no-store", "Referrer-Policy": "strict-origin",
            "X-Robots-Tag": "noindex, nofollow, noarchive", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                       "form-action 'self' https://pancake.waffo.ai https://checkout.waffo.ai; "
                                       "frame-ancestors 'none'; base-uri 'none'",
        })
        return response

    @app.errorhandler(HTTPException)
    def message(error):
        return render_template("receipt.html", status="error"), error.code

    def archive_bytes(release):
        # Read a bounded snapshot, verify it and serve those exact bytes.
        if (not release or not re.fullmatch("[0-9a-f]{64}", release["sha256"])
                or not 22 <= release["byte_count"] <= 8388608):
            abort(410)
        path = files / (release["sha256"] + ".zip")
        try:
            if (files.is_symlink() or path.is_symlink() or not path.is_file()
                    or path.resolve().parent != files or path.stat().st_size != release["byte_count"]):
                abort(503)
            with path.open("rb") as stream:
                data = stream.read(release["byte_count"] + 1)
        except OSError:
            abort(503)
        if (len(data) != release["byte_count"] or hashlib.sha256(data).hexdigest() != release["sha256"]
                or not data.startswith(b"PK\x03\x04") or not is_zipfile(BytesIO(data))):
            abort(503)
        return data

    def archive_paid(row):
        return (row["granted"] and row["payment"] and row["checkout_order"]
                and row["checkout_order"] == row["paid_order"]
                and type(row["tax_cents"]) is int and row["tax_cents"] >= 0
                and row["charged_cents"] == int(Decimal(row["usd"]) * 100) + row["tax_cents"])

    def archive_claim(row, release):
        binding = [row["sku"], release["revision"], release["sha256"], release["byte_count"], release["filename"]]
        return [row["ref"], row["payment"], "zip", hashlib.sha256(json.dumps(binding).encode()).hexdigest()]

    def current(row, include_blocked=False):
        deadline = (row["granted"] or row["created"]) + ACCESS_SECONDS
        if not row["granted"]:
            deadline += SESSION_LIFETIME
        return (include_blocked or not row["blocked"]) and time.time() < deadline

    def browser_matches(row):
        cookie = request.cookies.get("__Host-vpc-" + row["ref"], "")
        return secrets.compare_digest(row["browser"], hashlib.sha256(cookie.encode()).hexdigest())

    def purchases(include_blocked=False):
        # No customer lookup. Only consider receipts that this browser can prove it owns.
        refs = [key.removeprefix("__Host-vpc-") for key in request.cookies
                if re.fullmatch(r"__Host-vpc-[a-zA-Z0-9_-]{32}", key)]
        return [row for row in ledger.recent(refs[:100])
                if current(row, include_blocked) and browser_matches(row)]

    @app.get("/purchases")
    def library():
        return render_template("receipt.html", status="library", purchases=purchases())

    def previous_checkout(sku, retry):
        pending = None
        for row in purchases(include_blocked=True):
            if row["sku"] != sku and not (sku in OFFERS and row["granted"] and row["sku"] == "bundle"):
                continue
            if row["blocked"]:
                if row["sku"] == sku:
                    abort(409)
                continue
            if row["granted"] or row["paid_order"] or row["checkout_order"] or row["review"]:
                return row
            if pending is None:
                pending = row
        if pending and retry == pending["ref"] and can_restart(pending):
            return None
        return pending

    def can_restart(row):
        return (row["expired_at"] is not None and not row["restart_ref"] and not row["review"]
                and not row["paid_order"] and not row["checkout_order"] and not row["payment"]
                and not row["granted"] and not row["blocked"])

    def resume_url(row):
        if (row["review"] or row["paid_order"] or row["checkout_order"] or row["payment"]
                or row["expired_at"] is not None or time.time() >= row["created"] + SESSION_LIFETIME):
            return None
        token = request.cookies.get("__Host-continue-" + row["ref"], "")
        try:
            ref, url = resume_links.loads(token, max_age=SESSION_LIFETIME)
        except (BadData, ValueError, TypeError):
            return None
        return url if ref == row["ref"] else None

    @app.post("/buy/<sku>")
    def buy(sku):
        retry = request.form.get("restart")
        if request.headers.get("Origin") != (public if retry else shop):
            abort(403)
        archive = ledger.listed(sku) if re.fullmatch("arc-[a-z][a-z0-9-]{0,39}", sku) else None
        offer = offers.get(sku)
        if archive:
            if archive["product"] in {item.product for item in offers.values()}:
                abort(503)
            offer = Offer(archive["product"], archive["title"], Decimal(archive["usd"]), (sku,))
        if offer is None:
            abort(404)
        if retry:
            prior = owned(retry)
            if (prior["sku"] != sku or not can_restart(prior) or prior["product"] != offer.product
                    or prior["title"] != offer.title or prior["usd"] != str(offer.price)
                    or (archive and ledger.pinned(prior) != archive)):
                abort(409)
        previous = previous_checkout(sku, retry)
        if previous is not None:
            return redirect(url_for("receipt", ref=previous["ref"]), code=303)
        if archive:
            archive_bytes(archive)
        ref, browser = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        try:
            if retry and not ledger.claim_restart(prior, ref):
                abort(409)
            session, url = provider.start(offer.product, ref, f"{public}/receipt/{ref}",
                                          revision=archive["revision"] if archive else None)
            ledger.register(ref, session, hashlib.sha256(browser.encode()).hexdigest(),
                            sku, offer, int(time.time()), archive, retry)
        except (ProviderError, sqlite3.Error):
            abort(503)
        response = redirect(url, code=303)
        response.set_cookie("__Host-vpc-" + ref, browser, secure=True, httponly=True,
                            samesite="Lax", path="/", max_age=ACCESS_SECONDS + SESSION_LIFETIME)
        # Keep the original validated provider URL only for this checkout's lifetime.
        response.set_cookie("__Host-continue-" + ref, resume_links.dumps([ref, url]),
                            secure=True, httponly=True, samesite="Lax", path="/",
                            max_age=SESSION_LIFETIME)
        return response

    @app.post("/events")
    def events():
        if not request.is_json:
            abort(415)
        raw = request.get_data()
        now = int(time.time())
        try:
            event = provider.verify(raw, request.headers.get("X-Waffo-Signature", ""), now)
        except (ValueError, RecursionError):
            return "", 401
        try:
            status = ledger.receive(event, now)
        except (ValueError, sqlite3.IntegrityError):
            return "", 400
        except sqlite3.OperationalError:
            return "", 503
        return "", status

    def owned(ref):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{32}", ref):
            abort(404)
        row = ledger.lookup(ref)
        if not row or not browser_matches(row):
            abort(404)
        if not current(row) or (not row["sku"].startswith("arc-") and row["sku"] not in offers):
            abort(410)
        return row

    @app.get("/receipt/<ref>")
    def receipt(ref):
        row = owned(ref)
        archive = row["sku"].startswith("arc-")
        if archive:
            release = ledger.pinned(row)
            if not release:
                abort(410)
            if row["granted"]:
                if not archive_paid(row):
                    abort(410)
                archive_bytes(release)
                if not current(row) or ledger.pinned(row) != release:
                    abort(410)
                token = tickets.dumps(archive_claim(row, release))
                return render_template("receipt.html", status="ready", ref=ref, sale=row,
                                       archive=release, links=[(release["filename"], token)])
        if not row["granted"]:
            review = row["review"] or (archive and release["state"] != "listed")
            return render_template("receipt.html", status="review" if review else "pending", sale=row,
                                   resume=None if review else resume_url(row), restart=not review and can_restart(row),
                                   timed_out=time.time() >= row["created"] + SESSION_LIFETIME), 202
        links = [(OFFERS[n].title.removesuffix(" · Printable Pack"),
                  tickets.dumps([ref, row["payment"], n])) for n in OFFERS[row["sku"]].files]
        return render_template("receipt.html", status="ready", links=links, ref=ref, sale=row)

    @app.post("/file/<ref>")
    def download(ref):
        if request.headers.get("Origin") != public:
            abort(403)
        row = owned(ref)
        if not row["granted"]:
            abort(403)
        try:
            value, issued = tickets.loads(request.form.get("ticket", ""), max_age=TICKET_SECONDS,
                                          return_timestamp=True)
        except (BadData, ValueError, TypeError):
            abort(410)
        if row["sku"].startswith("arc-"):
            release = ledger.pinned(row)
            if not release or not archive_paid(row):
                abort(410)
            if value != archive_claim(row, release):
                abort(403)
            data = archive_bytes(release)
            fresh = owned(ref)
            if (time.time() >= issued.timestamp() + TICKET_SECONDS or fresh["payment"] != row["payment"]
                    or not archive_paid(fresh)
                    or ledger.pinned(fresh) != release):
                abort(410)
            response = send_file(BytesIO(data), mimetype="application/zip", as_attachment=True,
                                 download_name=release["filename"], etag=False, conditional=False)
            ledger.note_response(ref, row["sku"], int(time.time()))
            return response
        if not isinstance(value, list) or len(value) != 3 or row["sku"] not in OFFERS:
            abort(403)
        owner, payment, number = value
        if (owner != ref or payment != row["payment"]
                or number not in OFFERS[row["sku"]].files):
            abort(403)
        path = file_map[number]
        if path.is_symlink() or not path.is_file() or path.resolve().parent != files.resolve():
            abort(503)
        response = send_file(path, mimetype="application/pdf", as_attachment=True, etag=False,
                             conditional=False, download_name=f"Vintage-Paper-{number}.pdf")
        if response.status_code == 200:
            ledger.note_response(ref, number, int(time.time()))
        return response

    return app
