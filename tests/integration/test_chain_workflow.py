"""End-to-end candidate-to-chain workflow (P3, spec 4.7 + 5.1).

The scenario the P2/P3 review asked for:

    A person first forms a judgment about a problem; later, in a
    DIFFERENT business scenario, they hit a similar problem and their
    practice corrects the original judgment; afterwards they distill a
    reusable method out of it.

The three events may share no topic at all - SMAS finds them through
the cross-dimensional intersection; a HUMAN (or Agent + user) confirms
the association; only then does the Logical Chain Engine organize them
into a cognitive-evolution path. The value to demonstrate: CME does not
just remember what a person said - it can show how their understanding
formed, what influenced and corrected it, and how it became reusable.
"""

from __future__ import annotations

import pytest

from cme import CognitiveMemoryEngine
from cme.core.models.event_relation import ConfirmationStatus, RelationType


@pytest.fixture
def evolution(tmp_path):
    """Seed the judgment -> correction -> method scenario plus noise.

    J1 initial judgment: domain=finance, role=risk-officer,
       scenario=credit-review, topic=risk-modeling
    J2 practical correction: same domain/role but scenario=payments,
       topic=ops-lessons (shares NO topic with J1)
    J3 distilled method: domain=finance, role=risk-officer,
       scenario=credit-review, topic=methodology (shares NO topic)
    N1 noise: same topic as J1 but different domain/role/scenario
    """
    eng = CognitiveMemoryEngine(tmp_path / "evolution.db")
    anchors = {}
    for key, atype, name in [
        ("t_risk", "topic", "risk-modeling"),
        ("t_ops", "topic", "ops-lessons"),
        ("t_method", "topic", "methodology"),
        ("d_fin", "domain", "finance"),
        ("r_officer", "role", "risk-officer"),
        ("s_credit", "scenario", "credit-review"),
        ("s_pay", "scenario", "payments"),
        ("d_eng", "domain", "engineering"),
    ]:
        anchors[key] = eng.anchors.create_anchor(
            anchor_type=atype, name=name
        ).anchor_id

    j1 = eng.events.create_event(
        event_type="judgment",
        raw_content="High default correlation means the portfolio must cap "
        "single-sector exposure at 20%.",
        anchor_ids=[anchors["t_risk"], anchors["d_fin"], anchors["r_officer"],
                    anchors["s_credit"]],
        context={"project_id": "credit-risk-2026"},
    )
    j2 = eng.events.create_event(
        event_type="insight",
        raw_content="Payments operations showed the cap fails when the sector "
        "itself is the whole book - exposure must be judged per scenario, not "
        "per sector alone.",
        anchor_ids=[anchors["t_ops"], anchors["d_fin"], anchors["r_officer"],
                    anchors["s_pay"]],
        context={"project_id": "credit-risk-2026"},
    )
    j3 = eng.events.create_event(
        event_type="decision",
        raw_content="Adopt scenario-weighted exposure limits: sector caps stay, "
        "plus a scenario stress check before any single-name increase.",
        anchor_ids=[anchors["t_method"], anchors["d_fin"], anchors["r_officer"],
                    anchors["s_credit"]],
        context={"project_id": "credit-risk-2026"},
    )
    noise = eng.events.create_event(
        event_type="observation",
        raw_content="The risk-modeling paper index needs a bibliography refresh.",
        anchor_ids=[anchors["t_risk"], anchors["d_eng"]],
        context={"project_id": "unrelated-ops"},
    )
    yield eng, anchors, (j1, j2, j3, noise)
    eng.close()


class TestSmasFindsWhatTopicSearchCannot:
    def test_expand_surfaces_judgment_correction_method_across_topics(
        self, evolution
    ):
        eng, _, (j1, j2, j3, noise) = evolution
        expansion = eng.smas.expand(j1.event_id, limit=10)
        assert expansion.seed_dimensions  # the judgment's own dimensions

        hits = {h.event.event_id: h for h in expansion.hits}
        # The correction and the method share no topic with the judgment,
        # yet the multidimensional intersection surfaces both - ranked
        # by shared-dimension evidence, above the single-topic noise.
        assert j2.event_id in hits, "correction (no shared topic) must surface"
        assert j3.event_id in hits, "method (no shared topic) must surface"
        assert noise.event_id not in hits or (
            hits[j2.event_id].hit_count > hits[noise.event_id].hit_count
        )
        assert hits[j2.event_id].hit_count >= 3  # domain + role + context
        # Explainability: the shared dimensions are the evidence.
        dims = set(hits[j2.event_id].hit_dimensions)
        assert ("anchor:domain", None) not in dims  # dimension names present:
        dim_names = {name for name, _value in dims}
        assert "anchor:domain" in dim_names
        assert "anchor:role" in dim_names
        assert "context:project_id" in dim_names


class TestCandidateToChainDiscipline:
    def test_candidates_require_confirmation_before_chain_inclusion(
        self, evolution
    ):
        """Spec 4.7: SMAS discovers, it does not confirm. A relation born
        from an expand() hit starts UNCONFIRMED and only enters the chain
        after an explicit confirmation - the flow, not just the storage."""
        eng, _, (j1, j2, j3, _noise) = evolution
        expansion = eng.smas.expand(j1.event_id, limit=10)
        hits = {h.event.event_id: h for h in expansion.hits}

        # Step 1: propose, with the SMAS evidence attached, unconfirmed.
        proposal = eng.relations.create_relation(
            relation_type=RelationType.REFINES,
            from_event_id=j1.event_id,
            to_event_id=j2.event_id,
            source="agent",
            confirmation_status=ConfirmationStatus.UNCONFIRMED,
            evidence=[
                f"smas:shared_dimensions={list(hits[j2.event_id].hit_dimensions)}"
            ],
            annotation="Does the payments lesson refine the original cap rule?",
        )
        assert proposal.confirmation_status == ConfirmationStatus.UNCONFIRMED

        # Step 2: human confirms (the explicit judgment step) - through
        # the single human-only confirm() path, with a named confirmer.
        confirmed = eng.relations.confirm(
            proposal.relation_id, confirmed_by="user:kaiven via chat"
        )
        assert confirmed.confirmation_status == ConfirmationStatus.CONFIRMED
        assert confirmed.confirmed_by == "user:kaiven via chat"
        candidate = eng.relations.create_relation(
            relation_type=RelationType.REFINES,
            from_event_id=j2.event_id,
            to_event_id=j3.event_id,
            source="user",
        )
        eng.relations.confirm(candidate.relation_id, confirmed_by="user:kaiven")

        # Step 3: only now organize the evolution path.
        path = eng.paths.create_path_from_events(
            name="exposure-limit thinking, corrected",
            description="How the 20% cap judgment was refined by practice "
            "into scenario-weighted limits.",
            event_ids=[j1.event_id, j2.event_id, j3.event_id],
            annotations=[
                "initial judgment: sector cap",
                "practice correction: scenario view",
                "distilled method: scenario-weighted limits",
            ],
        )
        version = eng.paths.get_current_version(path.path_id)
        nodes = {n.node_id: n for n in eng.paths.list_nodes(path.path_id)}
        assert [nodes[n].event_id for n in version.node_ids] == [
            j1.event_id, j2.event_id, j3.event_id,
        ]
        # Annotations carry the narrative of each stage.
        anns = [nodes[n].chain_annotation for n in version.node_ids]
        assert anns == [
            "initial judgment: sector cap",
            "practice correction: scenario view",
            "distilled method: scenario-weighted limits",
        ]

        # Step 4: the confirmed global relations remain independent of the
        # path (spec 3.2.7 / 5.4): the path does not own event relations.
        outgoing = eng.relations.list_relations_for_event(
            j1.event_id, direction="outgoing"
        )
        assert any(r.relation_type == RelationType.REFINES for r in outgoing)

    def test_chain_grows_and_history_preserves_earlier_understanding(
        self, evolution
    ):
        """The evolution keeps evolving: a later event joins the trunk, old
        versions keep showing what the person believed at that time."""
        eng, anchors, (j1, j2, j3, _noise) = evolution
        path = eng.paths.create_path_from_events(
            name="evolving method",
            event_ids=[j1.event_id, j2.event_id, j3.event_id],
        )
        j4 = eng.events.create_event(
            event_type="insight",
            raw_content="Backtesting shows the scenario weights need a "
            "quarterly recalibration cadence.",
            anchor_ids=[anchors["t_method"]],
            context={"project_id": "credit-risk-2026"},
        )
        v2 = eng.paths.append_events(path.path_id, event_ids=[j4.event_id])
        assert v2.version == 2
        assert len(v2.node_ids) == 4

        v1 = eng.paths.get_version(path.path_id, 1)
        assert len(v1.node_ids) == 3  # the earlier understanding unchanged

        history = eng.paths.list_versions(path.path_id)
        assert [v.version for v in history] == [1, 2]

    def test_branch_off_the_method_and_reuse_events_across_paths(
        self, evolution
    ):
        """Branching inside the chain (supplement node + branches_to) and
        event reuse across chains (the judgment feeds a second path)."""
        eng, _, (j1, j2, j3, _noise) = evolution
        path = eng.paths.create_path_from_events(
            name="main line", event_ids=[j1.event_id, j2.event_id, j3.event_id]
        )
        branch_event = eng.events.create_event(
            event_type="question",
            raw_content="Do scenario weights transfer to liquidity risk too?",
            anchor_ids=[],
            context={"project_id": "credit-risk-2026"},
        )
        eng.paths.add_supplement_events(path.path_id, event_ids=[branch_event.event_id])
        v2 = eng.paths.get_current_version(path.path_id)
        supplement = v2.additional_node_ids[0]
        v3 = eng.paths.add_path_edges(
            path.path_id,
            edges=[
                {
                    "from_node_id": v2.node_ids[2],
                    "to_node_id": supplement,
                    "relation_type": "branches_to",
                }
            ],
        )
        assert v3.path_edges[0].relation_type == "branches_to"

        # Same judgment event in a second path: node reuse is per-path.
        second = eng.paths.create_path_from_events(
            name="risk teaching notes", event_ids=[j1.event_id]
        )
        nodes_a = eng.paths.list_nodes(path.path_id)
        nodes_b = eng.paths.list_nodes(second.path_id)
        assert nodes_b[0].event_id == j1.event_id
        assert {n.node_id for n in nodes_a}.isdisjoint(
            {n.node_id for n in nodes_b}
        )

    def test_split_turns_a_branch_into_an_independent_line(self, evolution):
        """The branch matured into its own line of thought -> split it out.
        The shared event keeps both paths linked (no cross-path edges)."""
        eng, _, (j1, j2, j3, _noise) = evolution
        path = eng.paths.create_path_from_events(
            name="main line", event_ids=[j1.event_id, j2.event_id, j3.event_id]
        )
        v1 = eng.paths.get_current_version(path.path_id)
        j4 = eng.events.create_event(
            event_type="observation",
            raw_content="Liquidity desks started asking for the same weights.",
            anchor_ids=[],
            context={"project_id": "credit-risk-2026"},
        )
        eng.paths.append_events(path.path_id, event_ids=[j4.event_id])
        v2 = eng.paths.get_current_version(path.path_id)
        new_path, origin_version, new_version = eng.paths.split_path(
            path.path_id,
            node_ids=[v2.node_ids[3]],
            name="liquidity transfer question",
        )
        assert origin_version.version == 3
        assert len(origin_version.node_ids) == 3
        assert len(new_version.node_ids) == 1
        # The split-off line references its own fresh node for the same event.
        new_nodes = eng.paths.list_nodes(new_path.path_id)
        assert new_nodes[0].event_id == j4.event_id
