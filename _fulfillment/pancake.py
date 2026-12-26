"""Waffo Pancake API-key checkout and registered HTTP notifications."""
import base64
import hashlib
import json
import re
import time
from urllib.parse import urlsplit

import requests
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

SESSION_PATH = "/v1/actions/checkout/create-session"
SESSION_LIFETIME = 1800


class ProviderError(Exception):
    """No safe checkout URL is available."""


def unique_fields(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("Duplicate field")
    return result


class Pancake:
    def __init__(self, merchant, private_pem, webhook_pem):
        self.merchant = merchant
        self.key = serialization.load_pem_private_key(private_pem, password=None)
        self.verifier = serialization.load_pem_public_key(webhook_pem)
        if not (isinstance(self.key, rsa.RSAPrivateKey)
                and isinstance(self.verifier, rsa.RSAPublicKey)
                and self.key.key_size >= 2048 and self.verifier.key_size >= 2048):
            raise ValueError("Expected RSA keys")

    def start(self, product, reference, success_url, *, revision=None):
        payload = {
            "productId": product, "currency": "USD", "allowPromotionCodes": False,
            "orderMerchantExternalId": reference, "metadata": {"catalogProduct": product},
            "successUrl": success_url, "expiresInSeconds": SESSION_LIFETIME,
        }
        if revision is not None:
            payload["metadata"]["archiveRevision"] = revision
        raw = json.dumps(payload, separators=(",", ":")).encode()
        stamp = str(int(time.time()))
        digest = base64.b64encode(hashlib.sha256(raw).digest()).decode()
        message = f"POST\n{SESSION_PATH}\n{stamp}\n{digest}".encode()
        signed = self.key.sign(message, padding.PKCS1v15(), hashes.SHA256())
        headers = {
            "Content-Type": "application/json", "X-Merchant-Id": self.merchant,
            "X-Timestamp": stamp, "X-Signature": base64.b64encode(signed).decode(),
        }
        try:
            response = requests.post("https://api.waffo.ai" + SESSION_PATH, data=raw,
                                     headers=headers, timeout=(4, 12), allow_redirects=False)
            if response.status_code != 200:
                raise ProviderError
            data = response.json()["data"]
            session, url = data["sessionId"], data["checkoutUrl"]
            target = urlsplit(url)
            if not (re.fullmatch(r"cs_[A-Za-z0-9_-]{1,128}", session)
                    and target.scheme == "https"
                    and target.netloc in {"pancake.waffo.ai", "checkout.waffo.ai"}
                    and target.path.endswith("/checkout/" + session)):
                raise ProviderError
            return session, url
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
            raise ProviderError from None

    def verify(self, raw, signature, now):
        # Waffo retries reuse the original signed timestamp for over 31 minutes.
        match = re.fullmatch(r"t=(\d{13}),\s*v1=([A-Za-z0-9+/=]{1,1024})", signature)
        if not match or not -60_000 <= now * 1000 - int(match[1]) <= 2_700_000:
            raise ValueError("Invalid signature header")
        try:
            self.verifier.verify(base64.b64decode(match[2], validate=True),
                                 match[1].encode() + b"." + raw,
                                 padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature:
            raise ValueError("Invalid signature") from None
        return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
