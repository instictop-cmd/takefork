"""Live pair proposals from local pre-action visual similarity (no provider calls)."""

from __future__ import annotations

import json
from pathlib import Path

from takefork.core.models import (
    Attempt,
    Mode,
    Observation,
    Origin,
    Outcome,
    ProjectSummary,
    ReviewStatus,
    TimeRange,
)
from takefork.core.review import derive_review
from takefork.service import _live_pair_match_evidence

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples" / "sample"


def _attempts() -> list[Attempt]:
    return [
        Attempt(
            id="a",
            start_ms=0,
            end_ms=14000,
            anchor_ms=8000,
            outcome=Outcome.ERROR,
            outcome_ms=10000,
            review_status=ReviewStatus.OK,
            origin=Origin.LIVE_GEMINI,
        ),
        Attempt(
            id="b",
            start_ms=18000,
            end_ms=32000,
            anchor_ms=26000,
            outcome=Outcome.SUCCESS,
            outcome_ms=28000,
            review_status=ReviewStatus.OK,
            origin=Origin.LIVE_GEMINI,
        ),
    ]


def test_live_pair_match_evidence_compares_pre_action_frames() -> None:
    evidence = _live_pair_match_evidence(_attempts(), SAMPLE / "recording.mp4")
    assert len(evidence) == 1
    item = evidence[0]
    assert {item.left_id, item.right_id} == {"a", "b"}
    assert item.matched_frames == 2
    assert item.similarity is not None and item.similarity >= 0.85
    assert any("pHash" in line for line in item.evidence)


def test_live_pair_match_evidence_rejects_missing_source_or_same_outcome(tmp_path: Path) -> None:
    assert _live_pair_match_evidence(_attempts(), tmp_path / "missing.mp4") == []
    attempts = _attempts()
    attempts[1] = attempts[1].model_copy(update={"outcome": Outcome.ERROR})
    assert _live_pair_match_evidence(attempts, SAMPLE / "recording.mp4") == []


def test_live_evidence_proposes_pair_through_derive_review() -> None:
    raw = json.loads((SAMPLE / "fixture_observations.json").read_text(encoding="utf-8"))
    observations = [
        Observation.model_validate({**row, "origin": "live_gemini", "run_id": "live-test"})
        for row in raw["observations"]
    ]
    project = ProjectSummary(
        id="live-test",
        title="Live test",
        mode=Mode.LIVE,
        source_name="recording.mp4",
        duration_ms=36000,
        width=1280,
        height=800,
        fps=30.0,
        origin=Origin.LIVE_GEMINI,
    )
    kwargs = {
        "project": project,
        "observations": observations,
        "included_spans": [TimeRange(start_ms=0, end_ms=36000)],
        "run_id": "live-test",
        "task": "Join the waitlist",
        "success_cue": "A confirmation says I joined",
        "origin": Origin.LIVE_GEMINI,
        "mode": Mode.LIVE,
    }
    first = derive_review(**kwargs)
    assert [a.id for a in first.attempts] == ["a", "b"]
    assert first.pairs == []
    evidence = _live_pair_match_evidence(first.attempts, SAMPLE / "recording.mp4")
    second = derive_review(**kwargs, match_evidence=evidence)
    assert len(second.pairs) == 1
    pair = second.pairs[0]
    assert (pair.left, pair.right, pair.offset_ms) == ("a", "b", 2000)
    assert pair.confirmed and pair.resolved
    assert pair.match_similarity is not None and pair.match_similarity >= 0.85
    assert second.demo is not None and second.demo.filename == "demo.mp4"
    assert [e.filename for e in second.evidence] == ["evidence/attempt-a.mp4"]
