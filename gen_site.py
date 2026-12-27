"""Generate the storefront from public listing data. Run with Python 3.10+.

Artwork, policies and fulfillment files are maintained separately.
"""
import json
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent
SITE = "https://mjphd66-alt.github.io/vintage-paper-store/"
STORE = "https://pancake.waffo.ai/store/supper-swap-qcnykv9e/product/"
BUNDLE_ID = "PROD_1TjXbAaYLJnZJzEuzVaeWk"
BUNDLE_PRICE = Decimal("24.90")


@dataclass(frozen=True)
class Pack:
    number: str
    product_id: str
    name: str
    price: Decimal
    sheets: int
    contents: str

    @property
    def pages(self):
        # Each file starts with a cover and a printing guide.
        return self.sheets + 2


PACKS = (
    Pack("01", "PROD_6A4RhD9L4DAlG6A3bDNCXK", "Botanical Apothecary Labels", Decimal("4.80"), 7,
         "Bottle labels, herbarium cards, round seals, ingredient tags, recipe cards, strips and tickets."),
    Pack("02", "PROD_43lJ9Dbp0gfvv3CwnDsnbD", "Retro Travel Ephemera", Decimal("5.40"), 6,
         "Boarding passes, railway tickets, luggage tags, passport stamps, postcards and ticket strips."),
    Pack("03", "PROD_3tlct2F8mjDk33POdS0XM2", "Celestial Alchemy Kit", Decimal("6.20"), 6,
         "Alchemy circles, moon phases, zodiac cards, a star chart, apothecary labels and decorative strips."),
    Pack("04", "PROD_1hkt4g0S3ViFEL2FNYUwdF", "Victorian Correspondence", Decimal("5.60"), 6,
         "Letter sheets, envelopes, wax seals, address labels, postmarks, monograms and handwritten strips."),
    Pack("05", "PROD_2FIvcGpsZLj5E0mdmoSPEU", "Butterfly & Insect Specimens", Decimal("5.60"), 7,
         "Butterfly and insect cards, collection labels, wing patterns, collector tags, strips and tickets."),
    Pack("06", "PROD_4GQbPNB3hCYbE6WdhNcNWb", "Antique Maps & Nautical Charts", Decimal("5.40"), 6,
         "Map fragments, compass roses, chart tiles, port labels, voyage strips and mini chart tickets."),
    Pack("07", "PROD_0bpuB9MH0vTePH3bZomI1A", "Vintage Advertising Labels", Decimal("4.80"), 6,
         "Grocery labels, advertisement cards, quality seals, product tags, advert strips and vintage coupons."),
    Pack("08", "PROD_2qVs60t4TEO8gVpPt282xG", "Victorian Seed Packets", Decimal("5.60"), 6,
         "Seed packet fronts, sowing notes, plant labels, garden tags, note cards and botanical strips."),
    Pack("09", "PROD_0S5IwGau5fNXlmmzVdyrRS", "Vintage Sheet Music", Decimal("5.20"), 6,
         "Sheet music pages, music note cards, concert tickets, composer labels, lyric strips and mini tickets."),
)
TOTAL = sum(pack.price for pack in PACKS)
SHEETS = sum(pack.sheets for pack in PACKS)
PAGES = sum(pack.pages for pack in PACKS)
SAVING = TOTAL - BUNDLE_PRICE
SAMPLE_PACK = next(pack for pack in PACKS if pack.number == "05")


def checkout(pack=None):
    product = pack.product_id if pack else BUNDLE_ID
    key = pack.number if pack else "bundle"
    success = quote(f"{SITE}download/{key}.html", safe="")
    return f"{STORE}{product}?success_url={success}"


def page(title, description, content, *, path="", image="hero.jpg", schema=None, show_sample=False):
    base = "../" if path.startswith("p/") else ""
    home = base + "index.html" if path else ""
    extra_link = (f'<a class="sample-link" href="{base}download-00.html">Free butterfly PDF</a>'
                  if show_sample else f'<a href="{base}terms.html#contact">Order help</a>')
    title = escape(title) + " | Vintage Paper Co."
    description = escape(description)
    kind = "product" if schema else "website"
    structured = ""
    if schema:
        data = json.dumps(schema, ensure_ascii=False, indent=2)
        structured = f'<script type="application/ld+json">\n{data}\n</script>'
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{SITE}{path}">
<link rel="sitemap" type="application/xml" href="{base}sitemap.xml">
<meta property="og:site_name" content="Vintage Paper Co.">
<meta property="og:type" content="{kind}">
<meta property="og:url" content="{SITE}{path}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:image" content="{SITE}assets/{image}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="{SITE}assets/{image}">
<link rel="stylesheet" href="{base}store.css">
{structured}
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="wrap">
  <a class="brand" href="{base}index.html"><span aria-hidden="true">❦</span> Vintage Paper Co.</a>
  <nav aria-label="Store">
    <a href="{home}#shop">Shop packs</a>
    <a href="{home}#bundle">All nine</a>
    {extra_link}
  </nav>
</header>
<main id="main">
{content}
</main>
<footer>
  <div class="wrap">
    <span>© 2026 Vintage Paper Co.</span>
    <nav aria-label="Help">
      <a href="{home}#how">How it works</a>
      <a href="{base}terms.html">Terms</a>
      <a href="{base}privacy.html">Privacy</a>
      <a href="{base}terms.html#contact">Contact</a>
    </nav>
  </div>
</footer>
</body>
</html>
"""


def product(pack):
    num = pack.number
    path = f"p/{num}.html"
    image = f"product_{num}.png"
    name = escape(pack.name)
    description = (f"{pack.contents} Print {pack.sheets} artwork sheets from "
                   f"a US Letter PDF ({pack.pages} pages). Personal use.")
    schema = {
        "@context": "https://schema.org", "@type": "Product",
        "name": pack.name, "description": description,
        "image": f"{SITE}assets/{image}", "category": "Digital Printable / Junk Journal Ephemera",
        "brand": {"@type": "Brand", "name": "Vintage Paper Co."},
        "offers": {
            "@type": "Offer", "url": SITE + path, "priceCurrency": "USD",
            "price": str(pack.price), "availability": "https://schema.org/InStock",
            "itemCondition": "https://schema.org/NewCondition",
        },
    }
    has_sample = pack == SAMPLE_PACK
    sample_link = ('\n        <a href="../download-00.html">Try a free butterfly sheet</a>'
                   if has_sample else "")
    body = f"""  <article class="product wrap">
    <div class="art">
      <img src="../assets/product_{num}.webp" width="1024" height="1024"
           alt="{name} styled on a craft table" fetchpriority="high">
    </div>
    <div class="info">
      <p class="kicker">Printable pack № {num}</p>
      <h1>{name}</h1>
      <p class="spec">{pack.pages}-page PDF · {pack.sheets} artwork sheets · US Letter</p>
      <a class="button buy" href="{checkout(pack)}">Buy this pack · ${pack.price} USD <span aria-hidden="true">→</span></a>
      <p class="note">Pay once. Waffo lists <strong>Supper Swap</strong> at checkout.</p>
      <p>{escape(pack.contents)}</p>
      <p class="note">Digital download for personal use. No physical items are shipped.</p>
      <div class="links">{sample_link}
        <a href="../index.html#bundle">All nine packs · ${BUNDLE_PRICE}</a>
      </div>
      <details>
        <summary>How do I get my PDF?</summary>
        <p>After payment, follow the link back to the shop. Save the PDF from the download page.
        If it does not open, <a href="../terms.html#contact">contact the shop</a> before paying again.</p>
      </details>
      <details>
        <summary>Which pages should I print?</summary>
        <p>Page 1 is the cover and page 2 is the guide. Print pages 3–{pack.pages} at actual size
        on US Letter paper (8.5 × 11 inches). You can reprint for personal use.</p>
      </details>
    </div>
  </article>"""
    return page(pack.name + " Printable | Junk Journal PDF", description, body,
                path=path, image=image, schema=schema, show_sample=has_sample)


def write(path, text):
    (ROOT / path).write_text(text, encoding="utf-8", newline="\n")


def card(pack):
    num = pack.number
    name = escape(pack.name)
    return f"""      <article class="card">
        <a class="preview" href="p/{num}.html">
          <img src="assets/product_{num}.webp" alt="" width="1024" height="1024" loading="lazy">
          <h3>{name}</h3>
        </a>
        <p class="spec">{pack.pages}-page PDF · {pack.sheets} artwork sheets</p>
        <div class="actions">
          <a href="p/{num}.html" aria-label="View pack details for {name}">View pack</a>
          <a class="button buy" href="{checkout(pack)}" aria-label="Buy {name} for ${pack.price} USD via Waffo">Buy · ${pack.price} <span aria-hidden="true">→</span></a>
        </div>
      </article>"""


def home_page():
    cards = "\n".join(card(pack) for pack in PACKS)
    minimum = min(pack.price for pack in PACKS)
    body = f"""  <div class="hero wrap">
    <div>
      <p class="kicker">Printable ephemera · Digital editions</p>
      <h1>Vintage paper for <em>your journal.</em></h1>
      <p>Start a travel diary with an old railway ticket or tuck a pressed flower beside an apothecary label. Print, cut and layer your own pages at home.</p>
      <div class="actions">
        <a class="button" href="#shop">Shop packs from ${minimum} USD <span aria-hidden="true">↓</span></a>
        <a href="download-00.html">Try a free butterfly sheet</a>
      </div>
    </div>
    <a class="cover" href="p/01.html">
      <img src="assets/hero.jpg" alt="Botanical labels, scissors and lavender on a wooden table"
           width="1000" height="1000" fetchpriority="high">
      <span>№ 01 &nbsp; Botanical Apothecary Labels &nbsp; ↗</span>
    </a>
  </div>
  <section id="bundle">
    <div class="wrap offer">
      <div>
        <p class="kicker">Complete collection · Save {SAVING / TOTAL:.0%}</p>
        <h2>All nine packs in one purchase</h2>
        <p>Get {SHEETS} artwork sheets for ${BUNDLE_PRICE} instead of ${TOTAL} separately.
        Download nine individual PDFs after payment.</p>
        <p class="note">The files total {PAGES} pages including covers and guides.
        Each pack starts with a cover and a printing guide.</p>
      </div>
      <div>
        <a class="button buy" href="{checkout()}">Get all nine · ${BUNDLE_PRICE} USD <span aria-hidden="true">→</span></a>
        <p class="note">Save ${SAVING} · One-time payment<br>Waffo checkout shows <strong>Supper Swap</strong>.</p>
      </div>
    </div>
  </section>
  <section id="shop" class="wrap">
    <p class="kicker">The print catalogue</p>
    <h2>Choose a pack</h2>
    <p>US Letter PDFs for personal use. Print as often as you like.</p>
    <p class="note">One-time prices in USD. Waffo checkout shows the store name <strong>Supper Swap</strong>.</p>
    <div class="grid">
{cards}
    </div>
  </section>
  <section id="how" class="wrap">
    <div>
      <p class="kicker">From screen to paper</p>
      <h2>How it works</h2>
      <p><a href="download-00.html">Print a free butterfly sheet</a></p>
    </div>
    <div>
      <p><strong>1. Choose a design.</strong> Pick a pack or <a href="#bundle">get all nine</a>. These are digital files for personal use. Nothing ships by post.</p>
      <p><strong>2. Save your files.</strong> After payment through Waffo, return to the shop and save each PDF. If a download fails, <a href="terms.html#contact">contact us</a> before paying again.</p>
      <p><strong>3. Print at actual size.</strong> Use US Letter paper (8.5 × 11 inches). The artwork starts on page 3 in each paid pack. Cut out the pieces you like.</p>
    </div>
  </section>"""
    return page("Vintage Printables for Junk Journals",
                "Explore nine printable packs for journals and collage. Try a free butterfly sheet or download "
                f"all {SHEETS} artwork sheets for ${BUNDLE_PRICE}. Personal use, US Letter PDFs.", body, show_sample=True)


def sample_page():
    pack = SAMPLE_PACK
    body = f"""  <article class="product sample wrap">
    <div class="info">
      <p class="kicker">Free sample · No checkout</p>
      <h1>Six butterfly specimen cards</h1>
      <p>Try one sheet from the Butterfly &amp; Insect Specimens pack. The PDF has two pages.
      Print <strong>page 2</strong> at actual size on US Letter paper.</p>
      <a class="button" href="downloads/00_Free_Sample.pdf" download>Download free PDF <span aria-hidden="true">↓</span></a>
      <p class="note">No email or card required. For personal use.</p>
      <p><a href="downloads/00_Free_Sample.pdf#page=2">Open the PDF in your browser</a></p>
    </div>
    <div class="upgrade">
      <a href="p/{pack.number}.html"><img src="assets/product_{pack.number}.webp" width="1024" height="1024"
        alt="View the Butterfly and Insect Specimens pack"></a>
      <div>
        <p class="kicker">The full pack</p>
        <h2>{escape(pack.name)}</h2>
        <p>{pack.sheets} artwork sheets including the sample, plus a cover and guide.</p>
        <a class="button buy" href="{checkout(pack)}">Buy full pack · ${pack.price} USD <span aria-hidden="true">→</span></a>
        <p class="note">Pay once. Waffo lists <strong>Supper Swap</strong> at checkout.</p>
      </div>
    </div>
  </article>"""
    return page("Free Printable Butterfly Specimen Cards",
                "Print six butterfly specimen cards on one US Letter sheet. A free PDF for your journal, no checkout required.",
                body, path="download-00.html", image=f"product_{pack.number}.png")


def main():
    write("index.html", home_page())
    write("download-00.html", sample_page())
    paths = ["", "terms.html", "privacy.html", "download-00.html"]
    for pack in PACKS:
        path = f"p/{pack.number}.html"
        write(path, product(pack))
        paths.append(path)
    entries = "".join(f"  <url><loc>{SITE}{path}</loc></url>\n" for path in paths)
    write("sitemap.xml", '<?xml version="1.0" encoding="UTF-8"?>\n'
          '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
          + entries + "</urlset>\n")


if __name__ == "__main__":
    main()
