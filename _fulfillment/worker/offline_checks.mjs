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
  async batch(steps) {
    db.exec("BEGIN")
    try {
      const results = []
      for (const step of steps) results.push(await step.run())
      db.exec("COMMIT")
      return results
    } catch (error) {
      db.exec("ROLLBACK")
      throw error
    }
  },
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
let onSession, lastMetadata, phase = "test", attempts = 0, clock = Date.now()
Date.now = () => clock
globalThis.fetch = async (url, params) => {
  assert.equal(url, "https://api.waffo.ai/v1/actions/checkout/create-session")
  assert.equal(params.redirect, "error")
  const { headers, body } = params
  const rawHash = b64(await crypto.subtle.digest("SHA-256", input.encode(body)))
  const text = ["POST", new URL(url).pathname, headers["X-Timestamp"], rawHash].join("\n")
  assert(await crypto.subtle.verify(type, merchant.publicKey, Buffer.from(headers["X-Signature"], "base64"), input.encode(text)))
  const record = JSON.parse(body)
  lastMetadata = record.metadata
  await onSession?.()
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
async function start(sku = "05", expected = "PROD_sample" + sku, buyer = "") {
  const res = await buy(sku, buyer)
  assert.equal(res.status, 303)
  const cookies = res.headers.get("Set-Cookie")
  assert.match(cookies, /Secure; HttpOnly; SameSite=Lax/)
  const cookie = cookies.split(";")[0]
  const row = db.prepare("SELECT * FROM receipts ORDER BY rowid DESC LIMIT 1").get()
  assert.equal(res.headers.get("Location"), row.resume_url)
  assert.equal(row.sku, sku)
  assert.equal(row.product, expected)
  const orderId = "ORD_sample" + attempts, paymentId = "PAY_sample" + attempts
  const event = { mode: "test", storeId: env.WAFFO_STORE_ID, storeName: "Sample", timestamp: "2026-01-01T00:00:00.000Z" }
  const checkout = { ...event, id: row.session, eventType: "checkout.completed", eventId: row.session,
    data: { orderId, sessionId: row.session, status: "completed" } }
  const paid = { ...event, id: paymentId, eventType: "order.completed", eventId: paymentId, data: {
    orderId, paymentId, currency: "USD", paymentStatus: "succeeded", orderStatus: "completed",
    orderMetadata: lastMetadata, orderMerchantExternalId: row.ref,
    productName: row.title, productMetadata: { series: "sample" },
    paymentDate: "2026-01-01", paymentTimestamp: "2026-01-01T00:00:00.000Z",
    chargedAmount: row.usd, listPrice: { subtotal: row.usd, taxAmount: "0", total: row.usd,
      listTotal: row.usd, discountAmount: "0.00" }
  } }
  const reversal = { ...event, eventType: "refund.succeeded", eventId: "REF_sample" + attempts, data: { orderId } }
  const receipt = (who = cookie) => request("/receipt/" + row.ref, who)
  const file = (ticket, who = cookie, settings) => request("/file/" + row.ref, who, new URLSearchParams({ ticket }), settings)
  return { row, cookie, checkout, paid, reversal, receipt, file }
}
function expiry(item, orderId = null) {
  return { ...item.checkout, eventType: "checkout.expired",
    data: { sessionId: item.row.session, status: "expired", orderId } }
}
const restart = item => buy(item.row.sku, item.cookie, "restart=" + item.row.ref)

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
assert.equal(await send({ ...checkout, eventId: "cs_wrong" }), 202)
assert.equal(await send({ ...checkout, data: { ...checkout.data, status: "expired" } }), 202)
assert.equal(await send({ ...checkout, data: { ...checkout.data, orderMerchantExternalId: other.row.ref } }), 202)
assert.equal(await send({ ...checkout, data: { ...checkout.data, productId: other.row.product } }), 202)
assert.equal(await send(checkout), 200)
assert.equal(await send({ ...paid, data: { ...paid.data, sessionId: other.row.session } }), 202)
assert.doesNotMatch(await (await sale.receipt()).text(), /Reopen the same checkout/)
for (const wrong of cases) {
  assert.equal(await send({ ...paid, data: { ...paid.data, ...wrong } }), 202)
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
const observations = () => db.prepare("SELECT count(*) AS n FROM file_responses WHERE ref=?").get(row.ref).n
assert.equal(observations(), 0)
assert.equal(await (await sale.file(issued)).text(), "%PDF-sample-05")
const grant = () => db.prepare("SELECT granted FROM receipts WHERE ref=?").get(row.ref).granted
const firstGrant = grant()
assert.equal(observations(), 1)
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
sale.reversal.data = { ...sale.reversal.data, refundStatus: "succeeded", refundedAmount: "0.50",
  originalPayment: { total: row.usd, taxAmount: "0.00" }, paymentId: paid.eventId }
assert.equal(await send({ ...sale.reversal, eventType: "refund.failed",
  data: { ...sale.reversal.data, refundStatus: "failed" } }), 200)
assert.equal((await sale.file(renewed)).status, 200)
assert.equal(await send(sale.reversal), 200)
assert.equal(await send(sale.reversal), 200)
assert.equal(await send(paid), 200)
assert.equal((await sale.file(renewed)).status, 404)
assert.equal(observations(), 1)
assert.equal((await sale.receipt()).status, 404)

assert.equal(await send({ ...other.reversal, eventType: "chargeback.filed", eventId: "CHB_sample",
  data: { orderId: other.paid.data.orderId, paymentId: other.paid.eventId,
    chargeback: { chargebackId: "CHB_sample", status: "ACTION_REQUIRED", disputedAmount: "0.90", currency: "USD" } }
}), 200)
assert.equal(await send(other.paid), 200)
assert.equal(await send(other.checkout), 200)
assert.equal((await other.receipt()).status, 404)
const delayed = await start("02")
assert.equal(await send(delayed.paid), 200)
assert.equal((await delayed.receipt()).status, 202)
const stale = await start("03")
clock += 1801000
assert.doesNotMatch(await (await delayed.receipt()).text(), /Start a new checkout/)
const initial = attempts
assert.match(await (await stale.receipt()).text(), /still unconfirmed/)
assert.doesNotMatch(await (await stale.receipt()).text(), /Start a new checkout|Reopen the same checkout/)
assert.equal((await buy("03", stale.cookie)).headers.get("Location"), "/receipt/" + stale.row.ref)
assert.equal((await restart(stale)).headers.get("Location"), "/receipt/" + stale.row.ref)
assert.equal(await send(expiry(stale), { tamper: true }), 401)
assert.equal(await send(expiry(stale), { age: 2800 }), 401)
assert.equal(await send({ ...expiry(stale), mode: "prod" }), 400)
assert.equal(await send({ ...expiry(stale), storeId: "STO_elsewhere" }), 400)
assert.doesNotMatch(await (await stale.receipt()).text(), /Start a new checkout/)
await Promise.all([1, 2, 3].map(async () => assert.equal(await send(expiry(stale), { age: 1900 }), 200)))
assert.match(await (await stale.receipt()).text(), /Start a new checkout/)
assert.equal((await stale.file("pending")).status, 403)
assert.equal((await buy("01", stale.cookie, "restart=" + stale.row.ref)).status, 409)
assert.equal((await buy("03", "", "restart=" + stale.row.ref)).status, 409)
assert.equal(attempts, initial)
const concurrent = await Promise.all([1, 2, 3].map(() => restart(stale)))
assert.equal(concurrent.filter(r => r.headers.get("Location")?.startsWith("https:")).length, 1)
assert.equal(await send(expiry(stale)), 200)
assert.doesNotMatch(await (await stale.receipt()).text(), /Start a new checkout/)
await restart(stale)
assert.equal(attempts, initial + 1)
const replacement = db.prepare("SELECT ref FROM receipts ORDER BY rowid DESC LIMIT 1").get()
assert.equal(await send(stale.paid), 200)
assert.match(await (await request("/receipt/" + replacement.ref, stale.cookie)).text(), /Payment needs review/)
assert.equal(await send(expiry(delayed)), 200)
assert.equal(await send(delayed.checkout), 200)
assert.equal((await delayed.receipt()).status, 200)
for (const change of ["order", "empty", "missing", "status", "eventId", "id", "sessionId", "extra"]) {
  const item = await start()
  const event = expiry(item)
  if (change === "order") event.data.orderId = item.paid.data.orderId
  else if (change === "empty") event.data.orderId = ""
  else if (change === "missing") delete event.data.orderId
  else if (change === "status") event.data.status = "completed"
  else if (change === "sessionId") event.data.sessionId = "cs_other"
  else if (change === "extra") event.data.productId = "PROD_other"
  else event[change] = "cs_other"
  const prev = attempts
  assert.equal(await send(expiry(item)), 200)
  assert.equal(await send(event), 202)
  assert.equal(await send(event), 202)
  assert.equal(await send(expiry(item)), 200)
  const body = await (await item.receipt()).text()
  assert.match(body, /Payment needs review/)
  assert.doesNotMatch(body, /Start a new checkout|Reopen the same checkout/)
  await restart(item)
  assert.equal(attempts, prev)
}
const partial = await start()
assert.equal(await send(partial.checkout), 200)
assert.equal(await send(expiry(partial)), 200)
assert.doesNotMatch(await (await partial.receipt()).text(), /Start a new checkout/)
assert.equal(await send(partial.paid), 200)
const [activeButton] = await tickets(partial)
assert.equal(await send(expiry(partial)), 200)
assert.equal((await partial.file(activeButton)).status, 200)
assert.equal(await send(partial.reversal), 200)
assert.equal(await send(expiry(partial)), 200)
assert.equal((await partial.file(activeButton)).status, 404)
assert.equal((await restart(partial)).status, 409)
assert.equal((await buy(partial.row.sku, partial.cookie)).status, 409)

const ambiguous = await start()
assert.equal(await send(expiry(ambiguous)), 200)
phase = "missing"
assert.equal((await restart(ambiguous)).status, 503)
phase = "test"
const afterFailure = attempts
assert.equal(await send(expiry(ambiguous)), 200)
assert.match(await (await ambiguous.receipt()).text(), /already requested/)
await restart(ambiguous)
assert.equal(attempts, afterFailure)

const racing = await start()
assert.equal(await send(expiry(racing)), 200)
assert.match(await (await racing.receipt()).text(), /Start a new checkout/)
onSession = async () => assert.equal(await send(racing.paid), 200)
assert.equal((await restart(racing)).status, 409)
onSession = null
assert.equal(await send(racing.checkout), 200)
assert.equal((await tickets(racing)).length, 1)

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

const settlements = JSON.parse(readFileSync(new URL("../settlement_cases.json", import.meta.url)))
for (const test of settlements) {
  const item = await start()
  assert.deepEqual(Object.keys(item.checkout.data).sort(), ["orderId", "sessionId", "status"])
  assert(!Object.hasOwn(item.paid.data, "productId"))
  delete item.paid.data.chargedAmount
  Object.assign(item.paid.data, test.data)
  assert.equal(await send(item.checkout), 200)
  if (test.expect === "ready") {
    assert.equal(await send(item.paid), 200, test.name)
    assert.equal(await (await item.file((await tickets(item))[0])).text(), "%PDF-sample-05")
  } else {
    assert.equal(await send(item.paid), 202, test.name)
    assert.match(await (await item.receipt()).text(), /Payment needs review/)
    assert.equal((await item.file("pending")).status, 403)
  }
}

for (const fields of [{ orderMerchantExternalId: null }, { orderMetadata: {} }]) {
  const item = await start()
  Object.assign(item.paid.data, fields, { productMetadata: { catalogProduct: item.row.product } })
  assert.equal(await send(item.paid), 202)
  assert.equal(await send(item.checkout), 200)
  assert.match(await (await item.receipt()).text(), /Payment needs review/)
  assert.equal((await item.file("unavailable")).status, 403)
}

// The receipt write can fail after amount verification. Do not restart
// checkout in that window. A signed retry must still be able to complete.
const interrupted = await start()
const failAfterProof = {
  ...env, DB: { prepare(sql) {
    if (sql.startsWith("UPDATE receipts")) throw new Error()
    return statements.prepare(sql)
  } }
}
assert.equal(await send(interrupted.paid, { config: failAfterProof }), 503)
assert.match(await (await interrupted.receipt()).text(), /Payment needs review/)
assert.equal((await interrupted.file("incomplete")).status, 403)
assert.equal(await send(interrupted.checkout), 200)
assert.equal((await interrupted.receipt()).status, 202)
assert.equal(await send(interrupted.paid), 200)
assert.equal((await tickets(interrupted)).length, 1)

const pending = await start()
const bad = { ...pending.paid, data: { ...pending.paid.data, chargedAmount: "0.01" } }
assert.equal(await send(bad), 202)
assert.equal(await send(bad), 202)
clock += 1801000
db.close()
db = new DatabaseSync(join(folder, "offline.db"))
const audit = db.prepare("SELECT reason FROM payment_reviews WHERE ref=?").all(pending.row.ref)
assert.deepEqual(audit.map(v => v.reason), ["charge"])
const review = await (await pending.receipt()).text()
assert.match(review, /Do not pay again/)
assert.doesNotMatch(review, /Start a new checkout|Reopen the same checkout/)
assert(review.includes(pending.row.ref.slice(0, 12)))
assert.match(await (await request("/purchases", pending.cookie)).text(), /Needs review/)
const priorAttempts = attempts
assert.equal((await buy("05", pending.cookie, "restart=" + pending.row.ref)).headers.get("Location"),
  "/receipt/" + pending.row.ref)
assert.equal(attempts, priorAttempts)
assert.equal(await send(pending.checkout), 200)
assert.equal((await pending.receipt()).status, 202)
assert.equal(await send(pending.paid), 200)
assert.equal((await pending.receipt()).status, 200)

for (const paymentFirst of [true, false]) {
  const offline = await start()
  Object.assign(offline.paid.data, settlements[0].data)
  const [first, last] = paymentFirst ? [offline.paid, offline.checkout] : [offline.checkout, offline.paid]
  assert.equal(await send(first, { age: 1900 }), 200)
  assert.equal((await offline.receipt()).status, 202)
  assert.doesNotMatch(await (await offline.receipt()).text(), /Reopen the same checkout/)
  assert.equal((await offline.file("incomplete")).status, 403)
  assert.equal(await send(last, { age: 1900 }), 200)
  assert.equal(await send(first), 200)
  assert.match(await (await request("/purchases", offline.cookie)).text(), /Open receipt/)
  assert((await (await offline.receipt()).text()).includes("Paid $6.16 USD, including $0.56 tax."))
  const previous = attempts
  assert.equal((await buy("05", offline.cookie)).headers.get("Location"), "/receipt/" + offline.row.ref)
  assert.equal(attempts, previous)
  assert.equal(await (await offline.file((await tickets(offline))[0])).text(), "%PDF-sample-05")
}

// A pre-migration grant must retain its original expiry and documents.
const existing = await start()
await send(existing.checkout)
await send(existing.paid)
const active = (await tickets(existing))[0]
const fullSchema = readFileSync(join(folder, "schema.sql"), "utf8").replaceAll("\r\n", "\n")
const migration = readFileSync(new URL("../reviews.sql", import.meta.url), "utf8").replaceAll("\r\n", "\n")
assert(fullSchema.endsWith(migration))
const incomplete = await start()
await send(incomplete.paid)
const legacyWindow = await start("01")
const saved = db
db = new DatabaseSync(":memory:")
const archives = readFileSync(new URL("../archives.sql", import.meta.url), "utf8")
db.exec(readFileSync(new URL("schema.sql", import.meta.url), "utf8"))
const previous = saved.prepare("SELECT * FROM receipts WHERE ref=?").get(existing.row.ref)
const columns = Object.keys(previous)
db.prepare("INSERT INTO receipts VALUES (" + columns.map(() => "?").join(",") + ")").run(...Object.values(previous))
const oldPending = saved.prepare("SELECT * FROM receipts WHERE ref=?").get(incomplete.row.ref)
db.prepare("INSERT INTO receipts VALUES (" + columns.map(() => "?").join(",") + ")").run(...Object.values(oldPending))
const oldWindow = saved.prepare("SELECT * FROM receipts WHERE ref=?").get(legacyWindow.row.ref)
db.prepare("INSERT INTO receipts VALUES (" + columns.map(() => "?").join(",") + ")").run(...Object.values(oldWindow))
db.exec(migration)
db.exec(migration)
db.exec(archives)
db.exec(archives)
const expireMigration = readFileSync(new URL("../expiry.sql", import.meta.url), "utf8")
db.exec(expireMigration)
db.exec(expireMigration)
assert.equal(db.prepare("SELECT count(*) AS n FROM checkout_expiries").get().n, 0)
assert.equal(db.prepare("SELECT count(*) AS n FROM archive_pins").get().n, 0)
clock += 1801000
assert.match(await (await legacyWindow.receipt()).text(), /still unconfirmed/)
assert.doesNotMatch(await (await legacyWindow.receipt()).text(), /Start a new checkout/)
assert.equal(await send(expiry(legacyWindow)), 200)
assert.match(await (await legacyWindow.receipt()).text(), /Start a new checkout/)
clock -= 1801000
assert(!(await (await existing.receipt()).text()).includes("Paid $"))
assert.equal(await send(incomplete.checkout), 200)
assert.match(await (await incomplete.receipt()).text(), /Payment needs review/)
assert.equal((await incomplete.file("pending")).status, 403)
assert.equal(await send(incomplete.paid), 200)
assert.equal((await tickets(incomplete)).length, 1)
assert.equal(await (await existing.file(active)).text(), "%PDF-sample-05")
assert.equal(db.prepare("SELECT granted FROM receipts WHERE ref=?").get(existing.row.ref).granted, previous.granted)
saved.close()
db.close()

// A standalone build uses the same handler without a PDF catalog.
const standalone = join(folder, "..", "standalone")
const archiveURL = pathToFileURL(join(standalone, "index.mjs"))
worker = (await import(archiveURL)).default
const ledger = join(standalone, "ledger.db")
db = new DatabaseSync(ledger)
db.exec(readFileSync(join(standalone, "schema.sql"), "utf8"))
clock = new Date().getTime()
const sku = "arc-orchard", initialAttempts = attempts
assert.equal((await buy(sku)).status, 404)
assert.equal((await buy("bundle")).status, 404)
async function publish(revision, product, offer = sku) {
  const bytes = readFileSync(join(standalone, revision + ".zip"))
  const hash = await crypto.subtle.digest("SHA-256", bytes)
  const digest = Buffer.from(hash).toString("hex")
  db.prepare("INSERT INTO archive_releases(store,mode,sku,revision,product,title,usd,sha256,byte_count,filename) " +
    "VALUES(?,?,?,?,?,?,?,?,?,?)").run(env.WAFFO_STORE_ID, "test", offer, revision, product,
    "Example orchard notes", "4.25", digest, bytes.length, revision + ".zip")
  return { key: digest + ".zip", item: { size: bytes.length, body: bytes, checksums: { sha256: hash } } }
}
function state(revision, value) {
  db.prepare("UPDATE archive_releases SET state=? WHERE revision=?").run(value, revision)
}
async function verifyZip(response, expected, revision) {
  assert.equal(response.status, 200)
  assert.equal(response.headers.get("Content-Type"), "application/zip")
  assert.equal(response.headers.get("Content-Disposition"), 'attachment; filename="' + revision + '.zip"')
  assert.match(response.headers.get("Cache-Control"), /no-store/)
  assert.deepEqual(Buffer.from(await response.arrayBuffer()), expected.item.body)
}
const alpha = await publish("alpha", "PROD_fictionalA")
assert.equal((await buy(sku)).status, 404)
state("alpha", "listed")
assert.equal((await buy(sku)).status, 503)
files.set(alpha.key, alpha.item)
assert.equal(attempts, initialAttempts)
onSession = () => state("alpha", "retained")
const staleOffer = await buy(sku)
assert.equal(staleOffer.status, 503)
assert.equal(staleOffer.headers.get("Location"), null)
assert.equal(db.prepare("SELECT count(*) AS n FROM receipts").get().n, 0)
assert.equal(db.prepare("SELECT count(*) AS n FROM archive_pins").get().n, 0)
onSession = null
state("alpha", "listed")
const original = await start(sku, "PROD_fictionalA")
const data = original.paid.data
assert.equal(data.orderMetadata.archiveRevision, "alpha")
assert.equal(await send(original.checkout), 200)
for (const change of [
  { orderMetadata: { catalogProduct: original.row.product } },
  { orderMetadata: { ...data.orderMetadata, catalogProduct: "PROD_fictionalB" } },
  { orderMetadata: { ...data.orderMetadata, archiveRevision: "beta" } },
  { currency: "EUR" }, { chargedAmount: "0.00" }, { listPrice: { ...data.listPrice, taxRate: 10 } }
]) {
  assert.equal(await send({ ...original.paid, data: { ...data, ...change } }), 202)
  assert.equal((await original.receipt()).status, 202)
  assert.equal((await original.file("pending")).status, 403)
}
Object.assign(data, { chargedAmount: "4.68", listPrice: {
  subtotal: "4.25", taxAmount: "0.43", taxRate: 10, total: "4.68" } })
assert.equal(await send(original.paid), 200)
const [oldButton] = await tickets(original)
db.close()
db = new DatabaseSync(ledger)
worker = (await import(archiveURL.href + "?reloaded")).default
assert.equal(await send(original.paid), 200)
assert.equal(await send(original.checkout), 200)
assert.equal((await buy(sku, original.cookie)).headers.get("Location"), "/receipt/" + original.row.ref)
assert.equal(attempts, initialAttempts + 2)
assert.match(await (await original.receipt()).text(), /Paid \$4.68 USD/)
assert.equal((await original.file(oldButton, "")).status, 404)
const wrong = Buffer.from(alpha.item.body)
wrong[12] ^= 1
files.set(alpha.key, { ...alpha.item, body: wrong })
assert.equal((await original.file(oldButton)).status, 503)
assert.equal((await original.receipt()).status, 503)
files.set(alpha.key, alpha.item)
const beta = await publish("beta", "PROD_fictionalB")
files.set(beta.key, beta.item)
assert.throws(() => state("beta", "listed"))
state("alpha", "retained")
state("beta", "listed")
await verifyZip(await original.file(oldButton), alpha, "alpha")
assert.equal((await buy(sku, original.cookie)).headers.get("Location"), "/receipt/" + original.row.ref)
async function updated() {
  const next = await start(sku, "PROD_fictionalB")
  assert.equal(next.paid.data.orderMetadata.archiveRevision, "beta")
  assert.equal(await send(next.paid), 200)
  assert.equal((await next.receipt()).status, 202)
  assert.equal(await send(next.checkout), 200)
  return next
}
const next = await updated()
assert.equal((await next.file(oldButton)).status, 403)
const [newButton] = await tickets(next)
for (let n = 0; n < 2; ++n) await verifyZip(await next.file(newButton), beta, "beta")
assert.equal(db.prepare("SELECT count(*) AS n FROM file_responses").get().n, 2)
state("alpha", "revoked")
assert.equal(await send(original.paid), 200)
assert.equal((await original.file(oldButton)).status, 410)
assert.equal((await original.receipt()).status, 410)
await verifyZip(await next.file(newButton), beta, "beta")
// Even a matching browser, display name and price cannot swap two products.
const river = await publish("gamma", "PROD_fictionalC", "arc-river")
files.set(river.key, river.item)
state("gamma", "listed")
const separate = await start("arc-river", "PROD_fictionalC", next.cookie)
assert.equal(await send(separate.checkout), 200)
assert.equal(await send(separate.paid), 200)
assert.equal((await separate.file(newButton)).status, 403)
const [separateButton] = await tickets(separate)
await verifyZip(await separate.file(separateButton), river, "gamma")
db.prepare("UPDATE settlement_evidence SET charged_cents=0 WHERE ref=?").run(separate.row.ref)
assert.equal((await separate.receipt()).status, 410)
assert.equal((await separate.file(separateButton)).status, 410)
const refunded = await updated()
const [beforeRefund] = await tickets(refunded)
const duringRead = { ...env, BUCKET: { async get(key) {
  assert.equal(await send(refunded.reversal), 200)
  return files.get(key)
} } }
assert.equal((await refunded.file(beforeRefund, refunded.cookie, duringRead)).status, 410)
assert.equal(await send(refunded.paid), 200)
assert.equal((await refunded.file(beforeRefund)).status, 404)
const detached = await updated()
const [beforeRemoval] = await tickets(detached)
db.prepare("DELETE FROM archive_pins WHERE ref=?").run(detached.row.ref)
assert.equal((await detached.receipt()).status, 410)
assert.equal((await detached.file(beforeRemoval)).status, 410)
clock += 601000
assert.equal((await next.file(newButton)).status, 410)
await verifyZip(await next.file((await tickets(next))[0]), beta, "beta")
db.close()
console.log("Worker checks passed")
