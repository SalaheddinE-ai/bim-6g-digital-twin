"""IFC GlobalId (22 characters, IFC base-64 alphabet) for elements created by M07.

Deterministic: the id is derived from a seed string (parent geometry hash + operation), so
re-applying the same modifications to the same parent reproduces the same ids.
'$' is valid in IFC but avoided here because it is a shell metacharacter (ids are typed on the CLI).
"""

from __future__ import annotations

import hashlib
import re

ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"
_GUID_RE = re.compile(r"^[0-3][0-9A-Za-z_$]{21}$")


def compress(n: int) -> str:
    """128-bit integer -> 22-character IFC GlobalId (first character 0..3)."""
    if not 0 <= n < 1 << 128:
        raise ValueError("GlobalId needs a 128-bit non-negative integer")
    out = []
    for _ in range(22):
        out.append(ALPHABET[n % 64])
        n //= 64
    return "".join(reversed(out))


def expand(gid: str) -> int:
    if not is_valid(gid):
        raise ValueError(f"not an IFC GlobalId: {gid!r}")
    n = 0
    for ch in gid:
        n = n * 64 + ALPHABET.index(ch)
    return n


def is_valid(gid: str) -> bool:
    return isinstance(gid, str) and bool(_GUID_RE.match(gid))


def deterministic_guid(seed: str, taken: set[str] | frozenset[str] = frozenset()) -> str:
    k = 0
    while True:
        h = hashlib.sha256(f"{seed}#{k}".encode()).digest()
        gid = compress(int.from_bytes(h[:16], "big"))
        if "$" not in gid and gid not in taken:
            return gid
        k += 1
