"""TLS configuration for direct and Foundry egress-proxied requests."""

import os
import ssl


def tls_verify() -> bool | ssl.SSLContext:
    bundle = os.getenv("SSL_CERT_FILE") or os.getenv("REQUESTS_CA_BUNDLE")
    return ssl.create_default_context(cafile=bundle) if bundle else True
