"""Build a new, allowlisted storefront for a verified checkout service."""
import argparse
from html import escape
from pathlib import Path
import re
from shutil import copyfile

import gen_site as site
from .app import ROOT, origin


def build(destination, service, shop=None):
    # Public pages, receipt links and structured data all use the target host.
    shop = origin(shop or service)
    service = origin(service)
    destination = Path(destination).resolve()
    if destination.is_relative_to(ROOT):
        raise ValueError("Choose a new directory outside the source tree")
    destination.mkdir(exist_ok=False)
    targets = {site.checkout(pack): pack.number for pack in site.PACKS}
    targets[site.checkout()] = "bundle"

    def button(match):
        sku = targets[match["target"]]
        return (f'<form class="purchase" action="{escape(service)}/buy/{sku}" method="post">'
                f'<button type="submit" class="button buy"{match["attrs"]}>{match["label"]}</button></form>')

    pages = {"index.html": (site.home_page(), len(targets)),
             "download-00.html": (site.sample_page(), 1)}
    assets = ["assets/hero.jpg", "downloads/00_Free_Sample.pdf"]
    for pack in site.PACKS:
        pages[f"p/{pack.number}.html"] = (site.product(pack), 1)
        assets.extend(f"assets/product_{pack.number}.{ext}" for ext in ("webp", "png"))
    for name in assets:
        target = destination / name
        target.parent.mkdir(exist_ok=True)
        copyfile(ROOT / name, target)
    # Match the hosted delivery flow, without changing the original storefront.
    updates = {
        "terms.html": (
            "You receive a PDF file immediately after completing checkout.",
            "After payment is confirmed, open My downloads in the same browser within 24 hours "
            "to save one PDF per pack (nine separate PDFs for the complete collection). "
            "If confirmation is delayed, contact the shop before paying again.",
        ),
        "privacy.html": (
            "We use your email to deliver your purchase, respond to support requests,",
            "We use checkout references, payment status and essential browser cookies to verify payment, "
            "restore recent receipts and provide downloads. We use your email to respond to support requests,",
        ),
    }
    for name, (old, new) in updates.items():
        page = (ROOT / name).read_text(encoding="utf-8")
        if page.count(old) != 1:
            raise ValueError(f"Review delivery information in {name}")
        page = page.replace(old, new).replace("December 21, 2026", "December 26, 2026")
        (destination / name).write_text(page, encoding="utf-8")
    sitemap = (ROOT / "sitemap.xml").read_text(encoding="utf-8")
    (destination / "sitemap.xml").write_text(sitemap.replace(site.SITE, shop + "/"), encoding="utf-8")
    (destination / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {shop}/sitemap.xml\n",
                                             encoding="utf-8")
    pattern = re.compile(r'<a class="button buy" href="(?P<target>[^"]+)"(?P<attrs>[^>]*)>(?P<label>.*?)</a>')
    for name, (text, expected) in pages.items():
        content, count = pattern.subn(button, text)
        if count != expected or site.STORE in content:
            raise ValueError("Check purchase controls before deploying")
        content = content.replace(site.SITE, shop + "/")
        content = content.replace(
            '<nav aria-label="Store">',
            f'<a class="receipts" href="{service}/purchases">My downloads</a>\n  <nav aria-label="Store">',
        )
        content = content.replace(
            'After payment, follow the link back to the shop. Save the PDF from the download page.',
            'After payment, tap Done at Waffo. Return to My downloads in the same browser '
            'within 24 hours to save your PDF.',
        )
        content = content.replace(
            'After payment through Waffo, return to the shop and save each PDF.',
            'Tap Done after paying at Waffo. Save each PDF in this browser within 24 hours.',
        )
        content = content.replace(
            'Download nine individual PDFs after payment.',
            'After payment, tap Done and save nine PDFs separately in this browser within 24 hours.',
        )
        if name.startswith("p/") or name == "download-00.html":
            content = content.replace(
                'Pay once. Waffo lists <strong>Supper Swap</strong> at checkout.',
                'Pay once at Waffo (<strong>Supper Swap</strong>). Tap <strong>Done</strong> after payment. '
                f'<a href="{service}/purchases">My downloads</a> works in this browser for 24 hours.',
            )
        if service + "/purchases" not in content or site.SITE in content:
            raise ValueError("Check hosted navigation before publishing")
        path = destination / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8")
    style = (ROOT / "store.css").read_text(encoding="utf-8")
    style += """
.receipts {
  order: 1; font: bold .88rem/1.25 var(--sans); display: inline-flex; align-items: center;
  min-height: 44px; padding: .45rem .85rem; border: 1px solid var(--rule); border-radius: 3px;
}
@media (max-width: 900px) {
  header.wrap { flex-direction: row; justify-content: space-between; gap: 0; padding-top: .25rem; }
  header.wrap .brand { font-size: clamp(1.02rem, 4.9vw, 1.36rem); }
  header.wrap nav { order: 2; width: 100%; justify-content: space-around; }
  .receipts { font-size: .8rem; padding: .25rem .45rem; }
}
.purchase { margin: 0; }
.purchase button { border: 0; cursor: pointer; }
.purchase button:focus-visible { outline: 3px solid #bd6919; outline-offset: 4px; }
"""
    (destination / "store.css").write_text(style, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--service", required=True)
    parser.add_argument("--shop", help="Storefront HTTPS origin, defaults to the service origin")
    args = parser.parse_args()
    build(args.destination, args.service, args.shop)
