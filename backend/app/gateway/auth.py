"""Bridge API keys.

Keys are 256-bit random tokens, so a fast unsalted SHA-256 is sufficient (no
dictionary attack is possible); comparison is constant-time.
"""

import hashlib
import hmac
import ipaddress
import secrets

_PREFIX = "sha256$"


def generate_api_key() -> str:
    return "kt5b_" + secrets.token_urlsafe(32)


def hash_api_key(key: str) -> str:
    return _PREFIX + hashlib.sha256(key.encode()).hexdigest()


def verify_api_key(key: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(key), stored_hash)


def ip_allowed(peer_ip: str | None, allowed_cidr: str | None) -> bool:
    if allowed_cidr is None:
        return True
    if peer_ip is None:
        return False
    try:
        return ipaddress.ip_address(peer_ip) in ipaddress.ip_network(str(allowed_cidr), strict=False)
    except ValueError:
        return False
