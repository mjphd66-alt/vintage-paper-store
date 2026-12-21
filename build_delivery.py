# -*- coding: utf-8 -*-
"""Build post-payment delivery pages for the 10 Waffo products.

Generates:
  download/files/<id>.pdf   - publicly downloadable PDF copies
  download/<id>.html        - a "thank you / download" page per product
  download/index.html       - simple index of all download pages
  delivery_manifest.json    - maps product id -> checkout successUrl + pdf file

The checkout successUrl for each product points to download/<id>.html.
After Waffo redirects a paid buyer there, the page offers the PDF download.
"""
import os, json, shutil

BASE = os.path.dirname(os.path.abspath(__file__))
SRC_PDF = os.path.abspath(os.path.join(BASE, "..", "2026-12-21", "产品PDF"))
DL = os.path.join(BASE, "download")
FILES = os.path.join(DL, "files")
SITE_BASE = "https://mjphd66-alt.github.io/vintage-paper-store"
os.makedirs(FILES, exist_ok=True)

# id, pdf filename, display title, short blurb
PRODUCTS = [
    ("00", "00_免费样品_Free_Sample.pdf", "Free Butterfly Specimen Sample", "A little taste of the collection — 2 specimen cards to try."),
    ("01", "01_Botanical_Apothecary_Labels.pdf", "Botanical Apothecary Labels", "9 printable pages of vintage herb labels, seals and specimen cards."),
    ("02", "02_Retro_Travel_Ephemera.pdf", "Retro Travel Ephemera", "8 printable pages of boarding passes, tickets and luggage tags."),
    ("03", "03_Celestial_Alchemy_Circles.pdf", "Celestial Alchemy Kit", "8 pages of alchemy circles, moon phases and zodiac cards."),
    ("04", "04_Victorian_Correspondence.pdf", "Victorian Correspondence", "8 pages of romantic stationery, envelopes and wax seals."),
    ("05", "05_Butterfly_Insect_Specimens.pdf", "Butterfly & Insect Specimens", "9 pages of specimen cards, study plates and collector tags."),
    ("06", "06_Antique_Maps_Nautical.pdf", "Antique Maps & Nautical Charts", "8 pages of map fragments, compass roses and port labels."),
    ("07", "07_Vintage_Advertising_Labels.pdf", "Vintage Advertising Labels", "8 pages of old general store labels, seals and coupons."),
    ("08", "08_Victorian_Seed_Packets.pdf", "Victorian Seed Packets", "8 pages of seed packets, plant labels and garden tags."),
    ("09", "09_Vintage_Sheet_Music.pdf", "Vintage Sheet Music", "8 pages of sheet music, concert tickets and composer labels."),
]

TPL = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Your download is ready — __TITLE__ | Vintage Paper Co.</title>
<style>
:root{--ink:#2b2622;--cream:#f6f0e4;--sepia:#8a6f4e;--line:#ddd2bd;--bg:#fffdf8}
*{box-sizing:border-box}body{margin:0;font-family:Georgia,'Times New Roman',serif;color:var(--ink);background:var(--bg);line-height:1.7}
.wrap{max-width:720px;margin:0 auto;padding:48px 22px;text-align:center}
.badge{display:inline-block;background:var(--cream);border:1px solid var(--line);border-radius:20px;padding:6px 16px;font-size:13px;color:#5a5348}
h1{font-size:36px;margin:22px 0 10px;line-height:1.2}
p{color:#5a5348;font-size:16px}
.dl{display:inline-block;background:var(--sepia);color:#fff;padding:16px 34px;border-radius:6px;text-decoration:none;font-size:18px;margin:24px 0 10px}
.dl:hover{background:#6f583c}
.note{font-size:13px;color:#7a7266;margin-top:8px}
.steps{text-align:left;background:var(--cream);border:1px solid var(--line);border-radius:8px;padding:18px 24px;margin-top:28px;font-size:14px}
.steps h3{margin:0 0 8px;font-size:16px} .steps ol{margin:0;padding-left:20px} .steps li{margin:6px 0}
footer{margin-top:40px;font-size:13px;color:#7a7266}footer a{color:var(--sepia)}
</style></head>
<body>
<div class="wrap">
  <div class="badge">✓ Payment complete — thank you!</div>
  <h1>Your printable is ready.</h1>
  <p>__BLURB__</p>
  <a class="dl" href="files/__PDF__" download>Download your PDF ⬇</a>
  <div class="note">US Letter · 300 DPI · personal use · unlimited prints</div>

  <div class="steps">
    <h3>How to get the best result</h3>
    <ol>
      <li>Download the PDF to your computer.</li>
      <li>Open it and print at <strong>100% scale</strong> on cream or white paper.</li>
      <li>Cut along the outlines and layer into your journal, scrapbook or collage.</li>
      <li>Tip: print on the back of old book pages for authentic vintage texture.</li>
    </ol>
  </div>

  <p class="note">Having trouble? Email <a href="mailto:mjphd66@gmail.com">mjphd66@gmail.com</a> and we'll help right away.</p>
</div>
</body></html>
"""

manifest = []
for pid, pdf, title, blurb in PRODUCTS:
    src = os.path.join(SRC_PDF, pdf)
    if not os.path.exists(src):
        print("MISSING PDF:", pdf)
        continue
    # public filename: <id>.pdf (avoid non-ascii in URL)
    pub = pid + ".pdf"
    shutil.copy(src, os.path.join(FILES, pub))
    page = pid + ".html"
    html = (TPL.replace("__TITLE__", title).replace("__BLURB__", blurb)
               .replace("__PDF__", pub))
    with open(os.path.join(DL, page), "w", encoding="utf-8") as f:
        f.write(html)
    manifest.append({
        "id": pid,
        "title": title,
        "pdf_file": "download/files/" + pub,
        "successUrl": SITE_BASE + "/download/" + page,
    })

with open(os.path.join(BASE, "delivery_manifest.json"), "w", encoding="utf-8") as f:
    json.dump(manifest, f, ensure_ascii=False, indent=2)

# simple index page (not linked publicly; just for reference)
idx = "<!doctype html><meta charset=utf-8><title>Delivery pages</title><h1>Delivery pages</h1><ul>"
for m in manifest:
    idx += '<li><a href="%s.html">%s — %s</a></li>' % (m["id"], m["id"], m["title"])
idx += "</ul>"
with open(os.path.join(DL, "index.html"), "w", encoding="utf-8") as f:
    f.write(idx)

print("Built %d delivery pages + %d PDF copies." % (len(manifest), len(manifest)))
for m in manifest:
    print("  ", m["id"], m["successUrl"])
