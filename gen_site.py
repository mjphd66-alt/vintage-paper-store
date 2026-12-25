# -*- coding: utf-8 -*-
"""Generate a static marketing site for Waffo KYB review."""
import os, csv, shutil

BASE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.abspath(os.path.join(BASE, "..", "2026-12-21"))
ASSETS = os.path.join(BASE, "assets")
os.makedirs(ASSETS, exist_ok=True)

EMAIL = "mjphd66@gmail.com"

rows = []
with open(os.path.join(SRC, "Payhip上架填写表.csv"), encoding="utf-8-sig") as f:
    for r in csv.DictReader(f):
        if r["序号"] == "00":
            continue
        rows.append(r)

# Permanent Waffo product purchase links (never expire; API checkout sessions expire in 24h).
# Buyer opens the product link -> Waffo creates a fresh checkout session server-side.
STORE_SLUG = "supper-swap-qcnykv9e"
PRODUCT_IDS = {
    "01": "PROD_6A4RhD9L4DAlG6A3bDNCXK",
    "02": "PROD_43lJ9Dbp0gfvv3CwnDsnbD",
    "03": "PROD_3tlct2F8mjDk33POdS0XM2",
    "04": "PROD_1hkt4g0S3ViFEL2FNYUwdF",
    "05": "PROD_2FIvcGpsZLj5E0mdmoSPEU",
    "06": "PROD_4GQbPNB3hCYbE6WdhNcNWb",
    "07": "PROD_0bpuB9MH0vTePH3bZomI1A",
    "08": "PROD_2qVs60t4TEO8gVpPt282xG",
    "09": "PROD_0S5IwGau5fNXlmmzVdyrRS",
}
SITE_BASE = "https://mjphd66-alt.github.io/vintage-paper-store"
checkout = {
    num: "https://pancake.waffo.ai/store/%s/product/%s?success_url=%s/download/%s.html"
    % (STORE_SLUG, pid, SITE_BASE, num)
    for num, pid in PRODUCT_IDS.items()
}

cover_map = {str(i).zfill(2): "%02d_首图_场景.png" % i for i in range(1, 10)}
img_dir = os.path.join(SRC, "产品PDF", "Etsy首图成品")
for num, fn in cover_map.items():
    src = os.path.join(img_dir, fn)
    if os.path.exists(src):
        shutil.copy(src, os.path.join(ASSETS, "product_%s.png" % num))

hero = os.path.join(SRC, "产品PDF", "首图场景", "scene_botanical.png")
if os.path.exists(hero):
    from PIL import Image
    im = Image.open(hero).convert("RGB")
    im.thumbnail((1000, 1000))
    im.save(os.path.join(ASSETS, "hero.jpg"), quality=82)

def esc(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def short_name(title):
    return title.split(",")[0].strip()

def price_of(r):
    return r["Price (USD)"].replace("USD", "").replace("$", "").strip()

cards = []
for r in rows:
    num = r["序号"]
    name = short_name(r["Title"])
    desc = esc(r["Description"])[:260]
    price = price_of(r)
    img = "assets/product_%s.png" % num
    has_img = os.path.exists(os.path.join(BASE, img))
    img_tag = '<img src="%s" alt="%s" loading="lazy">' % (img, esc(name)) if has_img else ""
    cards.append("""
    <article class="card">
      <div class="thumb">__IMG__</div>
      <div class="card-body">
        <h3>__NAME__</h3>
        <p>__DESC__</p>
        <div class="meta"><span class="price">$__PRICE__</span><span class="onetime">One-time purchase</span></div>
        <ul class="includes">
          <li>Instant PDF download (US Letter, 300 DPI)</li>
          <li>Print at home, cut &amp; layer into journals</li>
          <li>Personal use, unlimited prints</li>
        </ul>
        <a class="buy" href="__BUY__" target="_blank" rel="noopener">Get this pack →</a>
      </div>
    </article>""".replace("__IMG__", img_tag).replace("__NAME__", '<a href="p/%s.html" style="color:inherit;text-decoration:none">%s</a>' % (num, esc(name))).replace("__DESC__", desc).replace("__PRICE__", esc(price)).replace("__BUY__", checkout.get(num, "#shop")))

products_html = "\n".join(cards)

INDEX_TPL = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Vintage Paper Co. — Printable Ephemera for Junk Journals</title>
<meta name="description" content="Printable vintage ephemera and junk journal supplies. Instant PDF downloads for collage, scrapbooking, and creative journaling.">
<link rel="canonical" href="https://mjphd66-alt.github.io/vintage-paper-store/">
<link rel="sitemap" type="application/xml" href="sitemap.xml">
<meta property="og:site_name" content="Vintage Paper Co.">
<meta property="og:type" content="website">
<meta property="og:url" content="https://mjphd66-alt.github.io/vintage-paper-store/">
<meta property="og:title" content="Vintage Paper Co. — Printable Ephemera for Junk Journals">
<meta property="og:description" content="Nine instant-download vintage printables for junk journals, scrapbooks and collage. One-time purchase, US Letter 300 DPI.">
<meta property="og:image" content="https://mjphd66-alt.github.io/vintage-paper-store/assets/hero.jpg">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:image" content="https://mjphd66-alt.github.io/vintage-paper-store/assets/hero.jpg">
<style>
:root{--ink:#2b2622;--cream:#f6f0e4;--sepia:#8a6f4e;--sage:#7c8b6f;--line:#ddd2bd;--bg:#fffdf8}
*{box-sizing:border-box}body{margin:0;font-family:Georgia,'Times New Roman',serif;color:var(--ink);background:var(--bg);line-height:1.65}
header{background:var(--ink);color:var(--cream);padding:18px 6vw;display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px}
header .logo{font-size:22px;letter-spacing:1px}header nav a{color:var(--cream);text-decoration:none;margin-left:20px;font-size:14px}
header nav a:hover{text-decoration:underline}
.hero{background:var(--cream);padding:70px 6vw;display:flex;gap:50px;align-items:center;flex-wrap:wrap}
.hero-text{flex:1 1 360px}.hero-text h1{font-size:44px;line-height:1.15;margin:0 0 18px}
.hero-text p{font-size:18px;color:#5a5348;max-width:520px}
.hero-img{flex:1 1 320px;max-width:420px}.hero-img img{width:100%;border-radius:6px;box-shadow:0 12px 30px rgba(0,0,0,.15)}
.cta{display:inline-block;background:var(--sepia);color:#fff;padding:13px 28px;border-radius:4px;text-decoration:none;margin-top:18px;font-size:16px}
.cta:hover{background:#6f583c}
.cta.alt{background:transparent;color:var(--sepia);border:1px solid var(--sepia);margin-left:10px}
.cta.alt:hover{background:var(--cream)}
section{padding:60px 6vw}section.alt{background:var(--cream)}
h2{font-size:32px;border-bottom:2px solid var(--line);padding-bottom:12px;margin-top:0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:26px}
.card{background:#fff;border:1px solid var(--line);border-radius:8px;overflow:hidden;display:flex;flex-direction:column}
.thumb{height:210px;background:#efe7d6;overflow:hidden}.thumb img{width:100%;height:100%;object-fit:cover}
.card-body{padding:20px;display:flex;flex-direction:column;flex:1}
.card h3{font-size:19px;margin:0 0 10px}.card p{font-size:14px;color:#5a5348;flex:1}
.meta{display:flex;justify-content:space-between;align-items:center;margin:12px 0}
.price{font-size:24px;color:var(--sepia);font-weight:bold}.onetime{font-size:12px;color:var(--sage);text-transform:uppercase;letter-spacing:.5px}
.includes{margin:0;padding-left:18px;font-size:13px;color:#6b6357}.includes li{margin:3px 0}
.buy{display:block;text-align:center;background:var(--sepia);color:#fff;text-decoration:none;padding:11px;border-radius:4px;margin-top:16px;font-size:15px}
.buy:hover{background:#6f583c}
.how{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:24px;margin-top:20px}
.how div{text-align:center;padding:20px}.how .n{font-size:34px;color:var(--sepia)}
footer{background:var(--ink);color:var(--cream);padding:40px 6vw;text-align:center;font-size:14px}
footer a{color:var(--cream);margin:0 12px}footer .em{margin-top:12px}
@media(max-width:640px){.hero-text h1{font-size:32px}section{padding:40px 6vw}}
</style>
</head>
<body>
<header>
  <div class="logo">Vintage Paper Co.</div>
  <nav><a href="#shop">Shop</a><a href="#how">How it works</a><a href="terms.html">Terms</a><a href="privacy.html">Privacy</a><a href="mailto:__EMAIL__">Contact</a></nav>
</header>

<div class="hero">
  <div class="hero-text">
    <h1>Vintage ephemera for the art of junk journaling.</h1>
    <p>Printable label packs, ticket stubs, specimen cards and decorative paper for junk journals, scrapbooks, collage and slow crafting. Designed in warm sepia, sage and indigo palettes. Download instantly and print at home.</p>
    <a class="cta" href="#shop">Browse the collection</a>
    <a class="cta alt" href="download-00.html">Get a free sample</a>
  </div>
  <div class="hero-img"><img src="assets/hero.jpg" alt="Vintage botanical apothecary printables laid out on a desk"></div>
</div>

<section id="bundle" style="background:#efe6d4;border-bottom:2px solid var(--sepia)">
  <div style="display:flex;gap:36px;align-items:center;flex-wrap:wrap;max-width:1100px;margin:0 auto">
    <div style="flex:1 1 260px"><img src="assets/hero.jpg" alt="Complete vintage printables collection" style="width:100%;max-width:360px;border-radius:8px;box-shadow:0 10px 24px rgba(0,0,0,.12)"></div>
    <div style="flex:1 1 340px">
      <div style="display:inline-block;background:var(--sepia);color:#fff;padding:5px 14px;border-radius:20px;font-size:12px;letter-spacing:1px;text-transform:uppercase">Save 49% · Complete Collection</div>
      <h2 style="border:0;padding:0;margin:14px 0 10px">All 9 packs, one instant download</h2>
      <p style="color:#4a443c;font-size:16px">Get every vintage ephemera pack — 79 printable pages in total for junk journals, scrapbooks, collage and slow crafting. Buy separately for $48.60, or take the full collection for <strong>$24.90</strong>.</p>
      <ul class="includes" style="font-size:14px;margin:14px 0">
        <li>All 9 printable packs (US Letter, 300 DPI)</li>
        <li>Instant PDF download — no account or shipping</li>
        <li>Personal use, unlimited prints</li>
      </ul>
      <a class="cta" href="https://pancake.waffo.ai/store/supper-swap-qcnykv9e/product/PROD_1TjXbAaYLJnZJzEuzVaeWk?success_url=https%3A%2F%2Fmjphd66-alt.github.io%2Fvintage-paper-store%2Fdownload%2Fbundle.html" target="_blank" rel="noopener">Get the Complete Collection — $24.90 →</a>
    </div>
  </div>
</section>

<section id="shop">
  <h2>The Collection</h2>
  <p style="color:#5a5348;max-width:640px">Every pack is a one-time purchase — a printable PDF delivered instantly after checkout. No subscription, no account required. Print as many copies as you like for personal use.</p>
  <div class="grid">
__PRODUCTS__
  </div>
</section>

<section id="how" class="alt">
  <h2>How it works</h2>
  <div class="how">
    <div><div class="n">1</div><h3>Choose a pack</h3><p>Pick the printable collection that fits your journal or craft project.</p></div>
    <div><div class="n">2</div><h3>Download instantly</h3><p>Your PDF is available right after checkout. No shipping, no waiting.</p></div>
    <div><div class="n">3</div><h3>Print &amp; create</h3><p>Print at full size on US Letter paper, cut out the pieces, and start layering.</p></div>
  </div>
</section>

<footer>
  <div><strong>Vintage Paper Co.</strong> — digital printables for creative people.</div>
  <div style="margin-top:10px"><a href="terms.html">Terms of Service</a><a href="privacy.html">Privacy Policy</a><a href="#shop">Shop</a></div>
  <div class="em">Questions? Email <a href="mailto:__EMAIL__" style="margin:0">__EMAIL__</a> — we reply within 1–2 business days.</div>
  <div style="margin-top:14px;font-size:12px;opacity:.7">All products are digital downloads. No physical item is shipped. &copy; 2026 Vintage Paper Co.</div>
</footer>
</body>
</html>"""

index_html = INDEX_TPL.replace("__EMAIL__", EMAIL).replace("__PRODUCTS__", products_html)
with open(os.path.join(BASE, "index.html"), "w", encoding="utf-8") as f:
    f.write(index_html)

COMMON_STYLE = """
<style>
:root{--ink:#2b2622;--cream:#f6f0e4;--line:#ddd2bd}*{box-sizing:border-box}
body{margin:0;font-family:Georgia,'Times New Roman',serif;color:var(--ink);background:#fffdf8;line-height:1.7}
header{background:var(--ink);color:var(--cream);padding:18px 6vw}header a{color:var(--cream);text-decoration:none;font-size:15px}
main{max-width:820px;margin:0 auto;padding:50px 6vw}h1{font-size:34px;border-bottom:2px solid var(--line);padding-bottom:12px}
h2{font-size:22px;margin-top:32px}p,li{color:#4a443c;font-size:15px}
footer{background:var(--ink);color:var(--cream);padding:30px 6vw;text-align:center;font-size:13px}
footer a{color:var(--cream);margin:0 10px}
</style>
"""

TERMS_TPL = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Terms of Service — Vintage Paper Co.</title>__STYLE__</head><body>
<header><a href="index.html">&larr; Back to store</a></header>
<main>
<h1>Terms of Service</h1>
<p>Last updated: December 21, 2026</p>
<p>These Terms of Service govern your use of Vintage Paper Co. ("we", "us") and the digital products sold through this store. By purchasing or downloading a product, you agree to these terms.</p>

<h2>Digital products</h2>
<p>All items in this store are digital downloads. You receive a PDF file immediately after completing checkout. No physical goods are shipped. Each file is intended for personal, non-commercial use unless a commercial license is explicitly stated on the product page.</p>

<h2>Payment &amp; pricing</h2>
<p>All prices are listed in USD and charged as a one-time payment. Payments are processed by Waffo, acting as Merchant of Record, which handles payment processing and applicable sales tax/VAT. Prices are shown on each product's pricing section before checkout. We do not charge hidden fees.</p>

<h2>Refunds</h2>
<p>Due to the instant, non-returnable nature of digital files, all sales are final. If a file is damaged or you experience a download problem, contact us at the email below and we will provide a replacement or a refund at our discretion.</p>

<h2>License &amp; intellectual property</h2>
<p>You may print and use the files for personal projects, journals, and gifts. You may not resell, redistribute, or claim the original artwork as your own. The vintage-style layouts in these files are originally generated and do not reproduce any third-party trademark or copyrighted work.</p>

<h2>Contact</h2>
<p>Questions about these terms: <a href="mailto:__EMAIL__">__EMAIL__</a>. We aim to respond within 1–2 business days.</p>
</main>
<footer><a href="index.html">Shop</a><a href="privacy.html">Privacy Policy</a></footer>
</body></html>"""

with open(os.path.join(BASE, "terms.html"), "w", encoding="utf-8") as f:
    f.write(TERMS_TPL.replace("__STYLE__", COMMON_STYLE).replace("__EMAIL__", EMAIL))

PRIVACY_TPL = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Privacy Policy — Vintage Paper Co.</title>__STYLE__</head><body>
<header><a href="index.html">&larr; Back to store</a></header>
<main>
<h1>Privacy Policy</h1>
<p>Last updated: December 21, 2026</p>
<p>This Privacy Policy explains what information is collected when you visit Vintage Paper Co. and make a purchase, and how it is used.</p>

<h2>Information we collect</h2>
<ul>
<li><strong>Contact information:</strong> the email address you provide at checkout or when contacting us.</li>
<li><strong>Payment information:</strong> payments are processed by Waffo (Merchant of Record). We do not store your full card details. Billing data is handled securely by Waffo under its own privacy policy.</li>
<li><strong>Usage data:</strong> basic, non-identifying analytics may be collected to understand which products visitors are interested in.</li>
</ul>

<h2>How we use information</h2>
<p>We use your email to deliver your purchase, respond to support requests, and — only if you opted in — send occasional updates about new products. We do not sell your personal information to third parties.</p>

<h2>Data retention &amp; your rights</h2>
<p>You may request access to, correction of, or deletion of your personal data at any time by emailing us. We retain order records only as long as needed to provide support and comply with legal and tax obligations.</p>

<h2>Cookies</h2>
<p>This site uses only essential cookies required for basic functionality and checkout. No advertising or cross-site tracking cookies are used.</p>

<h2>Contact</h2>
<p>For privacy requests: <a href="mailto:__EMAIL__">__EMAIL__</a>. We aim to respond within 1–2 business days.</p>
</main>
<footer><a href="index.html">Shop</a><a href="terms.html">Terms of Service</a></footer>
</body></html>"""

with open(os.path.join(BASE, "privacy.html"), "w", encoding="utf-8") as f:
    f.write(PRIVACY_TPL.replace("__STYLE__", COMMON_STYLE).replace("__EMAIL__", EMAIL))

# Keep paid PDFs out of search indexes so buyers cannot bypass checkout.
with open(os.path.join(BASE, "robots.txt"), "w", encoding="utf-8") as f:
    f.write("User-agent: *\nDisallow: /download\nSitemap: %s/sitemap.xml\n" % SITE_BASE)

with open(os.path.join(BASE, "sitemap.xml"), "w", encoding="utf-8") as f:
    f.write('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n')
    for path in ("", "terms.html", "privacy.html"):
        f.write("  <url><loc>%s/%s</loc></url>\n" % (SITE_BASE, path))
    f.write("</urlset>\n")

print("Generated HTML:", [f for f in os.listdir(BASE) if f.endswith('.html')])
print("Assets:", len(os.listdir(ASSETS)), "files")
print("Products:", len(rows))
