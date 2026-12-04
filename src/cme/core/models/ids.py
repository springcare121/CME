"""Identifier scheme and generation for CME core objects (spec section 8.1).

Every core object uses a globally unique identifier composed of a type
prefix and a unique body. Internally generated bodies are ULIDs
(26 chars, Crockford base32, time-ordered). Explicitly supplied
identifiers are accepted as long as they carry the correct prefix and a
non-empty body, so that external data remains importable.

Database auto-increment ids are never used as cross-system references.
"""

from __future__ import annotations

import os
import re
import threading
import time

from cme.core.exceptions import InvalidIDError

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ULID_LEN = 26
_BODY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")

_lock = threading.Lock()
_last_value = 0


class IDPrefix:
    """Type prefixes for all core object identifiers.

    ``EVENT_RELATION`` is an implementation-level addition: the spec
    requires event relations to be a core, exportable object but does
    not assign them a prefix; ``rel_`` is reserved for them (documented
    in docs/data-model.md).
    """

    EVENT = "evt_"
    ANCHOR = "anc_"
    PATH_NODE = "nd_"
    PATH = "pth_"
    PATH_VERSION = "pv_"
    PATH_EDGE = "pe_"
    CONTEXT = "ctx_"  # reserved for future Context objects
    GAP = "gap_"
    IMPORT_BATCH = "imp_"
    EVENT_RELATION = "rel_"


def _encode(value: int, length: int) -> str:
    chars: list[str] = []
    for _ in range(length):
        value, rem = divmod(value, 32)
        chars.append(_CROCKFORD[rem])
    return "".join(reversed(chars))


def generate_ulid() -> str:
    """Generate a 26-char ULID: 48-bit unix millisecond timestamp + 80 random bits.

    Monotonic within the process: if the generated value would not
    exceed the previous one, it is bumped by 1.
    """
    global _last_value
    with _lock:
        timestamp_ms = int(time.time() * 1000) & ((1 << 48) - 1)
        randomness = int.from_bytes(os.urandom(10), "big")
        value = (timestamp_ms << 80) | randomness
        if value <= _last_value:
            value = _last_value + 1
        _last_value = value
    return _encode(value >> 80, 10) + _encode(value & ((1 << 80) - 1), 16)


def new_id(prefix: str) -> str:
    """Create a new identifier with the given type prefix."""
    return prefix + generate_ulid()


def is_valid_id(value: object, prefix: str) -> bool:
    """Return True if ``value`` is a string with the correct prefix and a non-empty body."""
    if not isinstance(value, str) or not value.startswith(prefix):
        return False
    body = value[len(prefix):]
    return bool(_BODY_RE.match(body))


def validate_id(value: object, prefix: str, entity_type: str) -> str:
    """Validate an identifier against a type prefix; raise InvalidIDError otherwise."""
    if not is_valid_id(value, prefix):
        raise InvalidIDError(
            f"Invalid {entity_type} id: {value!r}. "
            f"Expected a string with prefix '{prefix}' followed by a non-empty body."
        )
    return value  # type: ignore[return-value]
