"""Build a single-environment Worker from the Python catalog and an explicit release list."""
import argparse
import json
from pathlib import Path
import re

from .app import OFFERS, ROOT
from .pancake import unique_fields

SOURCE = Path(__file__).with_name("worker")


def build(destination, release, *, sandbox_products=None, bundle=False, archives_only=False):
    destination = Path(destination).resolve()
    if destination.is_relative_to(ROOT):
        raise ValueError("Select an empty build location outside the checkout")
    packs = set(OFFERS["bundle"].files)
    if archives_only and (release or bundle):
        raise ValueError("Archive-only builds cannot select PDFs")
    if not isinstance(release, dict) or (not release and not archives_only) or not set(release) <= packs:
        raise ValueError("List each approved single pack and its SHA-256 digest")
    if not all(isinstance(h, str) and re.fullmatch("[a-f0-9]{64}", h) for h in release.values()):
        raise ValueError("Expected lowercase SHA-256 digests")
    if len(set(release.values())) != len(release):
        raise ValueError("Each pack must have a distinct file")
    if bundle and set(release) != packs:
        raise ValueError("The complete collection needs every pack")
    selected = set(release) | ({"bundle"} if bundle else set())
    # Catalog IDs can be shared between environments. Trust the gateway mode and signing keys.
    if sandbox_products is not None:
        if (not isinstance(sandbox_products, dict) or set(sandbox_products) != selected
                or not all(isinstance(v, str) and re.fullmatch("PROD_[A-Za-z0-9]+", v)
                           for v in sandbox_products.values())
                or len(set(sandbox_products.values())) != len(selected)):
            raise ValueError("Supply a distinct sandbox product for each selected offer")
    mode = "test" if sandbox_products is not None else "prod"
    offers = {}
    for sku in sorted(selected):
        offer = OFFERS[sku]
        offers[sku] = {
            "product": offer.product if sandbox_products is None else sandbox_products[sku],
            "title": offer.title, "usd": str(offer.price),
            "documents": {s: release[s] for s in offer.files},
        }
    prelude = f"const MODE = {json.dumps(mode)};\nconst OFFERS = {json.dumps(offers)};\n"
    source = (SOURCE / "handler.mjs").read_text(encoding="utf-8")
    destination.mkdir(exist_ok=False)
    (destination / "index.mjs").write_text(prelude + source, encoding="utf-8")
    schema = (SOURCE / "schema.sql").read_text(encoding="utf-8")
    schema += "\n--> statement-breakpoint\n" + (SOURCE.parent / "archives.sql").read_text(encoding="utf-8")
    schema += "\n--> statement-breakpoint\n" + (SOURCE.parent / "expiry.sql").read_text(encoding="utf-8")
    reviews = (SOURCE.parent / "reviews.sql").read_text(encoding="utf-8")
    (destination / "schema.sql").write_text(schema + "\n--> statement-breakpoint\n" + reviews, encoding="utf-8")


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=unique_fields)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--archives-only", action="store_true", help="Omit the PDF catalog")
    selection.add_argument("--approved", help="JSON file mapping approved pack numbers to SHA-256")
    parser.add_argument("--sandbox-products", help="Separate JSON map of sandbox product IDs")
    parser.add_argument("--bundle", action="store_true")
    args = parser.parse_args()
    test = None
    if args.sandbox_products:
        test = load(args.sandbox_products)
        if not isinstance(test, dict):
            parser.error("Sandbox product mapping must be a JSON object")
    build(args.output, {} if args.archives_only else load(args.approved),
          sandbox_products=test, bundle=args.bundle, archives_only=args.archives_only)
