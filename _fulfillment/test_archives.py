"""Offline archive exercises. Use the real application routes and synthetic text only."""
from contextlib import closing
from decimal import Decimal
import hashlib
from io import BytesIO
import os
import secrets
import sqlite3
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from . import test_service as service
from .app import ACCESS_SECONDS, TICKET_SECONDS, create_app
from .receipt_check import inspect_copy, render


def archive_bytes():
    stream = BytesIO()
    with ZipFile(stream, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("note.txt", secrets.token_hex(32))
    return stream.getvalue()


SKU = "arc-orchard"
TITLE = "Example orchard notes"
PRICE = Decimal("4.25")


class Archive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        service.Flow.setUpClass()

    def setUp(self):
        self.flow = f = service.Flow()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.original = archive_bytes()
        self.product = "PROD_fictionalA"
        self.path = self.publish("alpha", self.product, self.original, "listed")

    def execute(self, sql, bindings=()):
        with closing(sqlite3.connect(self.flow.database)) as db, db:
            return db.execute(sql, bindings).fetchall()

    def publish(self, revision, product, data, state="draft", sku=SKU):
        digest = hashlib.sha256(data).hexdigest()
        path = self.flow.root / "test" / (digest + ".zip")
        path.write_bytes(data)
        self.execute("""INSERT INTO archive_releases
            (store,mode,sku,revision,product,title,usd,sha256,byte_count,filename,state)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            ("STO_fixture", "test", sku, revision, product, TITLE, str(PRICE),
             digest, len(data), revision + ".zip", state))
        return path

    def start(self, product=None):
        f = self.flow
        f.products[SKU] = product or self.product
        f.start(SKU, SimpleNamespace(price=PRICE, title=TITLE))
        self.assertEqual(f.body["metadata"]["catalogProduct"], f.products[SKU])

    def grant(self):
        self.start()
        f = self.flow
        self.assertEqual(f.body["metadata"]["archiveRevision"], "alpha")
        self.assertEqual(f.post(f.checkout), 200)
        self.assertEqual(f.file("pending").status_code, 403)
        self.assertEqual(f.post(f.paid), 200)
        return f.tickets()[0]

    def check_copy(self, expected):
        f = self.flow
        now = int(time.time())
        original = f.database.read_bytes()
        snapshot = inspect_copy(f.database, now)
        self.assertEqual([x.key for x in snapshot[2]], [expected])
        page = render(snapshot, now)
        for value in [self.path.stem, self.product, SKU, f.ref, f.session, self.path.name, "alpha.zip", TITLE]:
            self.assertNotIn(value, page)
        self.assertEqual(original, f.database.read_bytes())

    def test_archive_only_and_restart(self):
        f = self.flow
        with patch.dict(os.environ, {"DELIVERY_ARCHIVES_ONLY": "1"}):
            for pdf in (f.root / "test").glob("*.pdf"):
                pdf.unlink()
            f.client = create_app().test_client()
            self.assertEqual(f.client.post(service.SERVICE + "/buy/bundle",
                                          headers={"Origin": service.SHOP}).status_code, 404)
            self.start()
            f.paid["data"].update(chargedAmount="4.68", listPrice={
                "subtotal": "4.25", "taxAmount": "0.43", "taxRate": 10, "total": "4.68"})
            self.assertEqual(f.post(f.paid), 200)
            self.assertEqual(f.file("pending").status_code, 403)
            self.assertEqual(f.post(f.checkout), 200)
            self.assertEqual(f.post(f.paid), 200)
            restored = create_app().test_client()
            cookie = f.client.get_cookie("__Host-vpc-" + f.ref, domain="orders.example")
            restored.set_cookie(cookie.key, cookie.value, domain="orders.example", secure=True)
            f.client = restored
            self.assertIn(f.ref, restored.get(service.SERVICE + "/purchases").text)
            self.assertEqual(restored.post(service.SERVICE + "/buy/" + SKU,
                                           headers={"Origin": service.SHOP}).location, "/receipt/" + f.ref)
            self.assertEqual(f.api.call_count, 1)
            self.assertIn("4.68 USD", f.receipt().text)
            self.assertNotIn("PDF", f.receipt().text)
            ticket, = f.tickets()
            self.check_copy("unseen")
            self.assertEqual(f.file(ticket, create_app().test_client()).status_code, 404)
            with patch("time.time", return_value=time.time() + TICKET_SECONDS + 1):
                self.assertEqual(f.file(ticket).status_code, 410)
            with patch("time.time", return_value=time.time() + ACCESS_SECONDS + 1):
                self.assertEqual(f.file(ticket).status_code, 410)
            for _ in range(2):
                with f.file(ticket) as response:
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.mimetype, "application/zip")
                    self.assertEqual(response.headers["Content-Disposition"], "attachment; filename=alpha.zip")
                    self.assertIn("no-store", response.headers["Cache-Control"])
                    self.assertEqual(response.data, self.original)
            self.assertEqual(self.execute("SELECT count(*) FROM file_responses"), [(1,)])
            self.check_copy("response")

    def test_unlisted_or_missing_storage_never_starts_checkout(self):
        f = self.flow
        for state in ("draft", "revoked", "retained"):
            self.execute("UPDATE archive_releases SET state=?", (state,))
            self.assertEqual(f.client.post(service.SERVICE + "/buy/" + SKU,
                                            headers={"Origin": service.SHOP}).status_code, 404)
        self.execute("UPDATE archive_releases SET state='listed'")
        self.path.unlink()
        self.assertEqual(f.client.post(service.SERVICE + "/buy/" + SKU,
                                       headers={"Origin": service.SHOP}).status_code, 503)
        self.assertFalse(f.api.called)

    def test_change_during_checkout_rolls_back_both_writes(self):
        f = self.flow

        def retire(*args, **kwargs):
            result = f.mock_api(*args, **kwargs)
            self.execute("UPDATE archive_releases SET state='retained'")
            return result

        f.api.side_effect = retire
        response = f.client.post(service.SERVICE + "/buy/" + SKU, headers={"Origin": service.SHOP})
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("Location", response.headers)
        for table in ("sales", "archive_pins"):
            self.assertEqual(self.execute("SELECT count(*) FROM " + table), [(0,)])

    def test_private_registry_constraints_and_scope(self):
        f = self.flow
        for field, value in [("filename", "../example.zip"), ("filename", "a.zip\r\n"),
                             ("byte_count", 8388609), ("usd", "0.00"), ("sha256", "invalid")]:
            with self.assertRaises(sqlite3.IntegrityError):
                self.execute("UPDATE archive_releases SET " + field + "=?", (value,))
        for field, value in [("store", "STO_another"), ("mode", "prod")]:
            original, = self.execute("SELECT " + field + " FROM archive_releases")
            self.execute("UPDATE archive_releases SET " + field + "=?", (value,))
            self.assertEqual(f.client.post(service.SERVICE + "/buy/" + SKU,
                                            headers={"Origin": service.SHOP}).status_code, 404)
            self.execute("UPDATE archive_releases SET " + field + "=?", original)
        self.execute("UPDATE archive_releases SET product=?", (f.products["bundle"],))
        self.assertEqual(f.client.post(service.SERVICE + "/buy/" + SKU,
                                        headers={"Origin": service.SHOP}).status_code, 503)
        self.assertFalse(f.api.called)

    def test_binding_mismatches(self):
        f = self.flow
        for change in ("revision", "product", "currency", "charge", "rate"):
            f.client = f.app.test_client()
            self.start()
            data = f.paid["data"]
            if change == "revision":
                data["orderMetadata"]["archiveRevision"] = "beta"
            elif change == "product":
                data["orderMetadata"]["catalogProduct"] = "PROD_fictionalB"
            elif change == "currency":
                data["currency"] = "EUR"
            elif change == "charge":
                data["chargedAmount"] = "0.00"
            else:
                data["listPrice"]["taxRate"] = 10
            self.assertEqual(f.post(f.checkout), 200)
            self.assertEqual(f.post(f.paid), 202)
            self.assertEqual(f.file("pending").status_code, 403)

    def test_revocation_mismatch_and_incomplete_snapshots(self):
        f = self.flow
        ticket = self.grant()
        self.path.write_bytes(self.original[:-1] + bytes([self.original[-1] ^ 1]))
        self.assertEqual(f.receipt().status_code, 503)
        self.assertEqual(f.file(ticket).status_code, 503)
        self.path.write_bytes(self.original)
        self.execute("UPDATE archive_releases SET state='revoked'")
        self.assertEqual(f.post(f.paid), 200)
        self.assertEqual(f.file(ticket).status_code, 410)
        self.assertEqual(f.receipt().status_code, 410)
        self.check_copy("withdrawn")
        self.execute("DELETE FROM archive_releases")
        self.check_copy("mapping")
        self.publish("alpha", self.product, archive_bytes(), "listed")
        self.assertEqual(f.file(ticket).status_code, 410)
        self.check_copy("mapping")
        self.execute("DROP TABLE archive_pins")
        self.check_copy("mapping")

    def test_equal_price_separate_product_and_tickets(self):
        f = self.flow
        ticket = self.grant()
        other, product, content = "arc-river", "PROD_fictionalC", archive_bytes()
        self.publish("gamma", product, content, "listed", other)
        f.products[other] = product
        f.start(other, SimpleNamespace(price=PRICE, title=TITLE))
        self.assertEqual(f.post(f.checkout), 200)
        self.assertEqual(f.post(f.paid), 200)
        self.assertEqual(f.file(ticket).status_code, 403)
        with f.file(f.tickets()[0]) as response:
            self.assertEqual(response.data, content)

    def test_archive_requires_intact_payment_proof(self):
        f = self.flow
        ticket = self.grant()
        self.execute("UPDATE settlement_evidence SET charged_cents=0")
        self.assertEqual(f.receipt().status_code, 410)
        self.assertEqual(f.file(ticket).status_code, 410)
        self.check_copy("amount")
        self.execute("DELETE FROM settlement_evidence")
        self.assertEqual(f.receipt().status_code, 410)
        self.assertEqual(f.file(ticket).status_code, 410)
        self.check_copy("legacy")

    def test_issue_new_revision_without_mutating_previous_receipt(self):
        f = self.flow
        ticket = self.grant()
        self.execute("UPDATE archive_releases SET state='retained'")
        next_data = archive_bytes()
        self.publish("beta", "PROD_fictionalB", next_data, "listed")
        with f.client.post(service.SERVICE + "/file/" + f.ref, headers={"Origin": service.SERVICE},
                           data={"ticket": ticket, "revision": "beta", "filename": "beta.zip"}) as response:
            self.assertEqual(response.data, self.original)
        f.client = f.app.test_client()
        self.start("PROD_fictionalB")
        self.assertEqual(f.body["metadata"]["archiveRevision"], "beta")
        self.assertEqual(f.post(f.paid), 200)
        self.assertEqual(f.post(f.checkout), 200)
        self.assertEqual(f.file(ticket).status_code, 403)
        with f.file(f.tickets()[0]) as response:
            self.assertEqual(response.data, next_data)
            self.assertIn("filename=beta.zip", response.headers["Content-Disposition"])

    def test_legacy_bundle_and_existing_pdf_ticket_survive_upgrade(self):
        f = self.flow
        self.execute("DROP TABLE archive_pins")
        self.execute("DROP TABLE archive_releases")
        pdf = f.grant("bundle")[0]
        rows = self.execute("SELECT * FROM sales")
        for _ in range(2):
            create_app()
        self.assertEqual(rows, self.execute("SELECT * FROM sales"))
        self.assertEqual(self.execute("SELECT count(*) FROM archive_pins"), [(0,)])
        self.publish("alpha", self.product, self.original, "listed")
        with f.file(pdf) as response:
            self.assertEqual(response.mimetype, "application/pdf")
        self.grant()
        self.assertEqual(f.file(pdf).status_code, 403)

    def test_reversal_overrides_any_ticket(self):
        f = self.flow
        for event in ("refund.succeeded", "chargeback.filed"):
            f.client = f.app.test_client()
            ticket = self.grant()
            reversal = {"eventId": secrets.token_hex(12), "eventType": event,
                        "data": {"orderId": f.paid["data"]["orderId"]}}
            self.assertEqual(f.post(reversal), 200)
            self.assertEqual(f.post(f.paid), 200)
            self.assertEqual(f.file(ticket).status_code, 410)
