"""Synthetic copies only. Neither a running shop nor a merchant account is needed."""
from contextlib import closing
import json
from pathlib import Path
import secrets
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest

from .ledger import SCHEMA
from .order_compare import check
from .receipt_check import open_copy

ROOT = Path(__file__).parent


class Compare(unittest.TestCase):
    worker = False

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.snapshot = Path(tmp.name) / "copy.db"
        self.response = Path(tmp.name) / "response.json"
        self.ref = secrets.token_urlsafe(24)
        self.store = "STO_" + secrets.token_hex(6)
        self.order, self.payment = secrets.token_hex(8), secrets.token_hex(8)
        self.now = int(time.time()) - 30
        self.table = "receipts" if self.worker else "sales"
        with closing(sqlite3.connect(self.snapshot)) as db:
            db.executescript((ROOT / "worker/schema.sql").read_text() if self.worker else SCHEMA)
            for name in ("reviews.sql", "expiry.sql"):
                db.executescript((ROOT / name).read_text())
        if not self.worker:
            self.sql("INSERT INTO identity VALUES(1,?,'test')", self.store)
        self.insert(self.ref)
        self.snapshot.chmod(0o600)
        price = dict(currency="USD", subtotal="8.40", taxAmount="0.42", total="8.82")
        self.sale = dict(id=self.order, orderMerchantExternalId=self.ref, currency="USD",
                         status="completed", priceSnapshot=price)
        self.paid = dict(id=self.payment, orderId=self.order, orderMerchantExternalId=self.ref,
                         status="succeeded", refundStatus="none", refunds=[],
                         snapshotAmountDetails=dict(**price, listTotal=8.82, discountAmount=0))
        self.data = dict(store=dict(id=self.store), onetimeOrders=[self.sale], payments=[self.paid])

    def sql(self, statement, *params):
        with closing(sqlite3.connect(self.snapshot)) as db, db:
            db.execute(statement, params)

    def insert(self, ref):
        if self.worker:
            self.sql("""INSERT INTO receipts(ref,store,mode,owner,sku,product,title,usd,documents,created,session)
                        VALUES(?,?,'test','local','42','sample','text','8.40','[]',?,?)""",
                     ref, self.store, self.now, secrets.token_hex())
        else:
            self.sql("""INSERT INTO sales(ref,session,browser,sku,product,title,usd,created)
                        VALUES(?,?,'local','42','sample','text','8.40',?)""", ref, secrets.token_hex(), self.now)

    def link(self, checkout=True, payment=True):
        if self.worker:
            self.sql("UPDATE receipts SET checked=?, order_id=?, payment=?",
                     int(checkout), self.order, self.payment if payment else None)
        else:
            self.sql("UPDATE sales SET checkout_order=?, paid_order=?, payment=?",
                     self.order if checkout else None, self.order if payment else None,
                     self.payment if payment else None)
        if payment:
            self.sql("INSERT INTO settlement_evidence VALUES(?,?,?,42,882)", self.ref, self.order, self.payment)
        if checkout and payment:
            self.sql(f"UPDATE {self.table} SET granted=?", self.now + 1)

    def verify(self, expected, *, data=None, mode="test", raw=None, code=None):
        self.response.write_text(raw if raw is not None else json.dumps(
            {"data": self.data if data is None else data}), encoding="utf-8")
        self.response.chmod(0o600)
        folder = self.snapshot.parent

        def files():
            return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in folder.iterdir()}

        before = files()
        result = check(self.snapshot, code or self.ref[:12], self.response, mode)
        self.assertTrue(before == files(), "inputs or directory changed")
        self.assertIn(expected, result)
        self.assertIn("待核", result)
        self.assertIn("勿要求重付", result)
        self.assertIn("净到账须另核", result)
        for private in (self.order, self.payment, self.ref[:12], self.store, str(folder), "private-detail"):
            self.assertFalse(private in result)
        if "相符" not in expected:
            self.assertNotIn("相符", result)
        return result

    def test_taxed_and_repeated_comparison(self):
        first = self.verify("两项查询相符，仍需核对结账确认、付款与实扣核验")
        self.assertIn("测试环境", first)
        self.assertEqual(first, self.verify("两项查询相符"))
        self.link()
        self.verify("查询与本地核验记录相符")
        self.sql("UPDATE settlement_evidence SET tax_cents=41, charged_cents=881")
        self.verify("税额或预期合计冲突")

    def test_only_checkout(self):
        self.link(payment=False)
        self.verify("两项查询相符，仍需核对付款与实扣核验")

    def test_only_payment(self):
        self.link(checkout=False)
        self.verify("两项查询相符，仍需核对结账确认")
        self.paid["id"] = "another"
        self.verify("付款号冲突")

    def test_scope_and_joins(self):
        self.verify("环境不明或不符", mode="prod")
        self.verify("环境不明或不符", mode="")
        self.verify("店铺不符", data={**self.data, "store": {"id": "different"}})
        for target, key, value, expected in [
            (self.sale, "orderMerchantExternalId", self.ref[:12], "业务号不符"),
            (self.paid, "orderMerchantExternalId", self.ref + "x", "业务号不符"),
            (self.paid, "orderId", "other", "付款与订单号不符"),
            (self.paid, "id", "", "缺有效"),
            (self.sale, "status", "pending", "未同时"),
            (self.paid, "status", "failed", "未同时"),
        ]:
            old = target[key]
            target[key] = value
            self.verify(expected)
            target[key] = old
        self.link()
        self.sale["id"] = self.paid["orderId"] = "other"
        self.verify("订单号或付款号冲突")

    def test_price_basis(self):
        for target, key, value in [
            (self.sale, "currency", "EUR"), (self.sale["priceSnapshot"], "currency", "CAD"),
            (self.paid["snapshotAmountDetails"], "currency", "JPY"),
            (self.sale["priceSnapshot"], "subtotal", "840"),
            (self.sale["priceSnapshot"], "taxAmount", "0.41"),
            (self.paid["snapshotAmountDetails"], "taxAmount", "0.421"),
            (self.paid["snapshotAmountDetails"], "total", 882),
            (self.paid["snapshotAmountDetails"], "listTotal", 9),
            (self.paid["snapshotAmountDetails"], "discountAmount", "0.01"),
            (self.paid["snapshotAmountDetails"], "discountAmount", False),
        ]:
            old = target[key]
            target[key] = value
            self.verify("未核平")
            target[key] = old
        self.paid["snapshotAmountDetails"].pop("taxAmount")
        self.verify("最小响应格式")

    def test_partial_failure_and_empty(self):
        self.verify("部分失败", raw=json.dumps({"data": self.data, "errors": [{"message": "private-detail"}]}))
        self.verify("部分失败", raw='{"data":null,"errors":[{}]}')
        self.verify("最小响应格式", raw='{"data":null,"data":{}}')
        self.verify("最小响应格式", data={**self.data, "payments": None})
        self.verify("最小响应格式", data={**self.data, "extra": "private-detail"})
        for key in ("payments", "onetimeOrders"):
            self.verify("最小响应格式", data={k: v for k, v in self.data.items() if k != key})
            self.verify("不能证明未付款", data={**self.data, key: []})
        self.verify("不能证明未付款", data={**self.data, "payments": [], "onetimeOrders": []})

    def test_multiple_rows_and_refunds(self):
        self.verify("重复行", data={**self.data, "onetimeOrders": [self.sale] * 2})
        self.verify("重复行", data={**self.data, "payments": [self.paid] * 2})
        previous = dict(self.paid, id="prior", status="failed")
        self.verify("多次付款", data={**self.data, "payments": [previous, self.paid]})
        self.link()
        for status in ("pending", "failed", "refunded", None):
            self.paid["refundStatus"] = status
            self.verify("退款或争议")
        self.paid.update(refundStatus="none", refunds=[{"status": "pending"}])
        self.verify("退款或争议")

    def test_orphan_payment_and_partial_refund_data(self):
        self.paid.update(refundStatus="pending")
        self.verify("另请核对退款状态", data={**self.data, "onetimeOrders": []})
        self.paid.update(refundStatus="none")
        self.sql("INSERT INTO settlement_evidence VALUES(?,?,?,42,882)", self.ref, self.order, self.payment)
        self.verify("付款证据尚未绑定")

    def test_unlinked_reversal(self):
        if self.worker:
            self.sql("INSERT INTO reversals VALUES(?,'test',?)", self.store, self.order)
        else:
            self.sql("INSERT INTO holds VALUES(?)", self.order)
        self.verify("退款或拒付暂停")

    def test_review_before_link_and_expiry(self):
        self.sql("INSERT INTO payment_reviews VALUES(?,'test','',?,'order.completed',?,'currency',?)",
                 self.store, self.order, self.payment, self.now)
        self.verify("历史冲突")
        self.sql("DELETE FROM payment_reviews")
        self.sql("INSERT INTO checkout_expiries VALUES(?,?,?)", self.ref, self.now, secrets.token_urlsafe(24))
        self.verify("过期或重开")

    def test_cross_receipt_and_ambiguous_code(self):
        other = secrets.token_urlsafe(24)
        self.insert(other)
        self.sql("INSERT INTO settlement_evidence VALUES(?,?,?,42,882)", other, self.order, self.payment)
        self.verify("其他收据")
        self.insert(self.ref[:12] + secrets.token_hex(10))
        self.verify("唯一短码")
        self.verify("唯一短码", code=self.ref)

    def test_legacy_and_snapshot_guards(self):
        with open_copy(self.snapshot) as db:
            with self.assertRaises(sqlite3.OperationalError):
                db.execute(f"DELETE FROM {self.table}")
        self.sql("DROP TABLE settlement_evidence")
        self.verify("旧副本")
        Path(str(self.snapshot) + "-wal").touch()
        self.verify("伴随文件")

    def test_template(self):
        text = (ROOT / "order_compare.graphql").read_text()
        self.assertEqual(text.count("orderMerchantExternalId: { eq: $ref }"), 2)
        self.assertEqual(text.count("limit: 2"), 2)
        self.assertIn("store(id: $storeId) { id }", text)
        self.assertNotRegex(text.lower(), r"email|invoice|metadata|mutation|status:")


class CompareWorker(Compare):
    worker = True
