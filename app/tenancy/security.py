"""API key generation and hashing helpers."""

import hashlib
import secrets


API_KEY_PREFIX = "lgw_"


def generate_api_key() -> str:
    """Generate a high-entropy API key; plaintext is only returned once."""
    return f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"


def hash_api_key(api_key: str) -> str:
    """Return a SHA-256 digest suitable for lookup; never store plaintext keys."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


def api_key_display_prefix(api_key: str) -> str:
    """Return a short non-secret prefix useful for identifying a key."""
    return api_key[:12]
