"""Refresh existing delivery HTML only. Never copy files or create a public download index.

Static HTML cannot verify payment. Access control requires server-side fulfillment.
"""
from html import escape

from gen_site import PACKS, ROOT, write

TPL = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex,nofollow,noarchive">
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
  <div class="badge">Personal use · Digital download</div>
  <h1>__TITLE__</h1>
  <p>__BLURB__</p>
  <a class="dl" href="files/__PDF__" download>Download your PDF ⬇</a>
  <div class="note">US Letter · 300 DPI · personal use · unlimited prints</div>

  <div class="steps">
    <h3>How to get the best result</h3>
    <ol>
      <li>Download the PDF to your computer.</li>
      <li>Print the artwork from page 3 onward at <strong>100% scale</strong> on cream or white paper.</li>
      <li>Cut along the outlines and layer into your journal, scrapbook or collage.</li>
      <li>Tip: print on the back of old book pages for authentic vintage texture.</li>
    </ol>
  </div>

  <p class="note">Having trouble? <a href="../terms.html#contact">Contact the shop</a> for help.</p>
</div>
</body></html>
"""


def main():
    for pack in PACKS:
        # Only refresh existing pages. The collection page is maintained separately.
        page = f"download/{pack.number}.html"
        if not (ROOT / page).is_file():
            raise FileNotFoundError("Missing delivery page")
        blurb = f"{pack.pages} pages including {pack.sheets} artwork sheets, a cover and a guide."
        html = (TPL.replace("__TITLE__", escape(pack.name))
                .replace("__BLURB__", blurb)
                .replace("__PDF__", pack.number + ".pdf"))
        write(page, html)


if __name__ == "__main__":
    main()
