// Offline only. The release builder excludes all fixtures and test code.
import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { join } from "node:path"
import { pathToFileURL } from "node:url"
import { DatabaseSync } from "node:sqlite"

const folder = process.argv[2]
const moduleURL = pathToFileURL(join(folder, "index.mjs"))
let worker = (await import(moduleURL)).default
const cases = JSON.parse(readFileSync(new URL("../payment_cases.json", import.meta.url)))
let db = new DatabaseSync(join(folder, "offline.db"))
db.exec(readFileSync(join(folder, "schema.sql"), "utf8"))
const statements = {
  prepare(sql) {
    const stmt = db.prepare(sql)
    return { bind: (...values) => ({
      first: async () => stmt.get(...values) || null,
      run: async () => stmt.run(...values),
      all: async () => ({ results: stmt.all(...values) })
    }) }
  }
}
const origin = "https://shop.example"
const input = new TextEncoder()
const type = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256", modulusLength: 2048,
  publicExponent: new Uint8Array([1, 0, 1]) }
const makeKeys = () => crypto.subtle.generateKey(type, true, ["sign", "verify"])
const merchant = await makeKeys()
const signer = await makeKeys()
const b64 = b => Buffer.from(b).toString("base64")
const files = new Map()
for (let n = 1; n <= 9; n++) {
  const pdf = input.encode("%PDF-sample-0" + n)
  const hash = await crypto.subtle.digest("SHA-256", pdf)
  files.set(Buffer.from(hash).toString("hex") + ".pdf",
    { size: pdf.length, checksums: { sha256: hash }, body: pdf })
}
const env = {
  DB: statements, BUCKET: { head: k => files.get(k), get: k => files.get(k) },
  DELIVERY_ORIGIN: origin, SHOP_ORIGIN: origin, WAFFO_STORE_ID: "STO_sample", WAFFO_MERCHANT_ID: "MER_sample",
  WAFFO_WEBHOOK_KEY: b64(await crypto.subtle.exportKey("spki", signer.publicKey)),
  WAFFO_PRIVATE_KEY: b64(await crypto.subtle.exportKey("pkcs8", merchant.privateKey)),
  TICKET_SECRET: b64(crypto.getRandomValues(new Uint8Array(32)))
}
let phase = "test", attempts = 0, clock = Date.now()
Date.now = () => clock
globalThis.fetch = async (url, params) => {
  assert.equal(url, "https://api.waffo.ai/v1/actions/checkout/create-session")
  assert.equal(params.redirect, "error")
  const { headers, body } = params
  const rawHash = b64(await crypto.subtle.digest("SHA-256", input.encode(body)))
  const text = ["POST", new URL(url).pathname, headers["X-Timestamp"], rawHash].join("\n")
  assert(await crypto.subtle.verify(type, merchant.publicKey, Buffer.from(headers["X-Signature"], "base64"), input.encode(text)))
  const record = JSON.parse(body)
  assert.equal(record.successUrl, origin + "/receipt/" + record.orderMerchantExternalId)
  assert.equal(record.metadata.catalogProduct, record.productId)
  assert.equal(record.currency, "USD")
  assert.equal(record.allowPromotionCodes, false)
  assert.equal(record.expiresInSeconds, 1800)
  const sessionId = "cs_sample" + (++attempts)
  const checkoutUrl = "https://" + (phase === "host" ? "other.example" : "pancake.waffo.ai") + "/store/sample/checkout/" + sessionId
  return Response.json({ data: { sessionId, checkoutUrl } },
    { headers: phase === "missing" ? {} : { "X-Waffo-Environment": phase === "host" ? "test" : phase } })
}
function request(path, cookie = "", body, settings = env) {
  const init = body === undefined ? { headers: { cookie } } : { method: "POST", headers: { cookie, Origin: origin }, body }
  return worker.fetch(new Request(origin + path, init), settings)
}
function buy(sku, cookie = "", body = "", settings) {
  return request("/buy/" + sku, cookie, body, settings)
}
async function start(sku = "05") {
  const res = await buy(sku)
  assert.equal(res.status, 303)
  const cookies = res.headers.get("Set-Cookie")
  assert.match(cookies, /Secure; HttpOnly; SameSite=Lax/)
  const cookie = cookies.split(";")[0]
  const row = db.prepare("SELECT * FROM receipts ORDER BY rowid DESC LIMIT 1").get()
  assert.equal(res.headers.get("Location"), row.resume_url)
  assert.equal(row.sku, sku)
  assert.equal(row.product, "PROD_sample" + sku)
  const orderId = "ORD_sample" + attempts, paymentId = "PAY_sample" + attempts
  const event = { mode: "test", storeId: env.WAFFO_STORE_ID }
  const checkout = { ...event, eventType: "checkout.completed", eventId: row.session,
    data: { orderId, sessionId: row.session, status: "completed" } }
  const paid = { ...event, eventType: "order.completed", eventId: paymentId, data: {
    orderId, paymentId, currency: "USD", paymentStatus: "succeeded", orderStatus: "completed",
    orderMetadata: { catalogProduct: row.product }, orderMerchantExternalId: row.ref,
    productName: row.title, chargedAmount: row.usd, listPrice: { total: row.usd, listTotal: row.usd, discountAmount: "0.00" }
  } }
  const reversal = { ...event, eventType: "refund.succeeded", eventId: "REF_sample" + attempts, data: { orderId } }
  const receipt = (who = cookie) => request("/receipt/" + row.ref, who)
  const file = (ticket, who = cookie, settings) => request("/file/" + row.ref, who, new URLSearchParams({ ticket }), settings)
  return { row, cookie, checkout, paid, reversal, receipt, file }
}
async function send(event, { age = 0, tamper = false, config = env } = {}) {
  const body = typeof event === "string" ? event : JSON.stringify(event)
  const stamp = clock - age * 1000
  const signature = b64(await crypto.subtle.sign(type, signer.privateKey, input.encode(stamp + "." + body)))
  // No browser cookie, Origin or Sites identity on payment provider notifications.
  const req = new Request(origin + "/events", { method: "POST", body: body + (tamper ? " " : ""),
    headers: { "Content-Type": "application/json", "X-Waffo-Signature": "t=" + stamp + ",v1=" + signature } })
  return (await worker.fetch(req, config)).status
}
async function tickets(sale) {
  const res = await sale.receipt()
  assert.equal(res.status, 200)
  assert.match(res.headers.get("Cache-Control"), /no-store/)
  return [...(await res.text()).matchAll(/name="ticket" value="([^"]+)"/g)].map(m => m[1])
}

for (phase of ["prod", "missing", "host"]) assert.equal((await buy("05")).status, 503)
phase = "test"
const before = attempts
assert.equal((await buy("05", "", "", { ...env, BUCKET: { head: () => null } })).status, 503)
assert.equal((await buy("05", "", "", { ...env, DB: null })).status, 503)
assert.equal(attempts, before)

const sale = await start(), other = await start("01")
const { row, cookie, checkout, paid } = sale
const receiptPath = "/receipt/" + row.ref
assert.equal((await request(receiptPath + "?paid=true", cookie)).status, 202)
assert.equal((await sale.file("none")).status, 403)
assert.equal((await sale.receipt(other.cookie)).status, 404)
assert.equal((await sale.receipt("")).status, 404)
assert.match(await (await sale.receipt()).text(), /Reopen the same checkout/)
assert.equal((await buy("05", cookie)).headers.get("Location"), receiptPath)
assert((await (await request("/purchases", cookie)).text()).includes(row.ref))
assert(!(await (await request("/purchases", other.cookie)).text()).includes(row.ref))
assert.equal(await send({ ...checkout, eventId: "cs_wrong" }), 400)
assert.equal(await send({ ...checkout, data: { ...checkout.data, status: "expired" } }), 400)
assert.equal(await send({ ...checkout, data: { ...checkout.data, orderMerchantExternalId: other.row.ref } }), 400)
assert.equal(await send({ ...checkout, data: { ...checkout.data, productId: other.row.product } }), 400)
assert.equal(await send(checkout), 200)
assert.equal(await send({ ...paid, data: { ...paid.data, sessionId: other.row.session } }), 400)
assert.doesNotMatch(await (await sale.receipt()).text(), /Reopen the same checkout/)
for (const wrong of cases) {
  assert.equal(await send({ ...paid, data: { ...paid.data, ...wrong } }), 400)
  assert.equal((await sale.receipt()).status, 202)
}
assert.equal(await send({ ...paid, mode: "prod" }), 400)
assert.equal(await send({ ...paid, storeId: "STO_other" }), 400)
assert.equal(await send(JSON.stringify(paid).replace("{", '{"mode":"prod",')), 400)
assert.equal(await send(paid, { tamper: true }), 401)
assert.equal(await send(paid, { age: 2800 }), 401)
assert.equal(await send(paid, { age: -120 }), 401)
assert.equal(await send(paid, { config: { ...env, DB: null } }), 503)
assert.equal((await sale.receipt()).status, 202)
assert.equal(await send(paid, { age: 1900 }), 200)
const issued = (await tickets(sale))[0]
assert.equal((await sale.file(issued, cookie, { ...env, DB: null })).status, 503)
assert.equal((await sale.file(issued, cookie, { ...env, TICKET_SECRET: "" })).status, 503)
assert.equal((await sale.file(issued, other.cookie)).status, 404)
assert.equal((await sale.file(issued, cookie, { ...env, BUCKET: { get: () => null } })).status, 503)
assert.equal((await sale.file(issued, cookie, { ...env, BUCKET: { get: () => files.values().next().value } })).status, 503)
assert.equal(await (await sale.file(issued)).text(), "%PDF-sample-05")
const grant = () => db.prepare("SELECT granted FROM receipts WHERE ref=?").get(row.ref).granted
const firstGrant = grant()
clock += 601000
db.close()
db = new DatabaseSync(join(folder, "offline.db"))
worker = (await import(moduleURL.href + "?reload")).default
assert.equal(await send(paid), 200)
assert.equal(await send(checkout), 200)
assert.equal(grant(), firstGrant)
assert.equal((await sale.file(issued)).status, 410)
const renewed = (await tickets(sale))[0]
assert.equal((await sale.file(renewed)).status, 200)
assert.equal((await sale.file(renewed.replace(/^05/, "01"))).status, 403)
assert.equal(await send(sale.reversal), 200)
assert.equal(await send(sale.reversal), 200)
assert.equal(await send(paid), 200)
assert.equal((await sale.file(renewed)).status, 404)
assert.equal((await sale.receipt()).status, 404)

assert.equal(await send({ ...other.reversal, eventType: "chargeback.filed" }), 200)
assert.equal(await send(other.paid), 200)
assert.equal(await send(other.checkout), 200)
assert.equal((await other.receipt()).status, 404)
const delayed = await start("02")
assert.equal(await send(delayed.paid), 200)
assert.equal((await delayed.receipt()).status, 202)
const stale = await start("03")
clock += 1801000
assert.doesNotMatch(await (await delayed.receipt()).text(), /Start a new checkout/)
assert.match(await (await stale.receipt()).text(), /Start a new checkout/)
assert.equal((await buy("03", stale.cookie)).headers.get("Location"), "/receipt/" + stale.row.ref)
assert.equal((await buy("03", stale.cookie, "restart=" + stale.row.ref)).status, 303)
assert.equal(await send(delayed.checkout), 200)
assert.equal((await delayed.receipt()).status, 200)
const bundle = await start("bundle")
const events = await Promise.all([bundle.checkout, bundle.paid, bundle.checkout, bundle.paid].map(e => send(e)))
assert.deepEqual(events, [200, 200, 200, 200])
const items = await tickets(bundle)
assert.equal(items.length, 9)
for (const ticket of items) {
  assert.equal(await (await bundle.file(ticket)).text(), "%PDF-sample-" + ticket.slice(0, 2))
}
assert.equal((await buy("05", bundle.cookie)).headers.get("Location"), "/receipt/" + bundle.row.ref)
assert.equal((await bundle.file((await tickets(delayed))[0])).status, 403)
clock += 86401000
assert.equal((await bundle.receipt()).status, 404)
assert.equal((await bundle.file(items[0])).status, 404)
db.close()
console.log("Worker checks passed")
