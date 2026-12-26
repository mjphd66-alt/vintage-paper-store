// MODE and OFFERS are immutable build inputs. No public route changes either.
const enc = new TextEncoder()
const sessionPath = "/v1/actions/checkout/create-session"
const ttl = 1800, access = 86400, ticketLife = 600
const algorithm = { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }
const base64 = data => btoa(String.fromCharCode(...new Uint8Array(data)))
const bytes = str => Uint8Array.from(atob(str), c => c.charCodeAt(0))
const hex = data => Array.from(new Uint8Array(data), b => b.toString(16).padStart(2, "0")).join("")
const random = () => base64(crypto.getRandomValues(new Uint8Array(24))).replaceAll("/", "_").replaceAll("+", "-")
const digest = data => crypto.subtle.digest("SHA-256", enc.encode(data))
const now = () => Math.floor(Date.now() / 1000)
const escape = str => String(str).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;")
const own = (obj, key) => Object.hasOwn(obj, key)
const headers = {
  "Cache-Control": "private, no-store",
  "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'; form-action 'self' https://pancake.waffo.ai https://checkout.waffo.ai",
  "Referrer-Policy": "strict-origin",
  "X-Content-Type-Options": "nosniff"
}
function reply(status, body = null, meta = {}) {
  return new Response(body, { status, headers: { ...headers, ...meta } })
}
function requireThat(condition, code = 400) {
  if (!condition) throw reply(code)
}
function origin(value) {
  const url = new URL(value)
  requireThat(url.protocol === "https:" && url.origin === value, 503)
  return value
}
function optionalId(value) {
  return typeof value === "string" && /^[A-Za-z0-9_-]{1,160}$/.test(value) ? value : ""
}
async function rsa(pem, signing) {
  const type = signing ? "PRIVATE" : "PUBLIC"
  const der = bytes(pem.replace(`-----BEGIN ${type} KEY-----`, "").replace(`-----END ${type} KEY-----`, "").replace(/\s/g, ""))
  const key = await crypto.subtle.importKey(signing ? "pkcs8" : "spki", der, algorithm, false, [signing ? "sign" : "verify"])
  requireThat(key.algorithm.modulusLength >= 2048, 503)
  return key
}
async function limited(request, maximum) {
  requireThat(Number(request.headers.get("Content-Length")) <= maximum, 413)
  const reader = request.body?.getReader()
  const data = new Uint8Array(maximum)
  let length = 0
  while (reader) {
    const { done, value } = await reader.read()
    if (done) break
    if (length + value.length > maximum) {
      await reader.cancel()
      throw reply(413)
    }
    data.set(value, length)
    length += value.length
  }
  return data.subarray(0, length)
}
async function signedEvent(request, env) {
  requireThat(/^application\/json(?:;|$)/i.test(request.headers.get("Content-Type") || ""), 415)
  const match = /^t=(\d{13}),\s*v1=([A-Za-z0-9+/]{1,1024}={0,2})$/.exec(request.headers.get("X-Waffo-Signature"))
  const age = match && Date.now() - Number(match[1])
  requireThat(match && age >= -60000 && age <= 2700000, 401)
  const raw = await limited(request, 131072)
  const prefix = enc.encode(match[1] + ".")
  const message = new Uint8Array(prefix.length + raw.length)
  message.set(prefix)
  message.set(raw, prefix.length)
  const key = await rsa(env.WAFFO_WEBHOOK_KEY, false)
  let signature
  try { signature = bytes(match[2]) } catch { throw reply(401) }
  requireThat(await crypto.subtle.verify(algorithm, key, signature, message), 401)
  try {
    const text = new TextDecoder("utf-8", { fatal: true }).decode(raw)
    const event = JSON.parse(text)
    // Reject duplicate object keys, including differently escaped copies of a key.
    const stack = []
    for (const [token] of text.matchAll(/"(?:\\.|[^"\\])*"\s*:?|[{}]/g)) {
      if (token === "{") stack.push(new Set())
      else if (token === "}") stack.pop()
      else if (token.endsWith(":")) {
        const name = JSON.parse(token.slice(0, -1))
        const fields = stack.at(-1)
        requireThat(!fields.has(name))
        fields.add(name)
      }
    }
    requireThat(event?.storeId === env.WAFFO_STORE_ID && event.mode === MODE)
    return event
  } catch { throw reply(400) }
}
function cents(value) {
  if (typeof value !== "string" || !/^[0-9]{1,10}(?:\.[0-9]{1,2}0{0,6})?$/.test(value)) throw new TypeError()
  const [whole, part = ""] = value.split(".")
  return Number(whole) * 100 + Number(part.slice(0, 2).padEnd(2, "0"))
}
function pricingIssue(row, data) {
  if (data.currency !== "USD") return "currency"
  const p = data.listPrice
  if (!p || typeof p !== "object" || Array.isArray(p)) return "price_fields"
  try {
    const net = cents(p.subtotal), tax = cents(p.taxAmount)
    const total = cents(p.total), charged = cents(data.chargedAmount)
    if (net <= 0 || net !== cents(row.usd)) return "catalog_price"
    if (own(p, "listTotal") || own(p, "discountAmount")) {
      if (cents(p.discountAmount) !== 0 || cents(p.listTotal) !== total) return "discount"
    }
    if (net + tax !== total) return "tax_total"
    if (charged !== total) return "charge"
    if (own(p, "taxRate") || tax) {
      const rate = p.taxRate
      if (typeof rate !== "number" || rate < 0 || rate > 100 ||
          !/^\d{1,3}(?:\.\d{1,6})?$/.test(String(rate))) return "tax_rate"
      // Calculate in cents with a fixed-scale percentage. Round half up once.
      const [whole, fraction = ""] = String(rate).split(".")
      const units = BigInt(whole + fraction.padEnd(6, "0"))
      if (BigInt(tax) !== (BigInt(net) * units + 50000000n) / 100000000n) return "tax_rate"
    }
  } catch { return "amount_format" }
  return null
}
function issueFor(row, data, event, order, checkout) {
  if (!order || !event) return "identifier"
  if (row.order_id && row.order_id !== order) return "order_match"
  for (const [field, column] of [["orderMerchantExternalId", "ref"], ["sessionId", "session"],
    ["productId", "product"], ["productName", "title"]]) {
    if (own(data, field) && data[field] !== row[column]) return "product_or_session"
  }
  if (checkout) {
    if (data.status !== "completed" || data.sessionId !== event) return "checkout"
    if (!own(data, "orderMetadata")) return null
  }
  if (data.orderMetadata?.catalogProduct !== row.product) return "catalog_binding"
  if (checkout) return null
  if (data.productName !== row.title) return "product_name"
  if (data.orderStatus !== "completed" || data.paymentStatus !== "succeeded") return "payment_status"
  if ((row.payment && row.payment !== event) || data.paymentId !== event) return "payment_match"
  return pricingIssue(row, data)
}
async function receive(request, env) {
  const envelope = await signedEvent(request, env)
  const { eventType: kind, data } = envelope
  if (!["checkout.expired", "checkout.completed", "order.completed", "refund.succeeded", "chargeback.filed"].includes(kind)) return reply(200)
  requireThat(data && typeof data === "object" && !Array.isArray(data))
  const store = env.WAFFO_STORE_ID
  const order = optionalId(data.orderId), event = optionalId(envelope.eventId)
  if (kind === "refund.succeeded" || kind === "chargeback.filed") {
    requireThat(order && event)
    await env.DB.prepare("INSERT OR IGNORE INTO reversals(store,mode,order_id) VALUES(?,?,?)")
      .bind(store, MODE, order).run()
    return reply(200)
  }
  const checkout = kind === "checkout.completed"
  const expiry = kind === "checkout.expired"
  if (expiry && (!event || envelope.id !== event || data.sessionId !== event)) {
    // Quarantine conflicting repeats without linking different orders.
    await env.DB.prepare(`INSERT OR IGNORE INTO payment_reviews
      (store,mode,ref,order_id,kind,event,reason,first_seen)
      SELECT store,mode,ref,'',?,session,'expiry_conflict',? FROM receipts
      WHERE store=? AND mode=? AND session IN (?,?,?) AND granted IS NULL`)
      .bind(kind, now(), store, MODE, optionalId(envelope.id), event, optionalId(data.sessionId)).run()
    return reply(202)
  }
  const selector = checkout || expiry ? "session" : "ref"
  const value = checkout || expiry ? optionalId(data.sessionId) || event : optionalId(data.orderMerchantExternalId)
  const row = await env.DB.prepare("SELECT * FROM receipts WHERE store=? AND mode=? AND " + selector + "=?")
    .bind(store, MODE, value).first()
  async function review(reason, linkedOrder = order) {
    requireThat(row || order)
    await env.DB.prepare("INSERT OR IGNORE INTO payment_reviews " +
      "(store,mode,ref,order_id,kind,event,reason,first_seen) VALUES(?,?,?,?,?,?,?,?)")
      .bind(store, MODE, row?.ref || "", linkedOrder, kind, event, reason, now()).run()
    return reply(202)
  }
  if (expiry) {
    requireThat(row)
    if (row.granted != null) return reply(200)
    if (data.status !== "expired"
        || !own(data, "orderId") || Object.keys(data).length !== 3) return review("expiry_conflict", "")
    if (data.orderId !== null) return review(order ? "expiry_order" : "expiry_conflict")
    await env.DB.prepare("INSERT OR IGNORE INTO checkout_expiries(ref,first_seen) VALUES(?,?)")
      .bind(row.ref, now()).run()
    return reply(200)
  }
  if (!row) return review("unmatched_reference")
  if (row.granted && row.order_id === order && !checkout && row.payment === event) return reply(200)
  const issue = issueFor(row, data, event, order, checkout)
  if (issue) return review(issue)
  if (isArchive(row.sku) && (!checkout || own(data, "orderMetadata"))) {
    const pin = await env.DB.prepare("SELECT revision FROM archive_pins WHERE ref=?").bind(row.ref).first()
    if (!pin || data.orderMetadata.archiveRevision !== pin.revision) return review("catalog_binding")
  }
  // Persist the verified amounts before the grant. If the second write
  // fails, evidence alone gives no access and a retry can finish the update.
  if (!checkout) {
    await env.DB.prepare("INSERT OR IGNORE INTO settlement_evidence VALUES(?,?,?,?,?)")
      .bind(row.ref, order, event, cents(data.listPrice.taxAmount), cents(data.chargedAmount)).run()
  }
  // Both arrivals converge on a single row. The write rechecks order and payment
  // atomically. Replays cannot move the first grant time or clear a reversal.
  const updated = await env.DB.prepare(`UPDATE receipts SET
      order_id=?, resume_url=NULL, checked=max(checked,?), payment=coalesce(payment,?),
      granted=CASE WHEN granted IS NULL AND (checked=1 OR ?=1) AND (payment IS NOT NULL OR ? IS NOT NULL)
        AND EXISTS(SELECT 1 FROM settlement_evidence e WHERE e.ref=receipts.ref
          AND e.order_id=? AND e.payment=coalesce(receipts.payment,?))
        AND NOT EXISTS(SELECT 1 FROM reversals WHERE store=? AND mode=? AND order_id=?)
        THEN ? ELSE granted END
      WHERE ref=? AND (order_id IS NULL OR order_id=?) AND (? IS NULL OR payment IS NULL OR payment=?)
      AND NOT EXISTS (SELECT 1 FROM receipts other WHERE other.ref<>? AND
        (other.order_id=? OR other.payment=?))
      RETURNING ref`)
    .bind(order, Number(checkout), checkout ? null : event, Number(checkout), checkout ? null : event,
      order, checkout ? null : event, store, MODE, order, now(), row.ref, order, checkout ? null : event, event,
      row.ref, order, checkout ? null : event).first()
  if (!updated) return review("order_match")
  return reply(200)
}

async function createSession(env, offer, ref) {
  const body = JSON.stringify({
    productId: offer.product, currency: "USD", allowPromotionCodes: false,
    orderMerchantExternalId: ref, metadata: { catalogProduct: offer.product, archiveRevision: offer.revision },
    expiresInSeconds: ttl, successUrl: `${env.DELIVERY_ORIGIN}/receipt/${ref}`
  })
  const stamp = String(now())
  const message = `POST\n${sessionPath}\n${stamp}\n${base64(await digest(body))}`
  const key = await rsa(env.WAFFO_PRIVATE_KEY, true)
  const signature = await crypto.subtle.sign(algorithm, key, enc.encode(message))
  const response = await fetch("https://api.waffo.ai" + sessionPath, {
    method: "POST", redirect: "error", signal: AbortSignal.timeout(12000), body,
    headers: { "Content-Type": "application/json", "X-Merchant-Id": env.WAFFO_MERCHANT_ID,
      "X-Timestamp": stamp, "X-Signature": base64(signature) }
  })
  requireThat(response.status === 200 && response.headers.get("X-Waffo-Environment") === MODE, 503)
  const { sessionId, checkoutUrl } = (await response.json()).data
  const target = new URL(checkoutUrl)
  requireThat(typeof sessionId === "string" && /^cs_[A-Za-z0-9_-]{1,128}$/.test(sessionId) &&
    ["https://pancake.waffo.ai", "https://checkout.waffo.ai"].includes(target.origin) &&
    !target.username && !target.password && !target.hash &&
    target.pathname.endsWith("/checkout/" + sessionId), 503)
  return [sessionId, target.href]
}
async function document(env, fingerprint, stream) {
  requireThat(/^[a-f0-9]{64}$/.test(fingerprint), 503)
  const name = fingerprint + ".pdf"
  const item = stream ? await env.BUCKET.get(name) : await env.BUCKET.head(name)
  requireThat(item?.size > 0 && item.checksums?.sha256 && hex(item.checksums.sha256) === fingerprint, 503)
  return item
}
const isArchive = sku => /^arc-[a-z][a-z0-9-]{0,39}$/.test(sku)

async function archiveFor(env, row) {
  const release = await env.DB.prepare(`SELECT a.* FROM archive_releases a JOIN archive_pins p
    USING(revision,sha256,byte_count,filename)
    WHERE p.ref=? AND a.store=? AND a.mode=? AND a.sku=? AND a.product=?
      AND a.title=? AND a.usd=? AND a.state IN ('listed','retained')
      AND NOT EXISTS (SELECT 1 FROM reversals WHERE store=a.store AND mode=a.mode AND order_id=?)`)
    .bind(row.ref, row.store, row.mode, row.sku, row.product, row.title, row.usd, row.order_id).first()
  requireThat(release, 410)
  return release
}

async function archiveBytes(env, release) {
  const { sha256, byte_count: size } = release
  requireThat(/^[a-f0-9]{64}$/.test(sha256) && Number.isInteger(size) && size >= 22 && size <= 8388608, 503)
  const item = await env.BUCKET.get(sha256 + ".zip")
  requireThat(item?.size === size && item.body, 503)
  // Verify the very bytes returned, even when the object metadata looks correct.
  const data = new Uint8Array(await new Response(item.body).arrayBuffer())
  requireThat(data.length === size && hex(await crypto.subtle.digest("SHA-256", data)) === sha256, 503)
  const view = new DataView(data.buffer)
  requireThat(view.getUint32(0) === 0x504b0304, 503)
  for (let i = size - 22; i >= Math.max(0, size - 65557); --i) {
    if (view.getUint32(i) === 0x504b0506 && i + 22 + view.getUint16(i + 20, true) === size) return data
  }
  throw reply(503)
}

function archiveClaim(release) {
  return [release.sku, release.revision, release.sha256, release.byte_count, release.filename]
}

function archivePaid(row) {
  return row?.granted && row.checked && row.payment && row.order_id
    && Number.isSafeInteger(row.tax_cents) && row.tax_cents >= 0
    && row.charged_cents === cents(row.usd) + row.tax_cents
}

async function archiveTicket(env, row, release) {
  requireThat(archivePaid(row), 410)
  await archiveBytes(env, release)
  await archiveFor(env, row)
  const deadline = Math.min(now() + ticketLife, row.granted + access)
  requireThat(deadline > now(), 410)
  const data = ticketBody(row, archiveClaim(release), deadline)
  const mac = base64(await crypto.subtle.sign("HMAC", await ticketKey(env), data))
  return `<form method="post" action="/file/${row.ref}">
    <input type="hidden" name="ticket" value="zip.${deadline}.${mac}">
    <button>Download ${escape(release.filename)} · ZIP</button></form>`
}

async function archiveDownload(env, row, token) {
  const [, , deadline, mac] = token
  requireThat(archivePaid(row), 410)
  const release = await archiveFor(env, row)
  const data = ticketBody(row, archiveClaim(release), Number(deadline))
  requireThat(await crypto.subtle.verify("HMAC", await ticketKey(env), bytes(mac), data), 403)
  const content = await archiveBytes(env, release)
  const fresh = await browserQuery(env, row.owner, " AND r.ref=?", row.ref).first()
  requireThat(archivePaid(fresh) && fresh.payment === row.payment, 410)
  const current = await archiveFor(env, fresh)
  requireThat(JSON.stringify(archiveClaim(current)) === JSON.stringify(archiveClaim(release))
    && Number(deadline) > now(), 410)
  return reply(200, content, {
    "Content-Type": "application/zip",
    "Content-Disposition": `attachment; filename="${release.filename}"`
  })
}

async function ticketKey(env) {
  const raw = bytes(env.TICKET_SECRET)
  requireThat(raw.length >= 32, 503)
  return crypto.subtle.importKey("raw", raw, { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"])
}
function ticketBody(row, sku, deadline) {
  return enc.encode(JSON.stringify([MODE, row.store, row.ref, row.payment, row.owner, sku, deadline]))
}
async function tickets(env, row) {
  const key = await ticketKey(env)
  const deadline = Math.min(now() + ticketLife, row.granted + access)
  const forms = []
  for (const pack of Object.keys(JSON.parse(row.documents))) {
    const data = ticketBody(row, pack, deadline)
    const value = `${pack}.${deadline}.${base64(await crypto.subtle.sign("HMAC", key, data))}`
    forms.push(`<form method="post" action="/file/${row.ref}">
      <input type="hidden" name="ticket" value="${value}">
      <button>Download pack ${escape(pack)} · PDF</button></form>`)
  }
  return forms.join("")
}
const recentQuery = `SELECT r.*, proof.tax_cents, proof.charged_cents, x.first_seen AS expired_at, x.restart_ref,
  EXISTS(SELECT 1 FROM reversals h WHERE h.store=r.store AND h.mode=r.mode AND h.order_id=r.order_id) AS blocked,
  (r.granted IS NULL AND ((r.payment IS NOT NULL AND proof.ref IS NULL)
    OR (r.payment IS NULL AND EXISTS(SELECT 1 FROM settlement_evidence e WHERE e.ref=r.ref))
    OR EXISTS(SELECT 1 FROM checkout_expiries parent JOIN receipts prior ON prior.ref=parent.ref
      WHERE parent.restart_ref=r.ref AND (prior.order_id IS NOT NULL
        OR EXISTS(SELECT 1 FROM settlement_evidence e WHERE e.ref=prior.ref)
        OR EXISTS(SELECT 1 FROM payment_reviews v WHERE v.ref=prior.ref)))
    OR EXISTS(SELECT 1 FROM payment_reviews v WHERE v.store=r.store AND v.mode=r.mode
      AND (v.ref=r.ref OR v.order_id=r.order_id)))) AS review
  FROM receipts r LEFT JOIN checkout_expiries x ON x.ref=r.ref
  LEFT JOIN settlement_evidence proof
    ON proof.ref=r.ref AND proof.payment=r.payment AND proof.order_id=r.order_id
  WHERE store=? AND mode=? AND owner=?
  AND coalesce(granted, created+${ttl})+${access}>?`
function browserQuery(env, owner, suffix, ...args) {
  return env.DB.prepare(recentQuery + " AND NOT blocked" + suffix).bind(env.WAFFO_STORE_ID, MODE, owner, now(), ...args)
}
async function download(request, env, row, ctx) {
  requireThat(row.granted && row.checked && row.payment, 403)
  const form = new URLSearchParams(new TextDecoder().decode(await limited(request, 1024)))
  const token = /^(zip|\d{2})\.(\d{10})\.([A-Za-z0-9+/]{43}=)$/.exec(form.get("ticket"))
  requireThat(token && Number(token[2]) > now(), 410)
  if (isArchive(row.sku)) {
    requireThat(token[1] === "zip", 403)
    const response = await archiveDownload(env, row, token)
    await observe(env, row, row.sku, ctx)
    return response
  }
  const [, pack, deadline, mac] = token
  const docs = JSON.parse(row.documents)
  const valid = await crypto.subtle.verify("HMAC", await ticketKey(env), bytes(mac),
    ticketBody(row, pack, Number(deadline)))
  requireThat(valid && own(docs, pack), 403)
  const item = await document(env, docs[pack], true)
  // Consult D1 again after storage latency; do not cache a prior entitlement.
  const current = await browserQuery(env, row.owner, " AND r.ref=?", row.ref).first()
  requireThat(current?.payment === row.payment && current.granted && Number(deadline) > now(), 410)
  requireThat(item.body, 503)
  const response = reply(200, item.body, {
    "Content-Type": "application/pdf",
    "Content-Disposition": `attachment; filename="printables-${pack}.pdf"`
  })
  await observe(env, row, pack, ctx)
  return response
}
async function observe(env, row, pack, ctx) {
  // Keep best-effort evidence off the critical path on Workers.
  async function noteResponse() {
    try {
      await env.DB.prepare("INSERT OR IGNORE INTO file_responses VALUES(?,?,?)")
        .bind(row.ref, pack, now()).run()
    } catch { /* A missing observation cannot change access. */ }
  }
  if (ctx?.waitUntil) ctx.waitUntil(noteResponse())
  else await noteResponse()
}
function page(env, status, title, content) {
  return reply(status, `<!doctype html><html lang="en"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta name="robots" content="noindex"><title>${title} · Vintage Paper Co.</title>
    <style>
      body{margin:8vh auto;padding:0 5%;max-width:34rem;background:#faf8f1;color:#233f35;font:1rem/1.55 system-ui}
      h1,strong{font-family:Georgia,serif;line-height:1.2}strong{font-size:1.25rem}
      a{display:inline-block;color:#783c26;padding:.7rem .5rem .7rem 0;min-height:1.5rem}
      button{cursor:pointer;padding:.85rem 1rem;border:0;background:#233f35;color:white;width:100%;
        text-align:left;font:inherit;margin:.4rem 0;border-radius:3px}
      footer,section{border-top:1px solid #c8c4b6;margin-top:1.25rem;padding:.7rem 0}
    </style><strong>Vintage Paper Co.</strong><h1>${title}</h1>${content}
    <footer><a href="/purchases">My downloads</a><a href="${env.SHOP_ORIGIN}/">Shop</a>
    <a href="${env.SHOP_ORIGIN}/terms.html#contact">Contact the shop</a></footer></html>`,
  { "Content-Type": "text/html; charset=utf-8" })
}
const label = row => `<strong>${escape(row.title)}</strong> · $${escape(row.usd)} USD before tax`
async function receipt(env, row) {
  const release = isArchive(row.sku) ? await archiveFor(env, row) : null
  if (row.granted) {
    const amount = row.charged_cents == null ? "" :
      "<p>Paid $" + (row.charged_cents / 100).toFixed(2) + " USD, including $" + (row.tax_cents / 100).toFixed(2) + " tax.</p>"
    return page(env, 200, "Your printables are ready", `${label(row)}${amount}
      <p>Save ${release ? "the ZIP" : "each PDF"} in this browser within 24 hours of confirmation.
      Refresh this receipt to renew the ten-minute download buttons.</p>${release ? await archiveTicket(env, row, release) : await tickets(env, row)}`)
  }
  const reference = "<strong>" + escape(row.ref.slice(0, 12)) + "</strong>"
  if (row.review || (release && release.state !== "listed")) {
    return page(env, 202, "Payment needs review", label(row) +
      "<p>An order may already exist. We could not verify all details. Do not pay again.</p>" +
      "<p>Contact the shop with reference " + reference +
      ". Keep your payment receipt. Never send card details.</p>" +
      '<a href="/receipt/' + row.ref + '">Check again</a>')
  }
  let controls = ""
  if (canRestart(row)) {
    controls = `<p>Waffo reported that this checkout expired without an order. Only start again if you
      did not submit payment and see no pending charge.</p>
      <form method="post" action="/buy/${row.sku}">
      <input type="hidden" name="restart" value="${row.ref}">
      <button>I haven’t paid · Start a new checkout</button></form>`
  } else if (row.restart_ref) {
    controls = "<p>A restart was already requested. Check My downloads for the latest receipt. If missing, contact the shop.</p>"
  } else if (row.created + ttl <= now()) {
    controls = "<p>The local checkout window has ended. Payment status is still unconfirmed. Do not pay again.</p>"
  } else if (!row.order_id && row.expired_at == null && row.resume_url) {
    controls = `<p>Left before submitting payment? Only continue if you see no pending charge. <a href="${escape(row.resume_url)}">Reopen the same checkout</a></p>`
  }
  return page(env, 202, "Checking your payment", `${label(row)}
    <p>If you submitted payment, do not pay again. Return to My downloads in this browser. If still waiting, contact the shop with reference ${reference}.</p>
    <a href="/receipt/${row.ref}">Check again</a>${controls}`)
}

function canRestart(row) {
  return row.expired_at != null && !row.restart_ref && !row.blocked && !row.review
    && !row.order_id && !row.payment && !row.checked && !row.granted
}

async function buy(request, env, sku, token, owner) {
  const form = new URLSearchParams(new TextDecoder().decode(await limited(request, 1024)))
  const restart = form.get("restart")
  requireThat(request.headers.get("Origin") === (restart ? env.DELIVERY_ORIGIN : env.SHOP_ORIGIN), 403)
  const archive = isArchive(sku)
  const offer = archive ? await env.DB.prepare(
    "SELECT * FROM archive_releases WHERE store=? AND mode=? AND sku=? AND state='listed'")
    .bind(env.WAFFO_STORE_ID, MODE, sku).first() : OFFERS[sku]
  requireThat(offer, 404)
  if (archive) requireThat(!Object.values(OFFERS).some(pdf => pdf.product === offer.product), 503)
  const prior = await env.DB.prepare(recentQuery + ` AND (sku=? OR (?=0 AND sku='bundle' AND granted IS NOT NULL AND NOT blocked))
    ORDER BY granted IS NOT NULL DESC, review DESC, r.order_id IS NOT NULL DESC, created DESC, r.rowid DESC LIMIT 1`)
    .bind(env.WAFFO_STORE_ID, MODE, owner, now(), sku, Number(archive)).first()
  requireThat(!prior?.blocked, 409)
  if (prior && (!restart || restart !== prior.ref || !canRestart(prior))) {
    return reply(303, null, { Location: "/receipt/" + prior.ref })
  }
  requireThat(!restart || (prior?.ref === restart && prior.product === offer.product
    && prior.title === offer.title && prior.usd === offer.usd), 409)
  if (restart && archive) requireThat((await archiveFor(env, prior)).revision === offer.revision, 409)
  // No checkout if the release is missing or the service is not provisioned.
  await ticketKey(env)
  await rsa(env.WAFFO_WEBHOOK_KEY, false)
  if (archive) await archiveBytes(env, offer)
  else for (const fingerprint of Object.values(offer.documents)) await document(env, fingerprint, false)
  const ref = random()
  const created = now()
  if (restart) {
    // Atomically consume the signed expiry. Never retry an ambiguous provider call.
    const claim = await env.DB.prepare(`UPDATE checkout_expiries SET restart_ref=? WHERE ref=? AND restart_ref IS NULL
      AND EXISTS(SELECT 1 FROM (${recentQuery} AND r.ref=?)
        WHERE NOT blocked AND NOT review AND order_id IS NULL AND payment IS NULL AND granted IS NULL AND checked=0)
      RETURNING ref`).bind(ref, restart, env.WAFFO_STORE_ID, MODE, owner, created, restart).first()
    requireThat(claim, 409)
  }
  const [session, url] = await createSession(env, offer, ref)
  if (restart) {
    const latest = await browserQuery(env, owner, " AND r.ref=?", restart).first()
    requireThat(latest?.restart_ref === ref && !latest.review && !latest.order_id, 409)
  }
  const insert = env.DB.prepare(`INSERT INTO receipts
    (ref,store,mode,owner,sku,product,title,usd,documents,created,session,resume_url)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)`)
    .bind(ref, env.WAFFO_STORE_ID, MODE, owner, sku, offer.product, offer.title, offer.usd,
      JSON.stringify(offer.documents || {}), created, session, url)
  if (archive) {
    // A stale release makes the scalar subquery NULL. The NOT NULL constraint
    // then rolls back the entire D1 batch before we redirect to the provider.
    const pin = env.DB.prepare(`INSERT INTO archive_pins(ref,revision,sha256,byte_count,filename)
      VALUES(?, (SELECT revision FROM archive_releases WHERE store=? AND mode=? AND sku=? AND revision=?
        AND product=? AND title=? AND usd=? AND sha256=? AND byte_count=? AND filename=? AND state='listed'),
        ?,?,?)`)
      .bind(ref, env.WAFFO_STORE_ID, MODE, sku, offer.revision, offer.product, offer.title, offer.usd,
        offer.sha256, offer.byte_count, offer.filename, offer.sha256, offer.byte_count, offer.filename)
    await env.DB.batch([insert, pin])
  } else await insert.run()
  return reply(303, null, { Location: url,
    "Set-Cookie": `__Host-paper=${token}; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=${access + ttl}` })
}
async function handle(request, env, ctx) {
  const url = new URL(request.url)
  requireThat(url.origin === origin(env.DELIVERY_ORIGIN), 404)
  requireThat(/^STO_[A-Za-z0-9]+$/.test(env.WAFFO_STORE_ID), 503)
  const path = url.pathname
  const post = request.method === "POST"
  // The provider has no browser cookie or owner sign-in. Verify its raw body first.
  if (post && path === "/events") return receive(request, env)
  origin(env.SHOP_ORIGIN)
  const existing = /(?:^|;\s*)__Host-paper=([A-Za-z0-9_-]{32})(?:;|$)/.exec(request.headers.get("Cookie"))
  const token = existing?.[1] || random()
  const owner = hex(await digest(token))
  const start = /^\/buy\/(\d{2}|bundle|arc-[a-z][a-z0-9-]{0,39})$/.exec(path)
  if (post && start) {
    requireThat(/^MER_[A-Za-z0-9]+$/.test(env.WAFFO_MERCHANT_ID), 503)
    return buy(request, env, start[1], token, owner)
  }
  if (request.method === "GET" && path === "/purchases") {
    const recent = await browserQuery(env, owner, " ORDER BY created DESC LIMIT 50").all()
    const links = recent.results.map(row => `<section>${label(row)}<br>
      <a href="/receipt/${row.ref}">${isArchive(row.sku) ? "Check receipt and availability" : row.granted ? "Open receipt" : row.review ? "Needs review" : "Check status"}</a></section>`)
    return page(env, 200, "My downloads", links.join("") ||
      "No recent checkouts here. Try the same device and browser you used to pay.")
  }
  const match = /^\/(receipt|file)\/([A-Za-z0-9_-]{32})$/.exec(path)
  requireThat(match && request.method === (match[1] === "receipt" ? "GET" : "POST"), 404)
  if (post) requireThat(request.headers.get("Origin") === env.DELIVERY_ORIGIN, 403)
  const row = await browserQuery(env, owner, " AND r.ref=?", match[2]).first()
  requireThat(row, 404)
  return post ? download(request, env, row, ctx) : receipt(env, row)
}
const worker = {
  async fetch(request, env, ctx) {
    try { return await handle(request, env, ctx) }
    catch (error) {
      const status = error instanceof Response ? error.status : 503
      if (new URL(request.url).pathname === "/events") return reply(status)
      return reply(status, "This request is unavailable. If you submitted payment, do not pay again. Check My downloads or contact the shop.",
        { "Content-Type": "text/plain; charset=utf-8" })
    }
  }
}
export default worker
