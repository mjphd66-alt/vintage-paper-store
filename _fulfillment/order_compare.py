"""One offline comparison. No merchant client, credentials, report files or writes."""
from decimal import Decimal, InvalidOperation
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time

if __package__:
    from .receipt_check import cents, collect, open_copy
else:
    from receipt_check import cents, collect, open_copy


NOTICE = "仅供查原单。勿要求重付、重开或凭此发货。实扣、退款进度及净到账须另核。"
INVALID = "待核。请检查目录权限、独立副本、唯一短码和最小响应格式。保留所有数据库伴随文件。"
BAD_INPUT = (OSError, sqlite3.Error, ValueError, TypeError, RecursionError, OverflowError, InvalidOperation)


def owner_only(path):
    if os.name == "posix":
        info = path.stat()
        return info.st_uid == os.getuid() and not info.st_mode & 0o077
    # Inspect only the local owner and DACL. Accept ordinary owner, SYSTEM
    # and built-in administrator grants. Reject unknown ACL forms.
    import ctypes as c
    api = c.windll.advapi32
    security = c.create_string_buffer(65536)
    size = c.c_ulong()
    if not api.GetFileSecurityW(str(path), 5, security, len(security), c.byref(size)):
        return False
    text = c.c_wchar_p()
    if not api.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            security, 1, 5, c.byref(text), None):
        return False
    try:
        owner, _, acl = text.value.partition("D:")
        if not re.fullmatch(r"O:(S-[0-9-]+|BA)", owner):
            return False
        if not re.fullmatch(r"[PAI]*(?:\([AD];[^()]*\))+", acl):
            return False
        for rule in re.findall(r"\(([^()]+)\)", acl):
            kind, _, _, _, _, principal = rule.split(";")
            if kind == "A" and principal not in (owner[2:], "OW", "SY", "BA"):
                return False
        return True
    finally:
        c.windll.kernel32.LocalFree(text)


def local_file(path, extensions):
    path = Path(path)
    if not path.is_absolute() or path.anchor.startswith(("//", "\\\\")) or path.suffix.lower() not in extensions:
        raise ValueError
    if os.name == "nt":
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3 or ":" in str(path)[2:]:
            raise ValueError
    if (path.resolve(strict=True) != path or not path.is_file() or path.stat().st_nlink != 1
            or any((p / ".git").exists() for p in path.parents)):
        raise ValueError
    if not owner_only(path.parent) or not owner_only(path):
        raise ValueError
    return path


def select(db, code):
    if not re.fullmatch("[A-Za-z0-9_-]{12}", code):
        raise ValueError
    mode, complete, entries = collect(db, int(time.time()))
    entry, = (e for e in entries if e.code == code)
    tables = {r["name"] for r in db.execute("PRAGMA main.table_list") if r["type"] == "table"}
    worker = "receipts" in tables
    # A short code selects at most one row. All subsequent joins use full, exact values.
    source = ("store, order_id, checked FROM receipts" if worker else
              "(SELECT store FROM identity) AS store, checkout_order, paid_order FROM sales")
    row, = db.execute("SELECT ref, usd, payment, " + source + " WHERE substr(ref,1,12)=? LIMIT 2", (code,))
    return mode, complete and "checkout_expiries" in tables, entry, worker, row


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def read_response(path):
    with path.open("rb") as stream:
        raw = stream.read(65537)
    if len(raw) > 65536:
        raise ValueError
    body = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique, parse_float=Decimal)
    if not isinstance(body, dict) or body.get("errors", []) != []:
        return None
    fields(body, "data" if "errors" not in body else "data errors")
    data = body["data"]
    fields(data, "store onetimeOrders payments")
    fields(data["store"], "id")
    if not all(isinstance(data[k], list) for k in ("onetimeOrders", "payments")):
        raise ValueError
    return data


def fields(obj, keys):
    if not isinstance(obj, dict) or set(obj) != set(keys.split()):
        raise ValueError


def amounts(order, payment, usd):
    price, expected = order["priceSnapshot"], payment["snapshotAmountDetails"]
    fields(price, "currency subtotal taxAmount total")
    fields(expected, "currency subtotal taxAmount total listTotal discountAmount")
    if any(p["currency"] != "USD" for p in (order, price, expected)):
        return None

    def money(v):
        return cents(str(v)) if type(v) in (str, int, Decimal) else None

    base = cents(usd)
    tax, total = money(price["taxAmount"]), money(price["total"])
    if (not base or tax is None or total != base + tax or money(price["subtotal"]) != base
            or money(expected["subtotal"]) != base or money(expected["taxAmount"]) != tax
            or money(expected["listTotal"]) != total or money(expected["discountAmount"]) != 0
            or money(expected["total"]) != total):
        return None
    return tax, total


def compare(db, selected, data):
    _, complete, entry, worker, row = selected
    if data is None:
        return "接口错误或部分失败。请核对两项完整响应，不能只看成功的一边。"
    if data["store"]["id"] != row["store"]:
        return "店铺不符。请核对原店查询范围。"
    orders, payments = data["onetimeOrders"], data["payments"]
    if len(orders) > 1 or len(payments) > 1:
        return "多单、重复行或多次付款尝试。请逐笔查完整历史、退款和重复扣款。"
    if not orders or not payments:
        missing = "订单及付款" if not orders and not payments else ("付款" if orders else "订单")
        notice = ""
        if payments and isinstance(payments[0], dict) and (
                payments[0].get("refundStatus") != "none" or payments[0].get("refunds") != []):
            notice = "另请核对退款状态。"
        return f"缺{missing}结果。{notice}查无记录不能证明未付款，请核对查询范围和同步时间。"
    order, payment = orders[0], payments[0]
    fields(order, "id orderMerchantExternalId status currency priceSnapshot")
    fields(payment, "id orderId orderMerchantExternalId status refundStatus refunds snapshotAmountDetails")
    ref, oid, pid = row["ref"], order["id"], payment["id"]
    if any(r["orderMerchantExternalId"] != ref for r in (order, payment)):
        return "业务号不符。请使用原收据的完整查询变量。"
    if not all(isinstance(i, str) and re.fullmatch("[a-zA-Z0-9_-]{1,160}", i) for i in (oid, pid)):
        return "缺有效的订单号或付款号。"
    if payment["orderId"] != oid:
        return "付款与订单号不符。请核对同单关联。"
    if payment["refundStatus"] != "none" or payment["refunds"] != [] or entry.key == "hold":
        return "退款或争议状态需复核。请核对退款明细和暂停标记，不能据此确认退款完成。"
    if not complete:
        return "旧副本缺核验表。请核对最新的独立副本。"

    # Even a reversal or review that arrived before the receipt was linked matters.
    holds = "reversals" if worker else "holds"
    if db.execute(f"SELECT 1 FROM {holds} WHERE order_id=?", (oid,)).fetchone():
        return "该订单存在退款或拒付暂停，请查进度。"
    if order["status"] != "completed" or payment["status"] != "succeeded":
        return "订单与付款未同时显示完成和成功。请核对状态变化及冲突。"
    totals = amounts(order, payment, row["usd"])
    if totals is None:
        return "币种、标价、税额、优惠或付款预期金额未核平。请勿换汇或推算实扣。"

    if worker:
        linked = [row["order_id"]]
        checked = row["checked"] == 1
        if row["checked"] not in (0, 1) or (checked and not linked[0]):
            return "本地结账关联不完整。"
        other = "receipts WHERE ref<>? AND (order_id=? OR payment=?)"
        params = (ref, oid, pid)
    else:
        linked = [row["checkout_order"], row["paid_order"]]
        checked = bool(row["checkout_order"])
        other = "sales WHERE ref<>? AND (checkout_order=? OR paid_order=? OR payment=?)"
        params = (ref, oid, oid, pid)
    if any(i not in (None, oid) for i in linked) or row["payment"] not in (None, pid):
        return "本地订单号或付款号冲突，请查原始关联。"
    if db.execute("SELECT 1 FROM " + other, params).fetchone() or db.execute(
            "SELECT 1 FROM settlement_evidence WHERE ref<>? AND (order_id=? OR payment=?)",
            (ref, oid, pid)).fetchone():
        return "订单或付款还关联其他收据。请排除重复与错配。"
    if db.execute("""SELECT 1 FROM payment_reviews WHERE ref=? OR order_id=?
                      OR (kind='order.completed' AND event=?)""", (ref, oid, pid)).fetchone():
        return "存在待核记录或历史冲突。请核对后续同单通知及解决情况。"
    if db.execute("SELECT 1 FROM checkout_expiries WHERE ref=? OR restart_ref=?", (ref, ref)).fetchone():
        return "涉及过期或重开，请分别核对前后收据与付款尝试。"
    proof = db.execute("SELECT order_id,payment,tax_cents,charged_cents FROM settlement_evidence WHERE ref=?",
                       (ref,)).fetchall()
    if proof and (len(proof) != 1 or tuple(proof[0]) != (oid, pid, *totals)):
        return "本地付款证据与查询的关联、税额或预期合计冲突。"
    if proof and (not linked[-1] or not row["payment"]):
        return "付款证据尚未绑定原收据。请核对中断的核验及同单关联。"
    if entry.matched and proof:
        return "两项查询与本地核验记录相符。请按原单检查最新权益及取件状态。"
    if entry.key not in ("window", "partial"):
        return "本地状态仍需复核。请查看原核对单，保留原权益。"
    missing = []
    if not checked:
        missing.append("结账确认")
    if not proof or not row["payment"]:
        missing.append("付款与实扣核验")
    return "两项查询相符，仍需核对" + ("、".join(missing) or "本地核验写入与原授权") + "。"


def check(snapshot, code, response, source_mode):
    try:
        snapshot = local_file(snapshot, {".db", ".sqlite", ".sqlite3"})
        response = local_file(response, {".json"})
        if snapshot.parent != response.parent:
            raise ValueError
        with open_copy(snapshot) as db:
            selected = select(db, code)
            mode, _, entry, _, _ = selected
            if source_mode not in ("test", "prod") or source_mode != mode:
                return "待核。响应来源环境不明或不符。\n" + NOTICE
            label = "测试环境 · 不计销售" if mode == "test" else "正式环境 · 依本人选择，未验来源"
            result = compare(db, selected, read_response(response))
            return f"{label}\n本地记录 · {entry.title}\n人工待核 · {result}\n{NOTICE}"
    except BAD_INPUT:
        return INVALID + "\n" + NOTICE


def main():
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog
    root = tk.Tk()
    root.withdraw()
    title = "单笔核对 · 本机只读"
    if not messagebox.askokcancel(title, "仅选本人受限目录内的可信静止副本和最小响应。\n"
                                  "勿用在线账本、共享或同步目录、网站目录和代码库。"):
        return
    snapshot = filedialog.askopenfilename(title="选择独立副本", filetypes=[("SQLite", "*.db *.sqlite *.sqlite3")])
    if not snapshot:
        return
    code = simpledialog.askstring(title, "输入本地核对单的 12 位短码，区分大小写。")
    if not code:
        return
    if messagebox.askyesno(title, "是否需要在私密屏幕临时查看查询变量？\n已有响应请选择否。禁止转发或截图。",
                           default="no"):
        try:
            with open_copy(local_file(snapshot, {".db", ".sqlite", ".sqlite3"})) as db:
                mode, _, _, _, row = select(db, code)
                if mode not in ("test", "prod"):
                    raise ValueError
                variables = json.dumps({"storeId": row["store"], "ref": row["ref"]})
        except BAD_INPUT:
            messagebox.showerror(title, INVALID)
            return
        dialog = tk.Toplevel(root)
        dialog.title("仅供授权查询 · 关闭后继续")
        tk.Label(dialog, text="请勿写入命令行、日志或报告。此窗口将在 90 秒后关闭。").pack(pady=8)
        value = tk.Entry(dialog, width=86, exportselection=False)
        value.insert(0, variables)
        value.configure(state="readonly")
        value.pack(padx=10)
        tk.Button(dialog, text="关闭", command=dialog.destroy).pack(pady=8)
        dialog.after(90000, dialog.destroy)
        root.wait_window(dialog)
    response = filedialog.askopenfilename(title="选择同目录下的最小查询响应", initialdir=Path(snapshot).parent,
                                          filetypes=[("JSON", "*.json")])
    if not response:
        return
    source = simpledialog.askstring(title, "按查询来源独立确认环境，输入 test 或 prod。不明请留空。")
    messagebox.showinfo(title, check(snapshot, code, response, source))


if __name__ == "__main__" and len(sys.argv) == 1:
    main()
