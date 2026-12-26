"""Run offline checks with a temporary build and an isolated Node process."""
import hashlib
import json
from pathlib import Path
import subprocess
import time
from tempfile import TemporaryDirectory
import unittest

from .app import OFFERS
from .build_worker import SOURCE, build
from .receipt_check import inspect_copy
from .test_archives import archive_bytes


class Worker(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "worker"
        self.approved = {n: hashlib.sha256(f"%PDF-sample-{n}".encode()).hexdigest()
                         for n in OFFERS["bundle"].files}
        self.sandbox = {n: "PROD_sample" + n for n in OFFERS}

    def test_explicit_release(self):
        one = {"05": self.approved["05"]}
        for bad in [{}, {"44": one["05"]}, {"05": "unknown"}, {**one, "01": one["05"]}]:
            with self.assertRaises(ValueError):
                build(self.output, bad)
        with self.assertRaises(ValueError):
            build(self.output, one, bundle=True)
        with self.assertRaises(ValueError):
            build(self.output, one, sandbox_products={})
        with self.assertRaises(ValueError):
            build(self.output, one, sandbox_products=self.sandbox)
        build(self.output, one)
        self.assertEqual(sorted(f.name for f in self.output.iterdir()), ["index.mjs", "schema.sql"])
        worker = (self.output / "index.mjs").read_text(encoding="utf-8")
        self.assertTrue(worker.startswith('const MODE = "prod";'))
        self.assertNotIn("sandbox", worker)
        self.assertNotIn("/demo/", worker)
        for n, offer in OFFERS.items():
            self.assertEqual(offer.product in worker, n == "05")

    def test_same_id_does_not_select_environment(self):
        build(self.output, {"05": self.approved["05"]}, sandbox_products={"05": OFFERS["05"].product})
        self.assertTrue((self.output / "index.mjs").read_text().startswith('const MODE = "test";'))

    def test_offline_worker(self):
        build(self.output, self.approved, bundle=True, sandbox_products=self.sandbox)
        standalone = self.output.parent / "standalone"
        build(standalone, {}, archives_only=True, sandbox_products={})
        for revision in ("alpha", "beta", "gamma"):
            (standalone / (revision + ".zip")).write_bytes(archive_bytes())
        result = subprocess.run(["node", str(SOURCE / "offline_checks.mjs"), str(self.output)],
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Worker checks passed", result.stdout)
        snapshot = standalone / "ledger.db"
        before = snapshot.read_bytes()
        mode, _, entries = inspect_copy(snapshot, int(time.time()) + 10)
        self.assertEqual(mode, "test")
        self.assertCountEqual([e.key for e in entries], ["withdrawn", "hold", "mapping", "response", "amount"])
        self.assertEqual(before, snapshot.read_bytes())
        js = (self.output / "index.mjs").read_text(encoding="utf-8")
        catalog = json.loads(js.splitlines()[1].split(" = ", 1)[1].removesuffix(";"))
        for sku, offer in OFFERS.items():
            self.assertEqual(catalog[sku]["title"], offer.title)
            self.assertEqual(catalog[sku]["usd"], str(offer.price))
            self.assertEqual(set(catalog[sku]["documents"]), set(offer.files))


if __name__ == "__main__":
    unittest.main()
