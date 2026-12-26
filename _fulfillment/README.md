# Printable checkout service

This is an optional Python 3.11+ WSGI service for a single store. Building or running tests does not activate it. Install dependencies in an isolated environment and run from the repository root.

```sh
python -m pip install -r _fulfillment/requirements.txt
python -m unittest -v _fulfillment.test_service
```

Tests use generated RSA key pairs, an in-process mock for the provider, and synthetic files. They make no merchant requests.

## Configuration

Use different installations, keys, storage and HTTPS hostnames for test and production. Supply configuration at runtime. Keep all private files outside the application and web roots.

| Variable | Value |
| --- | --- |
| WAFFO_MODE | `test` or `prod` |
| WAFFO_MERCHANT_ID, WAFFO_STORE_ID | Merchant and store for the catalog |
| WAFFO_PRIVATE_KEY_FILE | Absolute path to the matching merchant API signing key in PEM format |
| WAFFO_WEBHOOK_KEY_FILE | Absolute path to the registered endpoint's environment-specific Waffo verification key in PEM format |
| WAFFO_TEST_PRODUCTS | Test only. Absolute path to a JSON object mapping each two-digit SKU and `bundle` to its distinct test product ID |
| SHOP_ORIGIN | Exact HTTPS origin of the storefront without path or trailing slash |
| DELIVERY_ORIGIN | Exact HTTPS origin of the service without path or trailing slash |
| DELIVERY_SECRET_FILE | Absolute path to a stable private file of at least 32 random bytes for receipt tickets |
| DELIVERY_FILES | Absolute path to a read-only, non-public volume. Place one file per SKU under the selected mode, named `pack-<SKU>.pdf`. Use synthetic files in test |
| DELIVERY_STATE | Absolute path to a durable private directory writable by one service instance for SQLite |

Production uses the storefront catalog. Test products must have the same display names and USD prices as the catalog. Configure fixed USD pricing without discounts or automatic currency conversion. Treat the catalog USD amount as the price before sales tax. Missing settlement evidence and currency mismatches require review. Check the merchant configuration before accepting purchases.

## Test and cutover

1. Use an HTTPS reverse proxy in front of the application. Rate-limit checkout creation, preserve request bodies and Origin, disable caching, redact receipt identifiers, and exclude cookies, headers, webhook bodies and form data from logs. Use encrypted backups and restrict access to the state volume.
2. Start the server on a private interface.

   ```sh
   waitress-serve --listen=127.0.0.1:8080 --call _fulfillment.app:create_app
   ```

3. Register the HTTPS endpoint at `/events` for `checkout.completed`, `order.completed`, `refund.succeeded` and `chargeback.filed`. Select the correct environment and verification key. Monitor non-2xx responses and reconcile pending receipts with merchant records. [Waffo webhook reference](https://docs.waffo.ai/api-reference/webhooks)
4. Generate a fresh storefront outside the source tree. Replace the example origin and directory. The default is a single HTTPS origin. For a separate storefront on the same site, add `--shop https://shop.example` and point `--service` to its sibling service origin. Use only the generated static output as the web root.

   ```sh
   python -m _fulfillment.build_static /srv/staging/shop --service https://shop.example
   ```

5. Verify in Test that checkout opens, a paid purchase returns through **Done**, both signed events arrive, the correct documents open, and a refund suspends further downloads. Verify failure and retry handling before enabling production. [Checkout sessions](https://docs.waffo.ai/api-reference/endpoints/orders/create-checkout-session) and [API signing](https://docs.waffo.ai/api-reference/authentication)
6. Preserve access for previous buyers. Keep a verified support process for existing orders, interrupted sessions and expired receipts. To roll back, restore the previous storefront artifact and keep the service available for outstanding purchases.

A grant requires the same order ID on two signed events, the original session and reference, the selected product name and metadata, and a successful USD payment reconciled against the recorded pre-tax price. The receipt is bound to the initiating browser for up to 24 hours. Download buttons expire after ten minutes and can be renewed from an active receipt. Repeated notifications do not extend access. Keep the ledger for the reconciliation and refund period required by the business, then purge it according to the retention policy.

## Verify a one-time payment

Use the [Waffo notification contract](https://docs.waffo.ai/api-reference/webhooks). Match the signed checkout event to the server-created session. Match the signed order event to the saved merchant reference, the catalog identifier carried in our checkout metadata and the saved product name. Both must identify the same order in the configured store and environment. A standalone product ID is optional. Product metadata cannot replace the order metadata. The checkout event needs no price or product fields.

The fixed USD policy uses the following checks.

- Compare the saved net price to `listPrice.subtotal`. Require the net plus `listPrice.taxAmount` to equal `listPrice.total` and the independently reported `chargedAmount`. Ignore deprecated amount aliases. Never substitute an expected price for a missing channel charge.
- Require a numeric percentage for nonzero tax. Check supplied rates with up to six fractional digits against the signed tax, rounding half up to a cent. This is a conservative check on one item. A different rounding policy needs reconciliation. USD display strings may have trailing zeroes, but no sub-cent value.
- When present, require both `listTotal` and `discountAmount`, an unchanged gross price and zero discount. Older notifications can omit both if all other amounts match. Hold credits, discounts, conversions and ambiguous totals for review.
- A signed refund success or filed chargeback takes precedence, including a partial reversal. These events carry different amount fields. They do not grant access or extend a receipt. A failed refund does not block access.

### Installation and reconciliation

Back up the ledger first. Python adds the tables in `reviews.sql` on initialization. Include that file alongside the Python module. New Worker builds include them in their generated schema. For an existing Worker, apply only `reviews.sql` to the matching D1 database before updating the module. Keep the existing receipts, stored documents, origin and ticket configuration.

For a local, read-only checklist, see [首单与售后核对](receipt_check.md). Keep the checker, snapshots and reports outside every web root. The optional service observation records the first prepared file response per receipt and pack. Missing observations do not establish that a download failed. Include these rows in the ledger retention policy.

An HTTP 202 on a verified but inconsistent notification acknowledges durable review storage. Monitor these records as well as HTTP errors. The review includes the first-seen time, a reason and identifiers needed for reconciliation. It contains no webhook body or contact information. Match the displayed reference prefix to the receipt in the protected ledger. An event missing its external reference can be correlated by order for review only. Reconcile against the provider before asking for a fresh signed delivery. Do not grant from a screenshot, a browser return or the reference prefix. Keep signed settlement evidence separate from unmatched notifications. A receipt shows the verified gross charge and tax when that evidence is available.

An already granted receipt retains its original expiration. A pre-upgrade payment waiting for the other event has no independently verified breakdown. It remains on hold until a complete signed payment is matched again. Keep historical review entries for the reconciliation period. Treat a later valid grant or reversal separately when triaging them. Use the existing support process for unmatched orders or expired sessions.

## Recover a checkout

My downloads lists recent receipts associated with HttpOnly cookies in the current browser. A second visit to the same offer returns to its existing receipt. A verified collection covers its individual packs. If no confirmation has arrived, a customer can reopen the original Waffo link during its lifetime. The cashier may reject a consumed session. After the checkout window, starting another session requires a separate confirmation and neither payment event may be present. A customer who submitted payment should contact support if confirmation stalls.

Recovery is browser-specific. Clearing cookies, switching devices, or using private browsing can prevent recovery. Verify the original order through merchant support in that case. This does not guarantee deduplication of independent devices or simultaneous submissions before a cookie exists.

## One-host installation

Use a commercial Linux host with a persistent volume and a domain under your control. For example, on an [Amazon Lightsail Linux instance](https://docs.aws.amazon.com/lightsail/latest/userguide/lightsail-how-to-connect-to-your-instance-virtual-private-server.html), use a static IP and point the shop hostname to it. Allow public HTTP and HTTPS, keep the WSGI port on loopback and restrict SSH to administrators. Run Waitress as an unprivileged supervised service. Use separate paths for the generated static site, read-only printable files, secrets and the writable ledger. Back up SQLite using its backup API.

The following [Caddy](https://caddyserver.com/docs/caddyfile/patterns) example assumes the shop and service share the same HTTPS origin. Change the hostname and static root. Use a separate test hostname with isolated storage and synthetic files first.

```
shop.example {
    @service path /buy/* /receipt/* /file/* /events /purchases
    handle @service {
        reverse_proxy 127.0.0.1:8080
    }
    handle {
        root * /srv/staging/shop
        file_server
    }
}
```

Before switching traffic, check the shop origin, canonical URLs, payment provider domain approval, support address, independent backups and rollback process. Keep old receipts and support available through the transition. Reconcile earlier orders against merchant records before issuing replacement access. Never infer a right to download from a return URL or a screenshot.

## Cloudflare Worker option

This stateless HTTP service uses a private R2 bucket and a dedicated D1 database. Run it on the service paths in the Caddy example above, with the separately built storefront served at the same origin or a same-site sibling. Expose purchase controls only for the offers selected for release. Use HTTPS and keep caching disabled on service paths.

### Offline verification

Install the Python dependencies described above and use Node 24 or newer with Web Crypto and SQLite. The checks use temporary databases, throwaway signing keys, an in-process HTTP substitute and synthetic bytes. Both implementations consume the shared payment and settlement cases in `payment_cases.json` and `settlement_cases.json`.

```sh
python -m unittest -v _fulfillment.test_service _fulfillment.test_worker
```

### Build one environment

Prepare a private UTF-8 JSON object mapping each approved two-digit pack number to the lowercase SHA-256 of its final PDF. Confirm authorship, distribution rights, title, currency and pre-tax price before including a pack. Use separate synthetic PDFs and a second JSON object mapping the same offer keys to confirmed Test product IDs for sandbox verification. A complete collection also requires `--bundle`, all nine approved packs, and a `bundle` product mapping in Test.

```sh
python -m _fulfillment.build_worker /srv/build/sandbox --approved /srv/releases/sample.json --sandbox-products /srv/releases/test-products.json
```

The builder creates a new directory outside the checkout with only `index.mjs` and `schema.sql`. Production builds use the reviewed catalog and omit `--sandbox-products`. The mode is compiled into the module. An ID can occur in both catalogs. A [Waffo API key](https://docs.waffo.ai/api-reference/authentication) selects the actual environment. Keep accounts, secrets, databases and object storage isolated per installation.

1. Bind `DB` to a new [D1 database](https://developers.cloudflare.com/d1/worker-api/prepared-statements/). Apply the supplied schema once before traffic. Bind `BUCKET` to a private [R2 bucket](https://developers.cloudflare.com/r2/api/workers/workers-api-reference/) with no public domain. Use immutable objects named by each digest plus `.pdf`. Supply SHA-256 when putting each object. A missing checksum or mismatch blocks checkout and delivery. Retain prior objects for active receipts.
2. Configure exact HTTPS origins without trailing slashes in `SHOP_ORIGIN` and `DELIVERY_ORIGIN`. Set `WAFFO_STORE_ID` and `WAFFO_MERCHANT_ID` for that installation. Use protected runtime bindings for `WAFFO_PRIVATE_KEY` (merchant PKCS#8 RSA PEM), `WAFFO_WEBHOOK_KEY` (the matching registered HTTP endpoint SPKI RSA public PEM) and `TICKET_SECRET` (at least 32 random bytes in standard Base64). Keep all values outside source and command arguments.
3. Deploy the generated module as the Worker entry point. Register the four [notification types](https://docs.waffo.ai/api-reference/webhooks) listed above with the matching environment. The provider must be able to POST to `/events` without interactive login or browser cookies. The Worker authenticates the exact request bytes using the provider signature. An owner-only preview cannot establish external callback reachability.
4. Verify the API gateway returns the expected `X-Waffo-Environment` value for the session response, and confirm the signed payloads carry the expected order metadata, order reference and complete USD settlement breakdown. Any missing environment proof closes checkout. Test completion, interrupted checkout, delayed and repeated events, refunds, revoked access and a second browser before any production traffic. Keep the previous service available for earlier receipts. Keep existing ledgers on their original service and migrate each one in place only after testing.
5. Disable request-body and private URL logging. Monitor failed notifications by aggregate status, reconcile pending payments before retrying, and maintain backups and a retention policy. Each receipt pins its own document digests. Grant time is immutable, payment and session IDs are unique, and reversal records take precedence on each file request.

The handler has no administrative grant or simulation route. Offline checks exercise the browser and notification protocols with local substitutes. They cannot establish that a live payment was made.
