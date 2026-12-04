"""P5.4 export/import tests: cognitive-history-preserving data management.

Spec 9: export → re-import round-trips keep objects AND their
references intact; PathVersion history is restored, never recomputed;
relation confirmation state and evidence survive; gap rule versions,
processing status and source evidence survive; the SMAS posting list
is never exported (rebuildable projection); ID conflicts are resolved
by skip or new_id_remap with FULL internal reference remapping.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from cme import CognitiveGap, CognitiveMemoryEngine
from cme.core.smas import SmasQuery

NOW = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def rich_engine(tmp_path):
    """A store exercising every exported object type."""
    engine = CognitiveMemoryEngine(str(tmp_path / "rich.db"))

    topic = engine.anchors.create_anchor(
        anchor_type="topic", name="risk-modeling",
        definition="how we model credit risk",
    )
    domain = engine.anchors.create_anchor(
        anchor_type="domain", name="finance",
        parent_anchor_ids=[topic.anchor_id],
    )

    j1 = engine.events.create_event(
        event_type="judgment",
        raw_content="sector caps are the first line of defense",
        anchor_ids=[topic.anchor_id, domain.anchor_id],
        context={"project_id": "p-1"},
        occurred_at=NOW - timedelta(days=90),
    )
    j2 = engine.events.create_event(
        event_type="insight",
        raw_content="the payments incident showed the cap was too tight",
        context={"project_id": "p-1"},
        occurred_at=NOW - timedelta(days=60),
    )
    j3 = engine.events.create_event(
        event_type="decision",
        raw_content="recalibrate sector caps quarterly",
        anchor_ids=[topic.anchor_id],
        occurred_at=NOW - timedelta(days=30),
    )
    question = engine.events.create_event(
        event_type="question", raw_content="who owns the calibration?"
    )

    relation = engine.relations.create_relation(
        relation_type="supports",
        from_event_id=j2.event_id,
        to_event_id=j1.event_id,
        evidence=["smas:shared_dimensions=[anchor:topic, context:project_id]"],
        annotation="candidate from SMAS",
    )
    relation = engine.relations.confirm(
        relation.relation_id,
        confirmed_by="user:kaiven via chat",
        note="confirmed by review",
    )

    path = engine.paths.create_path_from_events(
        name="risk-model evolution",
        event_ids=[j1.event_id, j2.event_id],
        annotations=["initial judgment", "practice-corrected"],
    )
    engine.paths.append_events(
        path.path_id,
        event_ids=[j3.event_id],
        annotations=["settled method"],
    )
    engine.paths.add_supplement_events(
        path.path_id,
        event_ids=[j2.event_id],
        annotations=["the incident record behind the correction"],
    )
    current = engine.paths.get_current_version(path.path_id)
    engine.paths.add_path_edges(
        path.path_id,
        edges=[{
            "from_node_id": current.additional_node_ids[0],
            "to_node_id": current.node_ids[1],
            "relation_type": "logical_support",
            "annotation": "the incident grounds the correction",
        }],
    )

    report = engine.gaps.recheck(assumption_window_days=30, now=NOW)
    assert report.created  # unresolved question gap exists
    engine.gaps.confirm(
        report.created[0].gap_id,
        annotation="waiting for the owner answer",
    )

    yield engine
    engine.close()


def _assert_roundtrip(source: CognitiveMemoryEngine, target: CognitiveMemoryEngine):
    """The two stores must hold identical authoritative content."""
    # compare via export payloads (authoritative snapshot of everything)
    src = source.export()["data"]
    dst = target.export()["data"]
    assert set(src) == set(dst)
    for section in src:
        left = sorted(json.dumps(x, sort_keys=True) for x in src[section])
        right = sorted(json.dumps(x, sort_keys=True) for x in dst[section])
        assert left == right, section


class TestExport:
    def test_payload_shape(self, rich_engine):
        payload = rich_engine.export()
        assert payload["format"] == "cme-json"
        assert payload["format_version"] == "1.0"
        data = payload["data"]
        assert set(data) == {
            "anchors", "events", "relations", "paths",
            "path_nodes", "path_versions", "gaps",
        }
        # SMAS posting list is a runtime projection - never exported
        assert "posting_list" not in json.dumps(payload)

    def test_export_to_file_atomic(self, rich_engine, tmp_path):
        dest = tmp_path / "snapshot.json"
        payload = rich_engine.export_to(dest)
        assert dest.exists()
        loaded = json.loads(dest.read_text(encoding="utf-8"))
        assert loaded == payload

    def test_gap_rule_metadata_survives_export(self, rich_engine):
        gaps = rich_engine.export()["data"]["gaps"]
        assert gaps
        for gap in gaps:
            assert gap["rule_id"] and gap["rule_version"]
            assert gap["rule_id"].startswith("GAP-00")
            assert gap["source_event_ids"]
            assert gap["evidence"]


class TestRoundtrip:
    def test_full_roundtrip_preserves_everything(self, rich_engine, tmp_path):
        payload = rich_engine.export()
        target = CognitiveMemoryEngine(str(tmp_path / "target.db"))
        try:
            report = target.import_from(payload, source="test-roundtrip")
            assert report.error is None
            assert report.skipped == 0 and report.rejected == 0
            _assert_roundtrip(rich_engine, target)
        finally:
            target.close()

    def test_path_version_history_not_recomputed(self, rich_engine, tmp_path):
        """Snapshots restore byte-for-byte - versions are history."""
        payload = rich_engine.export()
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            target.import_from(payload)
            source_path = payload["data"]["paths"][0]
            assert source_path["current_version"] >= 2
            for version in range(1, source_path["current_version"] + 1):
                left = rich_engine.paths.get_version(
                    source_path["path_id"], version
                )
                right = target.paths.get_version(
                    source_path["path_id"], version
                )
                assert left is not None and right is not None
                assert left.model_dump(mode="json") == right.model_dump(mode="json")
        finally:
            target.close()

    def test_relation_confirmation_and_evidence_preserved(self, rich_engine, tmp_path):
        payload = rich_engine.export()["data"]
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            target.import_from({"format": "cme-json", "format_version": "1.0", "data": payload})
            relation = payload["relations"][0]
            restored = target.relations.get_relation(relation["relation_id"])
            assert restored.confirmation_status.value == relation["confirmation_status"]
            assert restored.evidence == relation["evidence"]
            # v1.0 confirmation boundary: WHO confirmed and WHEN survives
            # the migration - provenance is part of the record
            assert restored.confirmed_by == relation["confirmed_by"] == "user:kaiven via chat"
            assert restored.confirmed_at is not None
            assert restored.confirmed_at.isoformat().replace("+00:00", "Z") == relation["confirmed_at"] or str(restored.confirmed_at) == str(relation["confirmed_at"])
        finally:
            target.close()

    def test_gap_lifecycle_and_sources_preserved(self, rich_engine, tmp_path):
        payload = rich_engine.export()["data"]
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            target.import_from({"format": "cme-json", "format_version": "1.0", "data": payload})
            gap = payload["gaps"][0]
            restored = target.gaps.get_gap(gap["gap_id"])
            assert isinstance(restored, CognitiveGap)
            assert restored.status.value == gap["status"]
            assert restored.rule_version == gap["rule_version"]
            assert restored.trigger_signature == gap["trigger_signature"]
            assert list(restored.source_event_ids) == gap["source_event_ids"]
            # restored gaps participate in recheck reconciliation
            report = target.gaps.recheck(assumption_window_days=30, now=NOW)
            keys = {
                (g.rule_id, g.rule_version, g.trigger_signature)
                for g in report.still_present
            }
            assert (restored.rule_id, restored.rule_version, restored.trigger_signature) in keys
        finally:
            target.close()

    def test_smas_rebuilds_from_imported_sqlite(self, rich_engine, tmp_path):
        """The posting list is never exported - it rebuilds from data."""
        payload = rich_engine.export()
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            target.import_from(payload)
            target.smas.rebuild()
            topic_id = payload["data"]["anchors"][0]["anchor_id"]
            hits = target.smas.query(
                SmasQuery(include=[("anchor:topic", topic_id)])
            ).hits
            assert hits, "the topic dimension must resolve after rebuild"
            exported = {e["event_id"] for e in payload["data"]["events"]}
            assert {h.event.event_id for h in hits} <= exported
            assert target.smas.stats()["indexed_events"] == len(exported)
        finally:
            target.close()


class TestSkipStrategy:
    def test_repeat_import_is_idempotent(self, rich_engine, tmp_path):
        payload = rich_engine.export()
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            first = target.import_from(payload)
            assert first.error is None and first.created > 0
            second = target.import_from(payload)
            assert second.error is None
            assert second.created == 0
            assert second.remapped == 0
            assert second.rejected == 0
            assert second.skipped == first.created
            _assert_roundtrip(rich_engine, target)
        finally:
            target.close()

    def test_skip_partial_store_merges_cleanly(self, rich_engine, tmp_path):
        """Import into a store that already holds part of the data."""
        payload = rich_engine.export()
        data = payload["data"]
        partial = {
            "format": "cme-json",
            "format_version": "1.0",
            "data": {
                "anchors": data["anchors"],
                "events": data["events"][:1],
                "relations": [],
                "paths": [],
                "path_nodes": [],
                "path_versions": [],
                "gaps": [],
            },
        }
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            seeded = target.import_from(partial, source="seed")
            assert seeded.error is None and seeded.created > 0
            merged = target.import_from(payload, source="merge")
            assert merged.error is None
            assert merged.rejected == 0 and merged.remapped == 0
            # every object from the full payload lands in the store exactly
            # once: pre-seeded rows skip, the rest are created by this pass
            assert merged.created + merged.skipped == sum(
                len(section) for section in data.values()
            )
            _assert_roundtrip(rich_engine, target)
        finally:
            target.close()


class TestRemapStrategy:
    def test_remap_translates_every_internal_reference(self, rich_engine, tmp_path):
        payload = rich_engine.export()
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            target.import_from(payload)
            report = target.import_from(payload, strategy="new_id_remap")
            assert report.error is None
            assert report.remapped > 0 and report.created == 0

            old = payload["data"]
            new = target.export()["data"]

            old_path = old["paths"][0]["path_id"]
            remapped_paths = [
                p for p in new["paths"]
                if p["name"] == old["paths"][0]["name"]
                and p["path_id"] != old_path
            ]
            assert remapped_paths, "the path should have been re-created under a new id"
            new_path = remapped_paths[0]

            # the remapped chain must be fully self-consistent
            snapshots = [
                v for v in new["path_versions"] if v["path_id"] == new_path["path_id"]
            ]
            assert snapshots, "snapshots must follow the remapped path"
            node_ids = {n for v in snapshots for n in v["node_ids"]}
            nodes = [n for n in new["path_nodes"] if n["node_id"] in node_ids]
            assert nodes
            events = {n["event_id"] for n in nodes}
            assert events
            old_event_ids = {e["event_id"] for e in old["events"]}
            assert not (events & old_event_ids), (
                "node references must be translated to the remapped event ids"
            )
            # anchors alias to existing identities: no new anchors appear
            assert len(new["anchors"]) == len(old["anchors"])
        finally:
            target.close()

    def test_remap_keeps_gap_trigger_signature_consistent(self, rich_engine, tmp_path):
        """A remapped gap must key on the REMAPPED ids, or the next
        recheck fires a duplicate gap for the same underlying fact."""
        payload = rich_engine.export()
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            target.import_from(payload)
            report = target.import_from(payload, strategy="new_id_remap")
            assert report.error is None
            # every gap in the store must have a consistent signature:
            # re-running detection must not fire NEW gaps for remapped rows
            report2 = target.gaps.recheck(assumption_window_days=30, now=NOW)
            assert report2.created == []
        finally:
            target.close()


class TestBadRowsAndRollback:
    def test_validation_failures_skip_bad_rows_only(self, tmp_path):
        """Rows failing validation are rejected; good rows still import."""
        engine = CognitiveMemoryEngine(str(tmp_path / "a.db"))
        try:
            anchor = engine.anchors.create_anchor(anchor_type="topic", name="t")
            payload = {
                "format": "cme-json",
                "format_version": "1.0",
                "data": {
                    "anchors": [
                        {
                            "anchor_id": "anc_new1",
                            "anchor_type": "topic",
                            "name": "fresh-topic",
                        },
                        {
                            "anchor_id": "bad_id",
                            "anchor_type": "not-a-type",
                            "name": "garbage",
                        },
                    ],
                    "events": [
                        {
                            "event_id": "evt_good1",
                            "event_type": "observation",
                            "raw_content": "fine row",
                            "anchor_ids": ["anc_new1"],
                        },
                        {
                            # references a missing anchor -> cascading reject
                            "event_id": "evt_bad1",
                            "event_type": "observation",
                            "raw_content": "dangling row",
                            "anchor_ids": ["anc_missing"],
                        },
                    ],
                    "relations": [],
                    "paths": [],
                    "path_nodes": [],
                    "path_versions": [],
                    "gaps": [],
                },
            }
            report = engine.import_from(payload)
            assert report.error is None
            assert report.created == 2
            assert report.rejected == 2
            assert engine.anchors.get_anchor("anc_new1") is not None
            assert engine.events.get_event("evt_good1") is not None
            assert not engine.events._events.exists("evt_bad1")
        finally:
            engine.close()

    def test_execution_failure_rolls_back_everything(self, rich_engine, tmp_path):
        """A storage-level failure mid-import rolls the whole batch back -
        the importer never produces a partially committed state."""
        payload = rich_engine.export()
        engine = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            # poison one event row so phase-2 execution fails AFTER other
            # rows have been written inside the transaction: events are
            # written before path_nodes, so corrupt the LAST gap section
            # via a duplicate trigger signature (UNIQUE on gaps table)
            data = payload["data"]
            assert data["gaps"]
            data["gaps"].append(dict(data["gaps"][0], gap_id="gap_dup_row"))

            report = engine.import_from(payload, source="poisoned")
            assert report.error is not None
            # nothing was committed - even though earlier sections were
            # already written when the failure happened
            assert engine.paths._paths.list_all() == []
            assert [e for e in engine.events._events.iter_all_models()] == []
            # and SMAS index agrees with the (empty) store - P2 undo contract
            assert engine.smas.stats()["indexed_events"] == 0
        finally:
            engine.close()

    def test_bad_format_rejected(self, rich_engine):
        import copy
        with pytest.raises(Exception):
            rich_engine.import_from({"format": "xml", "format_version": "1.0", "data": {}})
        payload = rich_engine.export()
        payload = copy.deepcopy(payload)
        payload["format_version"] = "9.9"
        with pytest.raises(Exception):
            rich_engine.import_from(payload)
        payload = copy.deepcopy(payload)
        payload["format_version"] = "1.0"
        payload["data"]["unknown_section"] = []
        with pytest.raises(Exception):
            rich_engine.import_from(payload)

    def test_missing_current_version_snapshot_rejected(self, tmp_path):
        engine = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            payload = {
                "format": "cme-json", "format_version": "1.0",
                "data": {
                    "anchors": [
                        {"anchor_id": "anc_a", "anchor_type": "topic", "name": "n"},
                    ],
                    "events": [
                        {"event_id": "evt_e", "event_type": "observation",
                         "raw_content": "x", "anchor_ids": ["anc_a"]},
                    ],
                    "relations": [],
                    "paths": [{
                        "path_id": "pth_p", "name": "p", "current_version": 3,
                    }],
                    "path_nodes": [{
                        "path_id": "pth_p", "node_id": "nd_n",
                        "event_id": "evt_e", "chain_annotation": "a",
                    }],
                    "path_versions": [{
                        "path_version_id": "pv_v", "path_id": "pth_p",
                        "version": 1, "node_ids": ["nd_n"],
                        "additional_node_ids": [], "path_edges": [],
                        "annotation": None,
                    }],
                    "gaps": [],
                },
            }
            report = engine.import_from(payload)
            assert report.error is None
            # the path (bad current_version) + its node + its snapshot
            # all cascade out; the unrelated anchor + event import
            assert report.rejected == 3
            assert report.created == 2
            # the path claims current_version 3 but only v1 exists -> dropped
            with pytest.raises(Exception):
                engine.paths.get_path("pth_p")
            # its node + snapshot cascade out too
            assert engine.paths._nodes.get("nd_n") is None
            assert engine.paths._versions.get("pth_p", 1) is None
        finally:
            engine.close()


class TestAuditAndBackup:
    def test_import_batch_recorded(self, rich_engine, tmp_path):
        payload = rich_engine.export()
        target = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            report = target.import_from(payload, source="audit-test")
            rows = target._db.query_all(
                "SELECT * FROM import_batches ORDER BY imported_at"
            )
            assert len(rows) == 1
            row = rows[0]
            assert row["import_batch_id"] == report.import_batch_id
            assert row["source"] == "audit-test"
            assert row["strategy"] == "skip"
            assert row["created_count"] == report.created
            summary = json.loads(row["summary"])
            assert summary["import_batch_id"] == report.import_batch_id
        finally:
            target.close()

    def test_failed_import_still_audited(self, rich_engine, tmp_path):
        payload = rich_engine.export()
        engine = CognitiveMemoryEngine(str(tmp_path / "t.db"))
        try:
            data = payload["data"]
            data["gaps"].append(dict(data["gaps"][0], gap_id="gap_dup_row"))
            report = engine.import_from(payload, source="doomed")
            assert report.error is not None
            rows = engine._db.query_all("SELECT * FROM import_batches")
            assert len(rows) == 1
            assert json.loads(rows[0]["summary"])["error"] == report.error
            assert rows[0]["created_count"] == 0
        finally:
            engine.close()

    def test_backup_and_restore(self, rich_engine, tmp_path):
        dest = tmp_path / "backup.db"
        rich_engine.backup_to(dest)
        assert dest.exists()
        restored = CognitiveMemoryEngine(str(dest))
        try:
            _assert_roundtrip(rich_engine, restored)
        finally:
            restored.close()
