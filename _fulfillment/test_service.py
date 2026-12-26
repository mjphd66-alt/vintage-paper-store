"""Offline tests with ephemeral signing keys, synthetic documents and a mocked Waffo API."""
import base64
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from .app import ACCESS_SECONDS, OFFERS, TICKET_SECONDS, create_app
from .build_static import build
from .pancake import SESSION_LIFETIME, SESSION_PATH

SHOP = "https://shop.example"
SERVICE = "https://orders.example"


def signing_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.signer = signing_key()
        cls.merchant = signing_key()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        private = self.root / "test"
        private.mkdir()
        for number in OFFERS["bundle"].files:
            (private / f"pack-{number}.pdf").write_bytes(b"%PDF-test-" + number.encode())
        self.database = self.root / "sales-test.sqlite3"
        self.products = {sku: "PROD_fixture" + sku for sku in OFFERS}
        (self.root / "mock-products").write_text(json.dumps(self.products), encoding="utf-8")
        (self.root / "mock-merchant").write_bytes(self.merchant.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        (self.root / "mock-provider").write_bytes(self.signer.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
        (self.root / "mock-secret").write_bytes(secrets.token_bytes(32))
        env = patch.dict(os.environ, {
            "WAFFO_MODE": "test", "WAFFO_STORE_ID": "STO_fixture", "WAFFO_MERCHANT_ID": "MER_fixture",
            "WAFFO_TEST_PRODUCTS": str(self.root / "mock-products"),
            "SHOP_ORIGIN": SHOP, "DELIVERY_ORIGIN": SERVICE,
            "DELIVERY_FILES": str(self.root), "DELIVERY_STATE": str(self.root),
            "WAFFO_PRIVATE_KEY_FILE": str(self.root / "mock-merchant"),
            "WAFFO_WEBHOOK_KEY_FILE": str(self.root / "mock-provider"),
            "DELIVERY_SECRET_FILE": str(self.root / "mock-secret"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.app = create_app()
        self.app.testing = True
        self.client = self.app.test_client()
        api = patch("requests.post", side_effect=self.mock_api)
        self.api = api.start()
        self.addCleanup(api.stop)

    def mock_api(self, url, *, data, headers, allow_redirects, timeout):
        self.assertEqual(url, "https://api.waffo.ai" + SESSION_PATH)
        self.assertFalse(allow_redirects)
        digest = base64.b64encode(hashlib.sha256(data).digest()).decode()
        signed = "\n".join(["POST", SESSION_PATH, headers["X-Timestamp"], digest])
        self.merchant.public_key().verify(base64.b64decode(headers["X-Signature"]),
                                          signed.encode(), padding.PKCS1v15(), hashes.SHA256())
        self.body = json.loads(data)
        session = self.session = "cs_" + secrets.token_hex(16)
        url = "https://pancake.waffo.ai/store/example/checkout/" + session
        return Mock(status_code=200, **{"json.return_value": {"data": {
            "sessionId": session, "checkoutUrl": url}}})

    def start(self, sku="01"):
        offer = OFFERS[sku]
        response = self.client.post(SERVICE + "/buy/" + sku, headers={"Origin": SHOP})
        self.assertEqual(response.status_code, 303)
        self.assertIn("HttpOnly", response.headers["Set-Cookie"])
        self.assertIn("Secure", response.headers["Set-Cookie"])
        self.assertTrue(response.location.endswith("/checkout/" + self.session))
        self.ref = self.body["orderMerchantExternalId"]
        self.url = self.body["successUrl"]
        self.assertEqual(self.url, SERVICE + "/receipt/" + self.ref)
        self.assertEqual(self.body["productId"], self.products[sku])
        self.assertEqual(self.body["currency"], "USD")
        self.assertNotIn("priceSnapshot", self.body)
        self.assertFalse(self.body["allowPromotionCodes"])
        order, payment = "ORD_" + secrets.token_hex(16), "PAY_" + secrets.token_hex(16)
        price = str(offer.price)
        self.checkout = {"eventType": "checkout.completed", "eventId": self.session,
                         "data": {"status": "completed", "orderId": order, "sessionId": self.session}}
        self.paid = {"eventType": "order.completed", "eventId": payment, "data": {
            "orderId": order, "paymentId": payment, "orderMerchantExternalId": self.ref,
            "paymentStatus": "succeeded", "orderStatus": "completed", "currency": "USD",
            "orderMetadata": self.body["metadata"], "productName": offer.title,
            "chargedAmount": price, "listPrice": {"total": price, "listTotal": price, "discountAmount": "0.00"}}}

    def post(self, event, *, age=0, tamper=False, client=None):
        raw = json.dumps({"storeId": "STO_fixture", "mode": "test", **event}).encode()
        stamp = str(int((time.time() - age) * 1000))
        sig = self.signer.sign(stamp.encode() + b"." + raw, padding.PKCS1v15(), hashes.SHA256())
        header = f"t={stamp},v1={base64.b64encode(sig).decode()}"
        response = (client or self.client).post(SERVICE + "/events", data=raw + (b" " if tamper else b""),
                                                content_type="application/json",
                                                headers={"X-Waffo-Signature": header})
        return response.status_code

    def receipt(self):
        return self.client.get(self.url)

    def tickets(self):
        response = self.receipt()
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(response.headers["Referrer-Policy"], "strict-origin")
        return re.findall(r'name="ticket" value="([^"]+)"', response.text)

    def file(self, ticket, client=None):
        return (client or self.client).post(SERVICE + "/file/" + self.ref,
                                            headers={"Origin": SERVICE}, data={"ticket": ticket})

    def grant(self, sku="01"):
        self.start(sku)
        self.assertEqual(self.post(self.paid), 200)
        self.assertEqual(self.receipt().status_code, 202)
        self.assertEqual(self.post(self.checkout), 200)
        return self.tickets()

    def test_ten_offers_and_correct_files(self):
        for sku, offer in OFFERS.items():
            with self.subTest(sku=sku):
                tokens = self.grant(sku)
                self.assertEqual(len(tokens), len(offer.files))
                for ticket, expected in zip(tokens, offer.files):
                    with self.file(ticket) as response:
                        self.assertEqual(response.data, b"%PDF-test-" + expected.encode())
                        self.assertEqual(response.mimetype, "application/pdf")
                        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_return_and_unpaid_session_never_grant(self):
        self.start()
        self.assertEqual(self.client.get(self.url + "?paid=true").status_code, 202)
        self.assertEqual(self.file("not-issued").status_code, 403)
        self.assertEqual(self.post(self.checkout), 200)
        self.assertEqual(self.receipt().status_code, 202)
        self.assertEqual(self.file("still-unpaid").status_code, 403)

    def test_invalid_payments_never_grant(self):
        self.start()
        self.post(self.checkout)
        for wrong in [{"paymentStatus": "failed"}, {"orderStatus": "pending"}, {"currency": "EUR"},
                      {"chargedAmount": "0.01"}, {"chargedAmount": None}, {"chargedAmount": "4.8e0"},
                      {"productName": OFFERS["07"].title}, {"orderId": "ORD_different"},
                      {"orderMetadata": {"catalogProduct": self.products["07"]}},
                      {"listPrice": {"total": "1.00"}}, {"listPrice": {"total": "4.80", "discountAmount": "1.00"}},
                      {"paymentId": "PAY_different"}]:
            with self.subTest(fields=list(wrong)):
                event = {**self.paid, "data": {**self.paid["data"], **wrong}}
                self.assertEqual(self.post(event), 400)
                self.assertEqual(self.receipt().status_code, 202)
        self.assertEqual(self.post(self.paid), 200)
        self.assertEqual(len(self.tickets()), 1)

    def test_wrong_store_mode_and_invalid_signatures(self):
        self.start()
        self.post(self.checkout)
        for wrong in [{"storeId": "STO_other"}, {"mode": "prod"}]:
            self.assertEqual(self.post({**self.paid, **wrong}), 400)
        self.assertEqual(self.post(self.paid, tamper=True), 401)
        self.assertEqual(self.post(self.paid, age=2800), 401)
        self.assertEqual(self.post(self.paid, age=-120), 401)
        self.assertEqual(self.receipt().status_code, 202)
        self.assertEqual(self.post(self.paid, age=1900), 200)
        self.assertEqual(len(self.tickets()), 1)

    def test_browser_binding_and_expiration(self):
        token = self.grant()[0]
        other = self.app.test_client()
        self.assertEqual(other.get(self.url).status_code, 404)
        self.assertEqual(self.file(token, other).status_code, 404)
        self.assertEqual(self.file(token + "x").status_code, 410)
        with patch("time.time", return_value=time.time() + TICKET_SECONDS + 5):
            self.assertEqual(self.file(token).status_code, 410)
            with self.file(self.tickets()[0]) as refreshed:
                self.assertEqual(refreshed.status_code, 200)
        with patch("time.time", return_value=time.time() + ACCESS_SECONDS + 5):
            self.assertEqual(self.receipt().status_code, 410)
            self.assertEqual(self.file(token).status_code, 410)

    def test_duplicate_concurrent_notifications_and_restart(self):
        self.start()
        def send(event):
            return self.post(event, client=self.app.test_client())
        with ThreadPoolExecutor(6) as pool:
            self.assertEqual(list(pool.map(send, [self.paid, self.checkout] * 8)), [200] * 16)
        restarted = create_app()
        for event in [self.paid, self.checkout]:
            self.assertEqual(self.post(event, client=restarted.test_client()), 200)
        db = sqlite3.connect(self.database)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("SELECT COUNT(granted) FROM sales").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
        self.assertEqual(len(self.tickets()), 1)

    def test_wrong_reference_or_session_cannot_match(self):
        self.start()
        bad_reference = {**self.paid, "data": {**self.paid["data"], "orderMerchantExternalId": "unrelated"}}
        self.post(bad_reference)
        self.post(self.checkout)
        self.assertEqual(self.receipt().status_code, 202)
        self.start("02")
        self.post(self.paid)
        wrong_session = {**self.checkout, "eventId": "cs_other",
                         "data": {**self.checkout["data"], "sessionId": "cs_other"}}
        self.post(wrong_session)
        self.assertEqual(self.receipt().status_code, 202)

    def test_separate_test_catalog_and_no_incomplete_storage(self):
        (self.root / "test" / "pack-09.pdf").unlink()
        with self.assertRaises(ValueError):
            create_app()
        with patch.dict(os.environ, {"WAFFO_MODE": "prod"}):
            with self.assertRaises(ValueError):
                create_app()

    def test_cross_order_ticket_rejected(self):
        first = self.grant()[0]
        self.grant("07")
        self.assertEqual(self.file(first).status_code, 403)

    def test_reversal_before_or_after_payment(self):
        for kind in ["refund.succeeded", "chargeback.filed"]:
            for early in [False, True]:
                self.start()
                reversal = {"eventType": kind, "eventId": secrets.token_hex(16),
                            "data": {"orderId": self.paid["data"]["orderId"]}}
                if early:
                    self.post(reversal)
                self.post(self.paid)
                self.post(self.checkout)
                if not early:
                    ticket = self.tickets()[0]
                    self.post(reversal)
                    self.assertEqual(self.file(ticket).status_code, 410)
                self.assertEqual(self.receipt().status_code, 410)

    def test_only_known_products_and_safe_provider_redirects(self):
        self.assertEqual(self.client.post(SERVICE + "/buy/01").status_code, 403)
        self.assertEqual(self.client.post(SERVICE + "/buy/unknown", headers={"Origin": SHOP}).status_code, 404)
        self.api.assert_not_called()
        self.api.side_effect = None
        self.api.return_value = Mock(status_code=200, **{"json.return_value": {"data": {
            "sessionId": "cs_fake", "checkoutUrl": "https://other.example/checkout/cs_fake"}}})
        self.assertEqual(self.client.post(SERVICE + "/buy/01", headers={"Origin": SHOP}).status_code, 503)

    def test_interrupted_checkout_reuses_only_same_browser(self):
        self.start("05")
        library = self.client.get(SERVICE + "/purchases")
        self.assertIn("Payment unconfirmed", library.text)
        self.assertIn("no-store", library.headers["Cache-Control"])
        self.assertIn("Return to Waffo", self.receipt().text)
        self.assertIn(self.session, self.receipt().text)
        self.assertIn("No recent checkouts", self.app.test_client().get(SERVICE + "/purchases").text)
        again = self.client.post(SERVICE + "/buy/05", headers={"Origin": SHOP})
        self.assertEqual(again.status_code, 303)
        self.assertEqual(again.location, "/receipt/" + self.ref)
        self.assertEqual(self.api.call_count, 1)
        self.post(self.checkout)
        self.assertNotIn("Return to Waffo", self.receipt().text)
        self.assertNotIn("Start a new checkout", self.receipt().text)
        self.assertNotIn("Ready to download", self.client.get(SERVICE + "/purchases").text)
        self.post(self.paid)
        self.assertIn("Ready to download", self.client.get(SERVICE + "/purchases").text)
        self.assertIn("Your printables are ready", self.receipt().text)

    def test_recent_bundle_covers_single_packs(self):
        self.grant("bundle")
        for sku in OFFERS:
            response = self.client.post(SERVICE + "/buy/" + sku, headers={"Origin": SHOP})
            self.assertEqual(response.location, "/receipt/" + self.ref)
        self.assertEqual(self.api.call_count, 1)
        self.assertEqual(len(self.tickets()), 9)

    def test_expired_checkout_requires_explicit_decision(self):
        self.start()
        def restart():
            return self.client.post(SERVICE + "/buy/01", headers={"Origin": SERVICE},
                                    data={"restart": self.ref})
        self.assertEqual(restart().status_code, 409)
        with patch("time.time", return_value=time.time() + SESSION_LIFETIME + 5):
            self.assertNotIn("Return to Waffo", self.receipt().text)
            self.assertIn("Start a new checkout", self.receipt().text)
            self.assertEqual(self.client.post(SERVICE + "/buy/01", headers={"Origin": SHOP}).location,
                             "/receipt/" + self.ref)
            self.assertEqual(self.api.call_count, 1)
            self.assertEqual(restart().status_code, 303)
            self.assertEqual(self.api.call_count, 2)
            self.assertEqual(restart().location, "/receipt/" + self.body["orderMerchantExternalId"])
            self.assertEqual(self.api.call_count, 2)

    def test_delayed_confirmation_prevents_restart(self):
        self.start()
        self.post(self.paid)
        with patch("time.time", return_value=time.time() + SESSION_LIFETIME + 10):
            self.assertNotIn("Start a new checkout", self.receipt().text)
            self.assertNotIn("Return to Waffo", self.receipt().text)
            response = self.client.post(SERVICE + "/buy/01", headers={"Origin": SERVICE},
                                        data={"restart": self.ref})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.api.call_count, 1)

    def test_recovery_excludes_expired_and_reversed_receipts(self):
        self.grant()
        with patch("time.time", return_value=time.time() + ACCESS_SECONDS + 5):
            self.assertIn("No recent checkouts", self.client.get(SERVICE + "/purchases").text)
        self.post({"eventType": "refund.succeeded", "eventId": "REF_fixture",
                   "data": {"orderId": self.paid["data"]["orderId"]}})
        self.assertIn("No recent checkouts", self.client.get(SERVICE + "/purchases").text)
        self.assertEqual(self.receipt().status_code, 410)

    def test_independent_store_links(self):
        output = self.root / "shop"
        build(output, SERVICE, SHOP)
        for path in [output / "index.html", output / "download-00.html", *output.glob("p/*.html")]:
            text = path.read_text(encoding="utf-8")
            self.assertIn(f'canonical" href="{SHOP}/', text)
            self.assertIn(f'href="{SERVICE}/purchases"', text)
            self.assertIn("24 hours", text)
            self.assertNotIn("github.io", text)
        self.assertEqual((output / "sitemap.xml").read_text().count("<loc>" + SHOP + "/"), 13)
        self.assertIn(SHOP + "/sitemap.xml", (output / "robots.txt").read_text())
        terms = (output / "terms.html").read_text(encoding="utf-8")
        self.assertIn("nine separate PDFs", terms)
        self.assertIn('id="contact"', terms)
        self.assertIn("restore recent receipts", (output / "privacy.html").read_text(encoding="utf-8"))

    def test_allowlisted_site_build(self):
        output = self.root / "site"
        build(output, SERVICE)
        pages = [p.read_text(encoding="utf-8") for p in output.rglob("*.html")]
        self.assertEqual(len(pages), 13)
        self.assertEqual(len(list(output.rglob("*.pdf"))), 1)
        self.assertEqual(sum(p.count(SERVICE + "/buy/") for p in pages), 20)
        self.assertFalse(any("success_url=" in p for p in pages))
        self.assertFalse(any(p.suffix in {".py", ".sqlite3", ".pem"} for p in output.rglob("*")))
