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
function id(value) {
  requireThat(typeof value === "string" && /^[A-Za-z0-9_-]{1,160}$/.test(value))
  return value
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
  requireThat(typeof value === "string" && /^\d{1,10}(?:\.\d{1,2})?$/.test(value))
  const [whole, part = ""] = value.split(".")
  return Number(whole) * 100 + Number(part.padEnd(2, "0"))
}
function matchPayment(row, data, payment) {
  const p = data.listPrice
  requireThat(data.paymentId === payment && data.orderStatus === "completed" && data.paymentStatus === "succeeded")
  requireThat(data.currency === "USD" && data.productName === row.title && data.orderMetadata?.catalogProduct === row.product)
  const total = cents(row.usd)
  requireThat(total > 0 && cents(data.chargedAmount) === total && cents(p?.total) === total)
  if (own(p, "discountAmount")) requireThat(cents(p.discountAmount) === 0)
  if (own(p, "listTotal")) requireThat(cents(p.listTotal) === total)
}
async function receive(request, env) {
  const { eventType: kind, eventId: event, data } = await signedEvent(request, env)
  if (!["checkout.completed", "order.completed", "refund.succeeded", "chargeback.filed"].includes(kind)) return reply(200)
  const store = env.WAFFO_STORE_ID
  const order = id(data?.orderId)
  id(event)
  if (kind === "refund.succeeded" || kind === "chargeback.filed") {
    await env.DB.prepare("INSERT OR IGNORE INTO reversals(store,mode,order_id) VALUES(?,?,?)")
      .bind(store, MODE, order).run()
    return reply(200)
  }
  const checkout = kind === "checkout.completed"
  if (checkout) requireThat(data.sessionId === event && data.status === "completed")
  else if (typeof data.orderMerchantExternalId !== "string") return reply(200)
  const selector = checkout ? "session" : "ref"
  const row = await env.DB.prepare(`SELECT * FROM receipts WHERE store=? AND mode=? AND ${selector}=?`)
    .bind(store, MODE, checkout ? event : data.orderMerchantExternalId).first()
  if (!row) return reply(200)
  if (own(data, "orderMerchantExternalId")) requireThat(data.orderMerchantExternalId === row.ref)
  if (own(data, "sessionId")) requireThat(data.sessionId === row.session)
  if (own(data, "productName")) requireThat(data.productName === row.title)
  if (own(data, "productId")) requireThat(data.productId === row.product)
  if (own(data, "orderMetadata")) requireThat(data.orderMetadata?.catalogProduct === row.product)
  if (!checkout) matchPayment(row, data, event)
  // Both arrivals converge on a single row. The write rechecks order and payment
  // atomically. Replays cannot move the first grant time or clear a reversal.
  const updated = await env.DB.prepare(`UPDATE receipts SET
      order_id=?, resume_url=NULL, checked=max(checked,?), payment=coalesce(payment,?),
      granted=CASE WHEN granted IS NULL AND (checked=1 OR ?=1) AND (payment IS NOT NULL OR ? IS NOT NULL)
        AND NOT EXISTS(SELECT 1 FROM reversals WHERE store=? AND mode=? AND order_id=?)
        THEN ? ELSE granted END
      WHERE ref=? AND (order_id IS NULL OR order_id=?) AND (? IS NULL OR payment IS NULL OR payment=?)
      RETURNING ref`)
    .bind(order, Number(checkout), checkout ? null : event, Number(checkout), checkout ? null : event,
      store, MODE, order, now(), row.ref, order, checkout ? null : event, event).first()
  requireThat(updated)
  return reply(200)
}

async function createSession(env, offer, ref) {
  const body = JSON.stringify({
    productId: offer.product, currency: "USD", allowPromotionCodes: false,
    orderMerchantExternalId: ref, metadata: { catalogProduct: offer.product },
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
const recentQuery = `SELECT * FROM receipts r WHERE store=? AND mode=? AND owner=?
  AND NOT EXISTS (SELECT 1 FROM reversals h WHERE h.store=r.store AND h.mode=r.mode AND h.order_id=r.order_id)
  AND coalesce(granted, created+${ttl})+${access}>?`
function browserQuery(env, owner, suffix, ...args) {
  return env.DB.prepare(recentQuery + suffix).bind(env.WAFFO_STORE_ID, MODE, owner, now(), ...args)
}
async function download(request, env, row) {
  requireThat(row.granted && row.checked && row.payment, 403)
  const form = new URLSearchParams(new TextDecoder().decode(await limited(request, 1024)))
  const token = /^(\d{2})\.(\d{10})\.([A-Za-z0-9+/]{43}=)$/.exec(form.get("ticket"))
  requireThat(token && Number(token[2]) > now(), 410)
  const [, pack, deadline, mac] = token
  const docs = JSON.parse(row.documents)
  const valid = await crypto.subtle.verify("HMAC", await ticketKey(env), bytes(mac),
    ticketBody(row, pack, Number(deadline)))
  requireThat(valid && own(docs, pack), 403)
  const item = await document(env, docs[pack], true)
  // Consult D1 again after storage latency; do not cache a prior entitlement.
  const current = await browserQuery(env, row.owner, " AND ref=?", row.ref).first()
  requireThat(current?.payment === row.payment && current.granted && Number(deadline) > now(), 410)
  requireThat(item.body, 503)
  return reply(200, item.body, {
    "Content-Type": "application/pdf",
    "Content-Disposition": `attachment; filename="printables-${pack}.pdf"`
  })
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
const label = row => `<strong>${escape(row.title)}</strong> · $${escape(row.usd)} USD`
async function receipt(env, row) {
  if (row.granted) {
    return page(env, 200, "Your printables are ready", `${label(row)}
      <p>Save each PDF in this browser within 24 hours of confirmation.
      Refresh this receipt to renew the ten-minute download buttons.</p>${await tickets(env, row)}`)
  }
  let controls = ""
  if (!row.order_id && row.created + ttl > now() && row.resume_url) {
    controls = `<p>Left before submitting payment? <a href="${escape(row.resume_url)}">Reopen the same checkout</a></p>`
  } else if (!row.order_id && row.created + ttl <= now()) {
    controls = `<form method="post" action="/buy/${row.sku}">
      <input type="hidden" name="restart" value="${row.ref}">
      <button>I haven’t paid · Start a new checkout</button></form>`
  }
  return page(env, 202, "Checking your payment", `${label(row)}
    <p>If you submitted payment, do not pay again. Check back here in a minute or contact the shop.</p>
    <a href="/receipt/${row.ref}">Check again</a>${controls}`)
}

async function buy(request, env, sku, token, owner) {
  const form = new URLSearchParams(new TextDecoder().decode(await limited(request, 1024)))
  const restart = form.get("restart")
  requireThat(request.headers.get("Origin") === (restart ? env.DELIVERY_ORIGIN : env.SHOP_ORIGIN), 403)
  requireThat(own(OFFERS, sku), 404)
  const prior = await browserQuery(env, owner,
    ` AND (sku=? OR (sku='bundle' AND granted IS NOT NULL))
      ORDER BY granted IS NOT NULL DESC, order_id IS NOT NULL DESC, created DESC, rowid DESC LIMIT 1`, sku).first()
  if (prior && (!restart || restart !== prior.ref || prior.order_id || prior.created + ttl > now())) {
    return reply(303, null, { Location: "/receipt/" + prior.ref })
  }
  requireThat(!restart || prior?.ref === restart, 409)
  const offer = OFFERS[sku]
  // No checkout if the release is missing or the service is not provisioned.
  await ticketKey(env)
  await rsa(env.WAFFO_WEBHOOK_KEY, false)
  for (const fingerprint of Object.values(offer.documents)) await document(env, fingerprint, false)
  const ref = random()
  const created = now()
  const [session, url] = await createSession(env, offer, ref)
  await env.DB.prepare(`INSERT INTO receipts
    (ref,store,mode,owner,sku,product,title,usd,documents,created,session,resume_url)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?)`)
    .bind(ref, env.WAFFO_STORE_ID, MODE, owner, sku, offer.product, offer.title, offer.usd,
      JSON.stringify(offer.documents), created, session, url).run()
  return reply(303, null, { Location: url,
    "Set-Cookie": `__Host-paper=${token}; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=${access + ttl}` })
}
async function handle(request, env) {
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
  const start = /^\/buy\/(\d{2}|bundle)$/.exec(path)
  if (post && start) {
    requireThat(/^MER_[A-Za-z0-9]+$/.test(env.WAFFO_MERCHANT_ID), 503)
    return buy(request, env, start[1], token, owner)
  }
  if (request.method === "GET" && path === "/purchases") {
    const recent = await browserQuery(env, owner, " ORDER BY created DESC LIMIT 50").all()
    const links = recent.results.map(row => `<section>${label(row)}<br>
      <a href="/receipt/${row.ref}">${row.granted ? "Open receipt" : "Check status"}</a></section>`)
    return page(env, 200, "My downloads", links.join("") ||
      "No recent checkouts here. Try the same device and browser you used to pay.")
  }
  const match = /^\/(receipt|file)\/([A-Za-z0-9_-]{32})$/.exec(path)
  requireThat(match && request.method === (match[1] === "receipt" ? "GET" : "POST"), 404)
  if (post) requireThat(request.headers.get("Origin") === env.DELIVERY_ORIGIN, 403)
  const row = await browserQuery(env, owner, " AND ref=?", match[2]).first()
  requireThat(row, 404)
  return post ? download(request, env, row) : receipt(env, row)
}
const worker = {
  async fetch(request, env) {
    try { return await handle(request, env) }
    catch (error) {
      const status = error instanceof Response ? error.status : 503
      if (new URL(request.url).pathname === "/events") return reply(status)
      return reply(status, "This request is unavailable. If you submitted payment, do not pay again. Check My downloads or contact the shop.",
        { "Content-Type": "text/plain; charset=utf-8" })
    }
  }
}
export default worker
