"""P5.2 HTTP API tests: FastAPI adapter over the shared service layer.

Every endpoint must behave like the underlying service call: same JSON
result, same CME error codes (rendered with the shared error envelope
and mapped HTTP status codes).
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from cme.interfaces.http_api import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(str(tmp_path / "http.db"))
    with TestClient(app) as c:
        yield c


class TestHealthAndAnchors:
    def test_health(self, client):
        body = client.get("/health").json()
        assert body["ok"] is True
        assert body["schema_version"] == 5

    def test_anchor_crud_round(self, client):
        created = client.post(
            "/anchors",
            json={"anchor_type": "topic", "name": "risk", "definition": "d"},
        )
        assert created.status_code == 200
        anchor = created.json()
        assert anchor["anchor_id"].startswith("anc_")

        fetched = client.get(f"/anchors/{anchor['anchor_id']}")
        assert fetched.status_code == 200
        assert fetched.json() == anchor

        found = client.get("/anchors", params={"q": "risk"})
        assert found.status_code == 200
        assert anchor["anchor_id"] in [a["anchor_id"] for a in found.json()]

        updated = client.patch(
            f"/anchors/{anchor['anchor_id']}",
            json={"definition": "revised"},
        )
        assert updated.status_code == 200
        assert updated.json()["definition"] == "revised"

    def test_duplicate_anchor_maps_to_409(self, client):
        client.post("/anchors", json={"anchor_type": "topic", "name": "dup"})
        resp = client.post("/anchors", json={"anchor_type": "topic", "name": "dup"})
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "duplicate"

    def test_missing_anchor_maps_to_404(self, client):
        resp = client.get("/anchors/anc_missing")
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "not_found"


class TestEventsAndRelations:
    def test_event_create_get_update(self, client):
        anchor = client.post(
            "/anchors", json={"anchor_type": "topic", "name": "t"}
        ).json()
        event = client.post(
            "/events",
            json={
                "event_type": "judgment",
                "raw_content": "caps first",
                "anchor_ids": [anchor["anchor_id"]],
                "context": {"project": "p1"},
            },
        ).json()
        assert event["anchor_ids"] == [anchor["anchor_id"]]

        fetched = client.get(f"/events/{event['event_id']}")
        assert fetched.json() == event

        updated = client.patch(
            f"/events/{event['event_id']}",
            json={"normalized_content": "caps are the first defense"},
        )
        assert updated.status_code == 200
        assert updated.json()["normalized_content"] == "caps are the first defense"

    def test_identity_fields_rejected_with_service_semantics(self, client):
        event = client.post(
            "/events", json={"event_type": "observation", "raw_content": "x"}
        ).json()
        resp = client.patch(
            f"/events/{event['event_id']}", json={"raw_content": "changed"}
        )
        # immutable identity: the service layer rejects it (constraint)
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "immutable"

    def test_relation_lifecycle(self, client):
        a = client.post(
            "/events", json={"event_type": "observation", "raw_content": "a"}
        ).json()
        b = client.post(
            "/events", json={"event_type": "judgment", "raw_content": "b"}
        ).json()
        relation = client.post(
            "/relations",
            json={
                "relation_type": "supports",
                "from_event_id": a["event_id"],
                "to_event_id": b["event_id"],
                "confirmation_status": "unconfirmed",
                "evidence": ["smas:shared_dimensions=[context:project]"],
            },
        ).json()
        assert relation["confirmation_status"] == "unconfirmed"

        confirmed = client.post(
            f"/relations/{relation['relation_id']}/confirm",
            json={"confirmed_by": "user:kaiven", "note": "reviewed"},
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["confirmation_status"] == "confirmed"
        assert confirmed.json()["confirmed_by"] == "user:kaiven"

        # the generic patch channel can no longer touch confirmation
        # status - agents must not smuggle their own judgement through
        refused = client.patch(
            f"/relations/{relation['relation_id']}",
            json={"confirmation_status": "unconfirmed"},
        )
        assert refused.status_code == 422

        listed = client.get(f"/events/{b['event_id']}/relations")
        assert relation["relation_id"] in [r["relation_id"] for r in listed.json()]

        by_status = client.get("/relations", params={"confirmation_status": "confirmed"})
        assert [r["relation_id"] for r in by_status.json()] == [relation["relation_id"]]

    def test_missing_reference_maps_to_422(self, client):
        resp = client.post(
            "/events",
            json={
                "event_type": "observation",
                "raw_content": "x",
                "anchor_ids": ["anc_missing"],
            },
        )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "reference_integrity"


class TestSmasSearch:
    def test_search_endpoint_runs_smas_query(self, client):
        anchor = client.post(
            "/anchors", json={"anchor_type": "topic", "name": "risk"}
        ).json()
        event = client.post(
            "/events",
            json={
                "event_type": "judgment",
                "raw_content": "caps",
                "anchor_ids": [anchor["anchor_id"]],
                "context": {"project": "p1"},
            },
        ).json()
        other = client.post(
            "/events",
            json={"event_type": "observation", "raw_content": "unrelated"},
        ).json()

        resp = client.post(
            "/search/events",
            json={"include": [["anchor:topic", anchor["anchor_id"]]]},
        )
        assert resp.status_code == 200
        body = resp.json()
        hit_ids = [h["event"]["event_id"] for h in body["hits"]]
        assert event["event_id"] in hit_ids
        assert other["event_id"] not in hit_ids

        both = client.post(
            "/search/events",
            json={"include": [
                ["anchor:topic", anchor["anchor_id"]],
                ["context:project", "p1"],
            ]},
        )
        assert both.json()["hits"], "include is AND - both dimensions hit"


class TestPaths:
    def test_path_versions_and_history(self, client):
        e1 = client.post(
            "/events", json={"event_type": "observation", "raw_content": "1"}
        ).json()
        e2 = client.post(
            "/events", json={"event_type": "observation", "raw_content": "2"}
        ).json()

        path = client.post(
            "/paths",
            json={"name": "chain", "event_ids": [e1["event_id"]]},
        ).json()
        assert path["current_version"] == 1

        shown = client.get(f"/paths/{path['path_id']}")
        assert shown.json()["path"]["path_id"] == path["path_id"]
        assert shown.json()["current_version"]["version"] == 1

        appended = client.post(
            f"/paths/{path['path_id']}/append-events",
            json={"event_ids": [e2["event_id"]]},
        )
        assert appended.json()["version"] == 2

        history = client.get(f"/paths/{path['path_id']}/versions")
        assert [v["version"] for v in history.json()] == [1, 2]

        v1 = client.get(f"/paths/{path['path_id']}/versions/1")
        assert v1.json()["version"] == 1

    def test_old_version_is_immutable(self, client):
        e1 = client.post(
            "/events", json={"event_type": "observation", "raw_content": "1"}
        ).json()
        path = client.post(
            "/paths", json={"name": "p", "event_ids": [e1["event_id"]]}
        ).json()
        v1_before = client.get(f"/paths/{path['path_id']}/versions/1").json()
        e2 = client.post(
            "/events", json={"event_type": "observation", "raw_content": "2"}
        ).json()
        client.post(
            f"/paths/{path['path_id']}/append-events",
            json={"event_ids": [e2["event_id"]]},
        )
        # v1 snapshot must not drift: history is append-only
        v1_after = client.get(f"/paths/{path['path_id']}/versions/1").json()
        assert v1_after == v1_before
        v2 = client.get(f"/paths/{path['path_id']}/versions/2").json()
        assert len(v2["node_ids"]) == 2

    def test_missing_path_version_maps_to_404(self, client):
        e1 = client.post(
            "/events", json={"event_type": "observation", "raw_content": "1"}
        ).json()
        path = client.post(
            "/paths", json={"name": "p", "event_ids": [e1["event_id"]]}
        ).json()
        resp = client.get(f"/paths/{path['path_id']}/versions/9")
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "not_found"


class TestGaps:
    def test_detect_list_and_lifecycle(self, client):
        client.post(
            "/events", json={"event_type": "judgment", "raw_content": "assume"}
        )
        question = client.post(
            "/events", json={"event_type": "question", "raw_content": "?"}
        ).json()

        report = client.post("/gaps/detect", json={"assumption_window_days": 30}).json()
        assert report["created"]
        gap = report["created"][0]
        assert gap["rule_id"] == "GAP-002"
        assert question["event_id"] in gap["source_event_ids"]

        listed = client.get("/gaps", params={"status": "detected"})
        assert gap["gap_id"] in [g["gap_id"] for g in listed.json()]

        deferred = client.patch(
            f"/gaps/{gap['gap_id']}",
            json={"status": "deferred", "annotation": "later"},
        )
        assert deferred.status_code == 200
        assert deferred.json()["status"] == "deferred"

        # deferred is still open: it shows up in recheck as still present
        again = client.post("/gaps/detect", json={}).json()
        still = {
            (g["rule_id"], g["rule_version"], g["trigger_signature"])
            for g in again["still_present"]
        }
        assert (gap["rule_id"], gap["rule_version"], gap["trigger_signature"]) in still

    def test_gap_update_invalid_status(self, client):
        question = client.post(
            "/events", json={"event_type": "question", "raw_content": "?"}
        ).json()
        report = client.post("/gaps/detect", json={}).json()
        gap = report["created"][0]
        resp = client.patch(
            f"/gaps/{gap['gap_id']}", json={"status": "bogus"}
        )
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "validation_error"


class TestDataManagement:
    def _seed(self, client):
        anchor = client.post(
            "/anchors", json={"anchor_type": "topic", "name": "risk"}
        ).json()
        client.post(
            "/events",
            json={
                "event_type": "judgment",
                "raw_content": "caps",
                "anchor_ids": [anchor["anchor_id"]],
            },
        )
        client.post("/events", json={"event_type": "question", "raw_content": "?"})
        return client.post("/gaps/detect", json={}).json()

    def test_export_import_roundtrip_over_http(self, client, tmp_path):
        self._seed(client)
        payload = client.get("/export").json()

        other_app = create_app(str(tmp_path / "target.db"))
        with TestClient(other_app) as other:
            report = other.post(
                "/import", json={"payload": payload, "strategy": "skip"}
            ).json()
            assert report["error"] is None
            total = sum(len(v) for v in payload["data"].values())
            assert report["created"] == total

            again = other.post(
                "/import", json={"payload": payload, "strategy": "skip"}
            ).json()
            assert again["created"] == 0
            assert again["skipped"] == total

            remapped = other.post(
                "/import", json={"payload": payload, "strategy": "new_id_remap"}
            ).json()
            assert remapped["error"] is None
            assert remapped["remapped"] > 0

            restored_payload = other.get("/export").json()
            assert restored_payload["data"]["events"]
            assert restored_payload["data"]["gaps"]

    def test_import_rejects_body_without_payload(self, client):
        resp = client.post("/import", json={})
        assert resp.status_code == 422
        assert resp.json()["error"]["code"] == "invalid_argument"

    def test_backup_and_restore_over_http(self, client, tmp_path):
        self._seed(client)
        backup = tmp_path / "backup.db"
        resp = client.post("/backup", json={"path": str(backup)})
        assert resp.json()["ok"] is True

        # restore over the live store requires force
        resp = client.post("/restore", json={"path": str(backup)})
        assert resp.status_code == 409
        assert resp.json()["error"]["code"] == "constraint_violation"

        before = client.get("/export").json()
        resp = client.post("/restore", json={"path": str(backup), "force": True})
        assert resp.status_code == 200
        after = client.get("/export").json()
        assert after["data"] == before["data"]

    def test_restore_missing_file_maps_to_404(self, client, tmp_path):
        resp = client.post("/restore", json={"path": str(tmp_path / "nope.db")})
        assert resp.status_code == 404
        assert resp.json()["error"]["code"] == "not_found"
