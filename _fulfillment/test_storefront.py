"""Offline checks for the generated catalogue. No checkout requests or artwork needed."""
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
import re
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import gen_site as site


class Page(HTMLParser):
    """Read visible copy and link labels without opening their targets."""

    def __init__(self, markup):
        super().__init__()
        self.links = []
        self.parts = []
        self.in_body = False
        self.feed(markup)
        self.close()
        self.text = " ".join(" ".join(self.parts).split())

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.in_body = True
        if tag == "a":
            self.href = dict(attrs)["href"]
            self.start = len(self.parts)

    def handle_endtag(self, tag):
        if tag == "a":
            self.links.append((self.href, " ".join(self.parts[self.start:])))

    def handle_data(self, data):
        if self.in_body and data.strip():
            self.parts.append(data.strip())


def check_pack(case, page, pack, sample):
    links = [(url, label) for url, label in page.links if Path(urlsplit(url).path).name == "download-00.html"]
    case.assertEqual(bool(links), pack == sample, "Sample linked from the wrong pack")
    for url, label in links:
        case.assertEqual(url, "../download-00.html")
        case.assertIn("butterfly", label.lower())
    case.assertTrue(any(u == "../terms.html#contact" for u, _ in page.links))
    case.assertIn(pack.name, page.text)
    case.assertIn(f"{pack.pages}-page PDF · {pack.sheets} artwork sheets", page.text)
    case.assertIn("$" + str(pack.price) + " USD", page.text)
    case.assertTrue([url for url, _ in page.links if url.startswith(site.STORE)] == [site.checkout(pack)],
                    "The purchase target must match this pack, even at the same price")


def check_totals(case, packs, total, artwork, breakdown):
    expected = [(pack.name, pack.sheets + 2) for pack in packs]
    case.assertEqual(breakdown, expected, "Check each pack, including its cover and guide")
    case.assertEqual(total, sum(pages for _, pages in expected))
    case.assertEqual(artwork, sum(pack.sheets for pack in packs))


class Storefront(unittest.TestCase):
    first = site.Pack("71", "first", "Meadow", Decimal("3.00"), 3, "Cards")
    other = site.Pack("72", "other", "Butterfly & Fern", first.price, 2, "Tags")

    def test_same_price_is_not_identity(self):
        first, other = self.first, self.other
        with patch.object(site, "SAMPLE_PACK", other):
            for pack in (first, other):
                check_pack(self, Page(site.product(pack)), pack, other)
            original = site.product(first)
        for broken in (
            original.replace(site.checkout(first), site.checkout(other)),
            original.replace("</body>", '<a href="../download-00.html">Free sample</a></body>'),
            original.replace("5-page PDF", "4-page PDF"),
        ):
            with self.assertRaises(AssertionError):
                check_pack(self, Page(broken), first, other)

    def test_cover_and_guide_are_not_artwork(self):
        packs = [self.first, self.other]
        rows = [("Meadow", 5), ("Butterfly & Fern", 4)]
        check_totals(self, packs, 9, 5, rows)
        for total, artwork, details in ((10, 5, rows), (9, 9, rows), (9, 5, [("Meadow", 4), rows[1]]),
                                        (9, 5, [("Meadow", 4), ("Butterfly & Fern", 5)])):
            with self.assertRaises(AssertionError):
                check_totals(self, packs, total, artwork, details)

    def test_generated_pages(self):
        def published(path, rendered):
            saved = (site.ROOT / path).read_text(encoding="utf-8")
            self.assertTrue(saved == rendered, f"Regenerate {path}")
            return Page(saved)

        home = published("index.html", site.home_page())
        sample = published("download-00.html", site.sample_page())
        owner = site.SAMPLE_PACK
        self.assertIn(f"Try one sheet from the {owner.name} pack.", sample.text)
        self.assertTrue([u for u, _ in sample.links if u.startswith(site.STORE)] == [site.checkout(owner)])
        self.assertTrue(any(u == f"p/{owner.number}.html" for u, _ in sample.links))
        labels = [label for u, label in home.links if u == "download-00.html"]
        self.assertTrue(labels and all("butterfly" in label.lower() for label in labels))
        self.assertEqual(len({p.product_id for p in site.PACKS}), len(site.PACKS))
        targets = [u for u, _ in home.links if u.startswith(site.STORE)]
        self.assertTrue(targets == [site.checkout()] + [site.checkout(p) for p in site.PACKS])
        rows = []
        for pack in site.PACKS:
            detail = published(f"p/{pack.number}.html", site.product(pack))
            check_pack(self, detail, pack, owner)
            self.assertIn("before paying again", detail.text)
            self.assertTrue((f"p/{pack.number}.html", pack.name) in home.links)
            spec = re.search(re.escape(pack.name) + r" (\d+)-page PDF · (\d+) artwork sheets", home.text)
            self.assertIsNotNone(spec)
            self.assertEqual(int(spec[2]), pack.sheets)
            rows.append((pack.name, int(spec[1])))
        total = re.search(r"files total (\d+) pages", home.text)
        artwork = re.search(r"Get (\d+) artwork sheets", home.text)
        self.assertIsNotNone(total)
        self.assertIsNotNone(artwork)
        check_totals(self, site.PACKS, int(total[1]), int(artwork[1]), rows)
