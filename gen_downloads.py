# -*- coding: utf-8 -*-
"""Build public download pages + copy PDFs for post-payment delivery.

Each checkout successUrl points to download-XX.html, which serves the matching PDF.
"""
import os, csv, shutil

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(BASE, "..", "2026-12-21"))
PDFDIR = os.path.join(SRC, "产品PDF")
DL = os.path.join(BASE, "downloads")
os.makedirs(DL, exist_ok=True)

EMAIL = "mjphd66@gmail.com"
SITE = "https://mjphd66-alt.github.io/vintage-paper-store/"

PDFS = {
    "00": "00_免费样品_Free_Sample.pdf",
    "01": "01_Botanical_Apothecary_Labels.pdf",
    "02": "02_Retro_Travel_Ephemera.pdf",
    "03": "03_Celestial_Alchemy_Circles.pdf",
    "04": "04_Victorian_Correspondence.pdf",
    "05": "05_Butterfly_Insect_Specimens.pdf",
    "06": "06_Antique_Maps_Nautical.pdf",
    "07": "07_Vintage_Advertising_Labels.pdf",
    "08": "08_Victorian_Seed_Packets.pdf",
    "09": "09_Vintage_Sheet_Music.pdf",
}

SLUGS = {
    "00": "Free_Sample",
    "01": "Botanical_Apothecary_Labels",
    "02": "Retro_Travel_Ephemera",
    "03": "Celestial_Alchemy_Circles",
    "04": "Victorian_Correspondence",
    "05": "Butterfly_Insect_Specimens",
    "06": "Antique_Maps_Nautical",
    "07": "Vintage_Advertising_Labels",
    "08": "Victorian_Seed_Packets",
    "09": "Vintage_Sheet_Music",
}

names = {}
with open(os.path.join(SRC, "Payhip上架填写表.csv"), encoding="utf-8-sig") as f:
    for r in csv.DictReader(f):
        names[r["序号"]] = r["Title"].split(",")[0].strip()

STYLE = """
<style>
:root{--ink:#2b2622;--cream:#f6f0e4;--sepia:#8a6f4e;--line:#ddd2bd}
*{box-sizing:border-box}body{margin:0;font-family:Georgia,'Times New Roman',serif;color:var(--ink);background:#fffdf8;line-height:1.7}
header{background:var(--ink);color:var(--cream);padding:18px 6vw}header a{color:var(--cream);text-decoration:none;font-size:15px}
main{max-width:760px;margin:0 auto;padding:50px 6vw}
.badge{display:inline-block;background:#e8f0e4;color:#46603c;padding:6px 14px;border-radius:20px;font-size:13px;letter-spacing:.5px}
h1{font-size:36px;line-height:1.2;margin:18px 0 10px}
p{color:#4a443c;font-size:16px}
.box{background:var(--cream);border:1px solid var(--line);border-radius:10px;padding:28px;margin:28px 0;text-align:center}
.btn{display:inline-block;background:var(--sepia);color:#fff;text-decoration:none;padding:15px 34px;border-radius:5px;font-size:17px;font-weight:bold}
.btn:hover{background:#6f583c}
small{color:#6b6357;font-size:13px}
ol{color:#4a443c}li{margin:8px 0}
footer{background:var(--ink);color:var(--cream);padding:30px 6vw;text-align:center;font-size:13px}
footer a{color:var(--cream);margin:0 10px}
</style>
"""

TPL = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Your download is ready — Vintage Paper Co.</title>
<meta name="robots" content="noindex,nofollow">__STYLE__</head><body>
<header><a href="index.html">&larr; Back to the collection</a></header>
<main>
<span class="badge">PAYMENT COMPLETE</span>
<h1>Your printable is ready.</h1>
<p>Thank you for your order! Your <strong>__NAME__</strong> PDF is ready to download. Save it to your computer before closing this page.</p>
<div class="box">
  <a class="btn" href="downloads/__FILE__" download>Download your PDF &darr;</a>
  <p><small>US Letter size &middot; 300 DPI &middot; Instant digital download</small></p>
</div>
<h2>Printing tips</h2>
<ol>
  <li>Print at 100% / actual size on US Letter paper (cream paper looks lovely).</li>
  <li>Cut out the elements with scissors or a craft knife.</li>
  <li>Layer into junk journals, scrapbooks, collages or gift tags.</li>
</ol>
<p>If the download does not start, <a href="downloads/__FILE__">click here</a>. For any problem, email <a href="mailto:__EMAIL__">__EMAIL__</a> and we will send the file directly.</p>
<p><small>Personal use only. No physical item is shipped. &copy; 2026 Vintage Paper Co.</small></p>
</main>
<footer><a href="index.html">Shop</a><a href="terms.html">Terms</a><a href="privacy.html">Privacy</a></footer>
</body></html>
"""

for num, srcname in PDFS.items():
    src = os.path.join(PDFDIR, srcname)
    if not os.path.exists(src):
        print("MISSING", src)
        continue
    ascii_name = "%s_%s.pdf" % (num, SLUGS[num])
    shutil.copy2(src, os.path.join(DL, ascii_name))
    html = (TPL.replace("__STYLE__", STYLE)
               .replace("__NAME__", names.get(num, "printable pack"))
               .replace("__FILE__", ascii_name)
               .replace("__EMAIL__", EMAIL))
    with open(os.path.join(BASE, "download-%s.html" % num), "w", encoding="utf-8") as f:
        f.write(html)
    print("built download-%s.html -> downloads/%s" % (num, ascii_name))

print("Done. Download pages:", len([f for f in os.listdir(BASE) if f.startswith("download-") and f.endswith(".html")]))
