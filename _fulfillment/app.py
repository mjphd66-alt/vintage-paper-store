"""WSGI app for one Waffo Pancake store and environment per deployment."""
from dataclasses import dataclass, replace
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time
from urllib.parse import urlsplit

from flask import Flask, abort, redirect, render_template, request, send_file
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.exceptions import HTTPException

from gen_site import BUNDLE_ID, BUNDLE_PRICE, PACKS, SITE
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
    offers = offers_for(mode)
    provider = Pancake(os.environ["WAFFO_MERCHANT_ID"],
                       private_path("WAFFO_PRIVATE_KEY_FILE").read_bytes(),
                       private_path("WAFFO_WEBHOOK_KEY_FILE").read_bytes())
    secret = private_path("DELIVERY_SECRET_FILE").read_bytes()
    if len(secret) < 32:
        raise ValueError("Use at least 32 random bytes")
    tickets = URLSafeTimedSerializer(secret, salt=f"printables-{store}-{mode}")
    files = private_path("DELIVERY_FILES") / mode
    state = private_path("DELIVERY_STATE")
    if not files.is_dir() or files.is_symlink() or files.resolve().is_relative_to(ROOT):
        raise ValueError("Missing private files")
    file_map = {}
    for pack in PACKS:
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
        return {"help_url": SITE + "terms.html#contact"}

    @app.after_request
    def private(response):
        response.headers.update({
            "Cache-Control": "private, no-store", "Referrer-Policy": "strict-origin",
            "X-Robots-Tag": "noindex, nofollow, noarchive", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                                       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
        })
        return response

    @app.errorhandler(HTTPException)
    def message(error):
        return render_template("receipt.html", status="error"), error.code

    @app.post("/buy/<sku>")
    def buy(sku):
        if request.headers.get("Origin") != shop:
            abort(403)
        offer = offers.get(sku)
        if offer is None:
            abort(404)
        ref, browser = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
        try:
            session, url = provider.start(offer.product, ref, f"{public}/receipt/{ref}")
            ledger.register(ref, session, hashlib.sha256(browser.encode()).hexdigest(),
                            sku, offer, int(time.time()))
        except (ProviderError, sqlite3.Error):
            abort(503)
        response = redirect(url, code=303)
        response.set_cookie("__Host-vpc-" + ref, browser, secure=True, httponly=True,
                            samesite="Lax", path="/", max_age=ACCESS_SECONDS + SESSION_LIFETIME)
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
            ledger.receive(event, now)
        except (ValueError, sqlite3.IntegrityError):
            return "", 400
        except sqlite3.OperationalError:
            return "", 503
        return "", 200

    def owned(ref):
        cookie = request.cookies.get("__Host-vpc-" + ref, "")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{32}", ref):
            abort(404)
        row = ledger.lookup(ref)
        if not row or not secrets.compare_digest(row["browser"], hashlib.sha256(cookie.encode()).hexdigest()):
            abort(404)
        if row["blocked"] or (row["granted"] and time.time() >= row["granted"] + ACCESS_SECONDS):
            abort(410)
        return row

    @app.get("/receipt/<ref>")
    def receipt(ref):
        row = owned(ref)
        if not row["granted"]:
            return render_template("receipt.html", status="pending"), 202
        links = [(OFFERS[n].title.removesuffix(" · Printable Pack"),
                  tickets.dumps([ref, row["payment"], n])) for n in OFFERS[row["sku"]].files]
        return render_template("receipt.html", status="ready", links=links, ref=ref)

    @app.post("/file/<ref>")
    def download(ref):
        if request.headers.get("Origin") != public:
            abort(403)
        row = owned(ref)
        if not row["granted"]:
            abort(403)
        try:
            owner, payment, number = tickets.loads(request.form.get("ticket", ""), max_age=TICKET_SECONDS)
        except (BadData, ValueError, TypeError):
            abort(410)
        if (owner != ref or payment != row["payment"]
                or number not in OFFERS[row["sku"]].files):
            abort(403)
        path = file_map[number]
        if path.is_symlink() or not path.is_file() or path.resolve().parent != files.resolve():
            abort(503)
        return send_file(path, mimetype="application/pdf", as_attachment=True, etag=False,
                         conditional=False, download_name=f"Vintage-Paper-{number}.pdf")

    return app
