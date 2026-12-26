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

Production uses the storefront catalog. Test products must have the same display names and USD prices as the catalog. Configure fixed USD pricing without discounts or automatic currency conversion. A different total, missing charged amount or currency mismatch requires review. Check the merchant configuration before accepting purchases.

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

A grant requires the same order ID on two signed events, the original session and reference, the selected product name and metadata, and a successful USD payment at the recorded price. The receipt is bound to the initiating browser for up to 24 hours. Download buttons expire after ten minutes and can be renewed from an active receipt. Repeated notifications do not extend access. Keep the ledger for the reconciliation and refund period required by the business, then purge it according to the retention policy.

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
