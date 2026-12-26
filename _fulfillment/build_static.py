"""Build a new, allowlisted storefront for a verified checkout service."""
import argparse
from html import escape
from pathlib import Path
import re
from shutil import copyfile

import gen_site as site
from .app import ROOT, origin


def build(destination, service):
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
    assets = ["assets/hero.jpg", "downloads/00_Free_Sample.pdf",
              "terms.html", "privacy.html", "sitemap.xml"]
    for pack in site.PACKS:
        pages[f"p/{pack.number}.html"] = (site.product(pack), 1)
        assets.extend(f"assets/product_{pack.number}.{ext}" for ext in ("webp", "png"))
    for name in assets:
        target = destination / name
        target.parent.mkdir(exist_ok=True)
        copyfile(ROOT / name, target)
    pattern = re.compile(r'<a class="button buy" href="(?P<target>[^"]+)"(?P<attrs>[^>]*)>(?P<label>.*?)</a>')
    for name, (text, expected) in pages.items():
        content, count = pattern.subn(button, text)
        if count != expected or site.STORE in content:
            raise ValueError("Check purchase controls before deploying")
        path = destination / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(content, encoding="utf-8")
    style = (ROOT / "store.css").read_text(encoding="utf-8")
    style += """
.purchase { margin: 0; }
.purchase button { border: 0; cursor: pointer; }
.purchase button:focus-visible { outline: 3px solid #bd6919; outline-offset: 4px; }
"""
    (destination / "store.css").write_text(style, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination")
    parser.add_argument("--service", required=True)
    args = parser.parse_args()
    build(args.destination, args.service)
