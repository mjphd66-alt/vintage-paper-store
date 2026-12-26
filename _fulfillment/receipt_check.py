"""Read one private, frozen SQLite copy. No service, network or merchant client."""
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from html import escape
import os
from pathlib import Path
import re
import sqlite3
import time


ZONE = timezone(timedelta(hours=8))
PRICE_ERRORS = {"currency", "discount", "catalog_price", "tax_total", "tax_rate", "charge"}
REASONS = {
    "currency": "币种不符", "discount": "优惠口径不符", "catalog_price": "标价不符",
    "tax_total": "含税合计不符", "tax_rate": "税率与税额不符", "charge": "实扣不符",
    "amount_format": "金额缺失或格式不明", "price_fields": "缺价格明细",
    "payment_status": "支付状态未核准", "checkout": "结账状态待核",
    "unmatched_reference": "收据未匹配", "order_match": "订单冲突",
    "payment_match": "付款关联冲突", "identifier": "缺识别字段",
    "expiry_order": "过期通知带订单，需核查付款", "expiry_conflict": "过期通知字段不一致",
    "catalog_binding": "缺商品对应证据", "product_name": "商品名不符",
    "product_or_session": "商品或结账关联不符",
}


def valid_time(value):
    return type(value) is int and 0 < value < 4102444800


def stamp(value):
    return datetime.fromtimestamp(value, ZONE).strftime("%Y-%m-%d %H:%M") if valid_time(value) else "时间待核"


def cents(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,10}(\.[0-9]{1,2}0{0,6})?", value):
        dollars, _, fraction = value.partition(".")
        return int(dollars) * 100 + int((fraction + "00")[:2])
    return None


@dataclass(frozen=True)
class Entry:
    code: str
    key: str
    title: str
    evidence: str
    action: str
    priority: int = 0
    matched: bool = False


@contextmanager
def open_copy(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or any(
            Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("Select a standalone snapshot")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.row_factory = sqlite3.Row
        yield db


def inspect_copy(path, now):
    with open_copy(path) as db:
        return collect(db, now)


def archive_states(db, tables, worker, store, mode):
    # The snapshot can show withdrawal. It cannot prove live file or ticket availability.
    if mode == "unknown" or not {"archive_pins", "archive_releases"} <= tables:
        return {}
    source = "receipts" if worker else "sales"
    try:
        rows = db.execute(f"""SELECT s.ref, a.state FROM {source} s
            JOIN archive_pins p ON p.ref=s.ref
            JOIN archive_releases a ON a.product=s.product AND a.sku=s.sku AND a.usd=s.usd
              AND a.title=s.title AND p.revision=a.revision AND p.sha256=a.sha256
              AND p.byte_count=a.byte_count AND p.filename=a.filename
            WHERE a.store=? AND a.mode=?""", (store, mode))
        return {r["ref"]: r["state"] for r in rows}
    except sqlite3.OperationalError:
        return {}


def availability(entry, state):
    if entry.key == "hold":
        return entry
    if state == "revoked":
        return replace(entry, key="withdrawn", title="版本已撤回", priority=0, matched=False,
                       evidence="副本记录停发。" + entry.evidence,
                       action="保留原单核查，勿改发新版或要求重付。")
    if state not in ("listed", "retained"):
        return replace(entry, key="mapping", title="版本映射待核", priority=0, matched=False,
                       evidence="无法确认原版本与当前映射一致。" + entry.evidence,
                       action="请核对原授权及版本状态。暂不能确认取件。")
    return replace(entry, evidence=entry.evidence + " 副本映射相符，实时取件能力待核。")


def collect(db, now):
    tables = {r["name"] for r in db.execute("PRAGMA main.table_list") if r["type"] == "table"}

    def rows(table, fields):
        # Only literal, allowlisted names. Never read cookies, session IDs, URLs or files.
        if table not in tables:
            return []
        available = {r["name"] for r in db.execute("PRAGMA main.table_info(" + table + ")")}
        names = fields.split()
        if not set(names) <= available:
            raise ValueError("Unsupported snapshot layout")
        return db.execute("SELECT " + ",".join(names) + " FROM main." + table).fetchall()

    if len(tables & {"sales", "receipts"}) != 1:
        raise ValueError("Expected one receipt ledger")
    worker = "receipts" in tables
    fields = "ref sku usd created granted payment "
    if worker:
        sales = rows("receipts", fields + "store mode order_id checked")
        holds = rows("reversals", "store mode order_id")
        identities = {(s["store"], s["mode"]) for s in sales + holds}
    else:
        sales = rows("sales", fields + "checkout_order paid_order")
        holds = rows("holds", "order_id")
        identities = {(s["store"], s["mode"]) for s in rows("identity", "store mode")}
    reviews = rows("payment_reviews", "store mode ref order_id reason first_seen")
    identity_present = bool(identities)
    identities.update((s["store"], s["mode"]) for s in reviews)
    if len(identities) > 1:
        raise ValueError("Do not mix stores or environments")
    store, mode = next(iter(identities), (None, None))
    if not identity_present or not re.fullmatch("STO_[A-Za-z0-9]+", store or "") or mode not in ("prod", "test"):
        mode = "unknown"
    complete = {"reversals" if worker else "holds", "settlement_evidence", "payment_reviews"} <= tables

    def orders(s):
        if worker:
            return {s["order_id"]} - {None, ""}
        return {s["checkout_order"], s["paid_order"]} - {None, ""}

    refs = {s["ref"] for s in sales}
    if len(refs) != len(sales) or not all(isinstance(r, str) and r for r in refs):
        raise ValueError("Invalid references")
    by_order = defaultdict(set)
    payments = Counter(s["payment"] for s in sales if s["payment"])
    proof = defaultdict(list)
    signals = defaultdict(dict)
    for s in sales:
        for order in orders(s):
            by_order[order].add(s["ref"])
    for p in rows("settlement_evidence", "ref order_id payment tax_cents charged_cents"):
        proof[p["ref"]].append(p)
        by_order[p["order_id"]].add(p["ref"])
    for r in rows("file_responses", "ref pack first_at"):
        signals[r["ref"]][r["pack"]] = r["first_at"]

    # A review may arrive before its receipt can be identified. Never join by
    # browser, amount, time or the short reference shown to the shop.
    pending = defaultdict(list)
    blocked = {h["order_id"] for h in holds}
    seen = set()
    for r in reviews:
        if r["ref"] in refs and r["order_id"]:
            by_order[r["order_id"]].add(r["ref"])
    for r in reviews:
        order = r["order_id"]
        key = r["ref"]
        if not key and len(by_order[order]) == 1:
            key = next(iter(by_order[order]))
        if key not in refs and key not in proof and order:
            key = ("order", order)
        pending[key or ("order", order)].append(r)

    expiries = {r["ref"]: r for r in rows("checkout_expiries", "ref first_seen restart_ref")}
    states = archive_states(db, tables, worker, store, mode)
    entries = []
    for s in sales:
        ref = s["ref"]
        linked = orders(s)
        linked.update(p["order_id"] for p in proof[ref])
        issues = pending.pop(ref, [])
        linked.update(r["order_id"] for r in issues if r["order_id"])
        seen.update(linked)
        conflict = (len(linked) > 1 or any(len(by_order[o]) > 1 for o in linked)
                    or payments[s["payment"]] > 1 or len(proof[ref]) > 1)
        checked = s["checked"] == 1 if worker else bool(s["checkout_order"])
        paid = s["order_id"] if worker else s["paid_order"]
        entry = classify(s, checked, paid, conflict, bool(linked & blocked), issues,
                         proof[ref], signals[ref], complete, now)
        expiry = expiries.get(ref)
        if entry.key == "window" and expiry and expiry["restart_ref"] and expiry["restart_ref"] not in refs:
            entry = replace(entry, key="restart_pending", title="重开结果待核", priority=0,
                            evidence="副本中已申请重开，未见对应的新收据。",
                            action="查最新副本和商户会话状态，勿重置或重复提交。")
        elif entry.key == "window" and expiry and valid_time(expiry["first_seen"]):
            entry = replace(entry, key="session_expired", title="已验签过期，未关联订单", priority=2,
                            evidence="收到无订单过期通知于 " + stamp(expiry["first_seen"]) + "。",
                            action=("已申请重开，核对后续收据，勿重复操作。" if expiry["restart_ref"] else
                                    "请核对最新状态。若有扣款迹象，先查原单，勿要求重付。"))
        if isinstance(s["sku"], str) and s["sku"].startswith("arc-"):
            entry = availability(entry, states.get(ref))
        entries.append(entry)

    for ref in proof:
        if ref not in refs:
            pending.setdefault(ref, [])  # Evidence without a receipt still needs attention.
    for order in blocked - seen:
        if not by_order[order]:
            pending.setdefault(("order", order), [])
    for key, issues in pending.items():
        related = {r["order_id"] for r in issues}
        if isinstance(key, tuple):
            related.add(key[1])
        else:
            related.update(p["order_id"] for p in proof[key])
        code = "核对号 " + sha256(str(key).encode()).hexdigest()[:10]
        if related & blocked:
            entries.append(hold(code))
        elif issues:
            entries.append(review(code, issues, "未关联到唯一收据。"))
        else:
            entries.append(Entry(code, "missing", "缺对应收据", "仅有付款明细。",
                                 "查同单原始核验结果，不能凭孤立明细交付。"))
    return mode, complete, sorted(entries, key=lambda e: e.priority)


def hold(code):
    return Entry(code, "hold", "退款或拒付", "账本有暂停标记，未区分部分退款、全退和争议。",
                 "先查退款进度和争议期限。保留原记录，暂不计销售，不凭此恢复取件。")


def review(code, issues, extra=""):
    reasons = {r["reason"] for r in issues}
    first = min((r["first_seen"] for r in issues if valid_time(r["first_seen"])), default=None)
    detail = "、".join(sorted({REASONS.get(k, "其他字段待核") for k in reasons}))
    evidence = f"{extra}通知已验签，首次待核 {stamp(first)}。{detail}。"
    if reasons & PRICE_ERRORS:
        return Entry(code, "amount", "金额或币种不符", evidence,
                     "核对同单币种、原价、税、优惠及实扣。差额未解释前保留待核。")
    return Entry(code, "review", "已验签，证据待补", evidence,
                 "核对结账和付款两条通知、商品及订单关联。202 已接收，别等自动重试。")


def classify(s, checked, paid, conflict, blocked, issues, proof, signals, complete, now):
    ref, created, grant = s["ref"], s["created"], s["granted"]
    known_ref = re.fullmatch("[A-Za-z0-9_-]{32}", ref)
    code = ref[:12] if known_ref else "核对号 " + sha256(ref.encode()).hexdigest()[:10]
    if blocked:
        return hold(code)
    if valid_time(grant) and not conflict:
        issues = [r for r in issues if not valid_time(r["first_seen"]) or r["first_seen"] > grant]
    if issues:
        return review(code, issues, "另有授权记录，须排查冲突。" if grant else "")
    if conflict:
        return Entry(code, "conflict", "关联待核", "同一关联有多条不同证据。",
                     "排除重复扣款和错配，暂不核准。")
    price = cents(s["usd"])
    if price == 0 and not any(p["charged_cents"] for p in proof):
        return Entry(code, "free", "免费或零标价", "标价为零，不能证明有付费交易。",
                     "核对是否为赠品。与付费记录分开。", 2)
    p = proof[0] if proof else None
    bound = bool(p and paid and s["payment"] and p["order_id"] == paid and p["payment"] == s["payment"])
    if bound and price is not None:
        tax, gross = p["tax_cents"], p["charged_cents"]
        if type(tax) is not int or tax < 0 or type(gross) is not int or gross != price + tax:
            return Entry(code, "amount", "金额复算不符", "原价加税与实扣无法核平。",
                         "查原始币种、税额和实际付款，先保留待核。")
    valid_sku = isinstance(s["sku"], str) and re.fullmatch("bundle|[0-9]{2}|arc-[a-z][a-z0-9-]{0,39}", s["sku"])
    valid_creation = valid_time(created) and created <= now
    valid_grant = (grant is None or (valid_time(grant) and valid_creation and created <= grant <= now
                                    and checked and bound))
    if not (complete and known_ref and valid_sku and price and valid_creation and valid_grant
            and (not s["payment"] or bound)):
        return Entry(code, "legacy", "历史或缺项", "缺可复核的关联、时间、金额或账本字段。",
                     "保留旧收据权益。查原核验与退款证据，不补猜金额或重置期限。")
    if grant is None:
        if checked or s["payment"] or proof or paid:
            evidence = "付款明细已记，收据未完成" if proof else "仅有结账关联，缺完整付款证据"
            return Entry(code, "partial", "两条通知尚未核齐", evidence + "。创建于 " + stamp(created),
                         "现在核对缺失的通知或未完成的写入。不要求买家再付。")
        expired = now >= created + 1800
        return Entry(code, "window", "本地计时结束，状态待核" if expired else "仅创建结账窗口",
                     "副本中未见付款确认，不能推断取消或流失。创建于 " + stamp(created),
                     "核对原会话与付款通知，勿凭时间要求重付。窗口重开不算新成交。", 0 if expired else 2)

    first = min((t for pack, t in signals.items()
                 if isinstance(pack, str) and valid_time(t)
                 and (re.fullmatch("[0-9]{2}", pack) if s["sku"] == "bundle" else pack == s["sku"])
                 and grant <= t <= now and t < grant + 86400), default=None)
    prefix = "两条通知同单，原价加税与实扣相符。"
    if first:
        return Entry(code, "response", "有文件响应", prefix + "首次生成 200 响应 " + stamp(first),
                     "仅说明至少一份文件生成响应。若仍未收到，核对原收据和缺少的文件。", 2, True)
    deadline = grant + 86400
    expired = now >= deadline
    return Entry(code, "expired" if expired else "unseen",
                 "已确认，取件窗口已过" if expired else "已确认，未见文件响应",
                 prefix + "授权于 " + stamp(grant) + "。未记录响应也可能是漏记。",
                 "按原单复核权益和退款状态，走原售后流程。不要让买家重购。" if expired else
                 "在 " + stamp(deadline) + " 前优先核查。请核对原凭据和实时文件状态，勿要求重付。",
                 0 if expired else 1, True)

STYLE = """
*{box-sizing:border-box}
body{margin:0;background:#f5f3ed;color:#1a3230;font:16px/1.6 "Microsoft YaHei",sans-serif}
main{max-width:1100px;margin:auto;padding:28px}
header{border-top:5px solid #226452;padding-top:16px}
h1,h2,h3,p{margin:0}h1{font-size:32px;margin:8px 0}h2{font-size:21px;margin-top:28px}
.tag{background:#ffe4b6;color:#64310d;padding:6px 10px;display:inline-block;font-weight:bold;border-radius:6px}
small,footer{color:#455d58;font-size:14px}
.stats,article{display:grid;gap:16px}
.stats{grid-template-columns:repeat(4,1fr);margin:18px 0}
.stats p,section,aside{border:1px solid #d5dcd4;background:#fffefa;border-radius:12px}
.stats p,aside{padding:14px 18px}.stats b{display:block;font-size:25px}
aside{color:#164b43;background:#e2efe8}aside p+p{margin-top:5px}
section{margin-top:10px}
article{grid-template-columns:23% 36% 1fr;padding:17px 18px;break-inside:avoid}
article+article{border-top:1px solid #d5dcd4}
h3{font-size:17px}[data-priority="0"] h3{color:#973c1d}
code{font:14px/1.7 Consolas,monospace;overflow-wrap:anywhere}
article p:last-child{color:#19584a}
footer{margin-top:20px}
@media(max-width:760px){main{padding:16px}.stats{grid-template-columns:1fr 1fr;gap:8px}
.stats p{padding:10px}article{grid-template-columns:1fr;gap:6px}h1{font-size:27px}}
@media print{body{background:white;font-size:11pt}main{padding:0}h2{break-after:avoid}
.tag{border:1px solid}footer{color:black}}
"""


def render(result, now, *, demo=False):
    mode, complete, entries = result
    label = {"prod": "正式标记 · 来源待独立确认", "test": "测试环境 · 不计销售",
             "unknown": "环境未知 · 不计销售"}[mode]
    if demo:
        label = "全合成演练 · 不代表真实订单或收入"
    eligible = not demo and mode == "prod" and complete
    counts = Counter(e.priority for e in entries)
    candidates = str(sum(e.matched for e in entries)) if eligible else "不统计"
    cards = [("现在复核", counts[0]), ("留意取件期限", counts[1]),
             ("正式完成候选", candidates), ("实际净到账", "无法验证")]
    stats = "".join(f'<p>{name}<b>{value}</b></p>' for name, value in cards)
    warning = "" if complete else "<p>历史副本缺少核验表，状态可能不完整。请查原凭据。</p>"
    groups = []
    for priority, heading in enumerate(("现在复核", "留意取件期限", "记录备查")):
        parts = []
        for e in entries:
            if e.priority != priority:
                continue
            badge = "演练" if demo else "正式候选" if eligible and e.matched else "不计销售"
            parts.append(f'<article data-status="{e.key}" data-priority="{priority}">'
                         f'<div><h3>{e.title}</h3><code>{escape(e.code)}</code><br><small>{badge}</small></div>'
                         f'<p>{e.evidence}</p><p><b>下一步</b>　{e.action}</p></article>')
        if parts:
            groups.append(f'<h2>{heading} · {len(parts)} 项</h2><section>{"".join(parts)}</section>')
    if not entries:
        groups.append('<h2>这份副本没有收据或待核记录，不能推断没有交易。</h2>')
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{label}｜收据核对单</title><style>{STYLE}</style></head>
<body data-mode="{'demo' if demo else mode}"><main><header><span class="tag">{label}</span>
<h1>收据与取件核对单</h1>
<small>本机只读 · 生成于 {stamp(now)}（北京时间） · 副本时点须另核，页面不会自动更新</small>
</header><div class="stats">{stats}</div>
<aside><p><b>先查异常，再看取件。</b> 202 表示待核已接收，请主动复核。若买家说已付款，先查原单，勿要求重付。</p>
<p>本页只核对副本。无法验证实时授权、浏览器凭据、文件或按钮是否有效。旧收据没有版本映射时须另核。</p>
<p>短码仅供定位，不能取件或证明付款。文件响应不证明买家已保存或打开。无记录也不能断定未取得。</p>
{warning}</aside>
{''.join(groups)}
<h2>首单复核顺序</h2><section><aside>
<p>1. 确认副本的来源、环境、截止时间和商品。演练、测试、免费、来源不明均不算销售。</p>
<p>2. 在有权限的原系统核对同一订单的结账、付款、商品、币种、税额、实扣与退款状态。截图和回跳不能代替验单。</p>
<p>3. 查原收据及取件记录。授权窗口最多 24 小时，按钮约 10 分钟有效。过期或换设备请走原售后核验流程。</p>
<p>4. 取得更新的独立副本后重新生成。确认原待核项已解决或继续跟进，勿把两张核对单相加。</p>
</aside></section>
<footer>{label}。分组按核对项展示，候选与取件状态可能重叠。正式候选只表示账本条件齐备，仍须独立核准。
实际净到账须另核结算、手续费、退款、拒付及入账凭证。请勿转发本页。</footer>
</main></body></html>"""


def generate(path):
    """Write only a fresh HTML file beside the selected standalone copy."""
    path = Path(path)
    if (path.anchor.startswith("\\\\") or path.suffix.lower() not in (".db", ".sqlite3", ".sqlite")
            or any((p / ".git").exists() for p in path.resolve().parents)):
        raise ValueError("Use a private local folder outside the checkout")
    now = int(time.time())
    page = render(inspect_copy(path, now), now)
    target = path.parent / ("收据核对单-" + datetime.fromtimestamp(now, ZONE).strftime("%Y%m%d-%H%M%S") + ".html")
    with open(target, "x", encoding="utf-8", opener=private_open) as stream:
        stream.write(page)
    return target.name


def private_open(name, flags):
    return os.open(name, flags, 0o600)


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox
    root = tk.Tk()
    root.withdraw()
    title = "本机只读核对"
    if not messagebox.askokcancel(title, "请只选已获授权的独立 SQLite 副本。文件夹须仅本人可见，"
                                  "不要使用运行中的账本、共享盘、同步目录或项目目录。核对单将另存在副本旁。"):
        return
    path = filedialog.askopenfilename(title="选择独立副本", filetypes=[("SQLite", "*.sqlite3 *.sqlite *.db")])
    if not path:
        return
    try:
        name = generate(path)
    except (OSError, sqlite3.Error, TypeError, ValueError):
        messagebox.showerror(title, "无法安全生成。请核对副本完整性、环境与目录权限，勿删除数据库附属文件。")
        return
    messagebox.showinfo(title, "已在副本旁生成只读核对单，请双击打开。\n" + name)


if __name__ == "__main__":
    main()
