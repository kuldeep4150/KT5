"""Checks for wallet addresses and transaction IDs, so a typing slip can't send money astray.

TRON addresses carry a checksum in base58. BNB Smart Chain addresses carry one in the mix of
upper and lower case (EIP-55), which needs Keccak-256: not the same as the SHA-3 in hashlib.
"""

from __future__ import annotations

import hashlib
import re

from app.models.enums import CryptoNetwork

_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_MASK = (1 << 64) - 1
_ROUNDS = (
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000, 0x000000000000808B,
    0x0000000080000001, 0x8000000080008081, 0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
    0x0000000080008009, 0x000000008000000A, 0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
    0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
)
_SHIFTS = ((0, 36, 3, 41, 18), (1, 44, 10, 45, 2), (62, 6, 43, 15, 61), (28, 55, 25, 21, 56), (27, 20, 39, 8, 14))


def _rotate(v: int, n: int) -> int:
    return ((v << n) | (v >> (64 - n))) & _MASK


def keccak256(data: bytes) -> bytes:
    rate = 136
    pad = bytearray(data) + b"\x01"
    pad += b"\x00" * (-len(pad) % rate)
    pad[-1] |= 0x80
    a = [[0] * 5 for _ in range(5)]
    for start in range(0, len(pad), rate):
        for i in range(rate // 8):
            a[i % 5][i // 5] ^= int.from_bytes(pad[start + 8 * i : start + 8 * i + 8], "little")
        for rc in _ROUNDS:
            c = [a[x][0] ^ a[x][1] ^ a[x][2] ^ a[x][3] ^ a[x][4] for x in range(5)]
            d = [c[(x - 1) % 5] ^ _rotate(c[(x + 1) % 5], 1) for x in range(5)]
            a = [[a[x][y] ^ d[x] for y in range(5)] for x in range(5)]
            b = [[0] * 5 for _ in range(5)]
            for x in range(5):
                for y in range(5):
                    b[y][(2 * x + 3 * y) % 5] = _rotate(a[x][y], _SHIFTS[x][y])
            a = [[b[x][y] ^ (~b[(x + 1) % 5][y] & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
            a[0][0] ^= rc
    return b"".join(a[i % 5][i // 5].to_bytes(8, "little") for i in range(4))


def _tron_ok(address: str) -> bool:
    if len(address) != 34 or any(ch not in _BASE58 for ch in address):
        return False
    n = 0
    for ch in address:
        n = n * 58 + _BASE58.index(ch)
    if n >= 1 << 200:
        return False
    raw = n.to_bytes(25, "big")
    return raw[0] == 0x41 and hashlib.sha256(hashlib.sha256(raw[:21]).digest()).digest()[:4] == raw[21:]


def _evm_ok(address: str) -> bool:
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", address) or int(address, 16) == 0:
        return False
    body = address[2:]
    if body in (body.lower(), body.upper()):
        return True  # written without a checksum
    digest = keccak256(body.lower().encode()).hex()
    return all(not ch.isalpha() or ch.isupper() == (int(h, 16) >= 8) for ch, h in zip(body, digest, strict=False))


def valid_address(network: CryptoNetwork, address: str) -> bool:
    return _tron_ok(address) if network == CryptoNetwork.TRC20 else _evm_ok(address)


def normal_tx(network: CryptoNetwork, tx: str) -> str | None:
    """The transaction ID in one standard form (so it can't be entered twice), or None."""
    t = tx.strip().lower()
    body = t.removeprefix("0x")
    if not re.fullmatch(r"[0-9a-f]{64}", body):
        return None
    if network == CryptoNetwork.TRC20:
        return None if t.startswith("0x") else body
    return "0x" + body
