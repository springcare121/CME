"""Unit tests: ID generation and validation (spec 8.1)."""

import pytest

from cme.core.exceptions import InvalidIDError
from cme.core.models.ids import (
    IDPrefix,
    generate_ulid,
    is_valid_id,
    new_id,
    validate_id,
)


def test_ulid_format_is_crockford_base32():
    ulid = generate_ulid()
    assert len(ulid) == 26
    allowed = set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")
    assert set(ulid) <= allowed


def test_ulid_monotonic_lexicographic():
    # ULIDs sort chronologically as plain strings; CME relies on this.
    assert generate_ulid() < generate_ulid()


def test_new_id_uses_declared_prefix():
    checks = {
        IDPrefix.EVENT: "evt_",
        IDPrefix.ANCHOR: "anc_",
        IDPrefix.PATH_NODE: "nd_",
        IDPrefix.PATH: "pth_",
        IDPrefix.PATH_VERSION: "pv_",
        IDPrefix.PATH_EDGE: "pe_",
        IDPrefix.EVENT_RELATION: "rel_",
    }
    for prefix, text in checks.items():
        assert new_id(prefix).startswith(text)


def test_is_valid_id_accepts_and_rejects():
    assert is_valid_id("evt_smoke-test-1", IDPrefix.EVENT)
    assert not is_valid_id("anc_123", IDPrefix.EVENT)  # wrong prefix
    assert not is_valid_id("evt_", IDPrefix.EVENT)  # empty body
    assert not is_valid_id("evt_bad char", IDPrefix.EVENT)  # illegal chars
    assert not is_valid_id(None, IDPrefix.EVENT)  # non-string


def test_validate_id_raises_on_mismatch():
    with pytest.raises(InvalidIDError):
        validate_id("anc_1", IDPrefix.EVENT, "CognitiveEvent")
    assert validate_id("evt_1", IDPrefix.EVENT, "CognitiveEvent") == "evt_1"
