from __future__ import annotations

import json
from pathlib import Path

import pytest

from takefork.core.models import Origin
from takefork.providers.fixture import (
    FIXTURE_FILENAME,
    FixtureError,
    load_fixture_observations,
)


def _write(tmp_path: Path, payload, *, filename: str = FIXTURE_FILENAME) -> Path:
    path = tmp_path / filename
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _obs(obs_id="obs-1", **overrides):
    data = {
        "id": obs_id,
        "run_id": "fixture-run-1",
        "pts_ms": 10000,
        "question_id": "error",
        "probability": 1.0,
        "confidence": 1.0,
        "origin": "sample_hand_labeled",
    }
    data.update(overrides)
    return data


def _flat_payload(**overrides):
    payload = {
        "schema_version": 1,
        "origin": "sample_hand_labeled",
        "run_id": "fixture-run-1",
        "model": "hand_labeled",
        "adapter_version": "fixture-v1",
        "created_at": "2026-12-16T00:00:00Z",
        "task": "Join the waitlist",
        "success_cue": "Confirmation of joining",
        "duration_ms": 36000,
        "observations": [
            _obs("obs-a", pts_ms=10000, question_id="error", probability=1.0),
            _obs("obs-b", pts_ms=28000, question_id="success", probability=1.0),
            _obs("obs-c", pts_ms=28000, question_id="error", probability=0.0, confidence=0.9),
        ],
    }
    payload.update(overrides)
    return payload


def test_loads_valid_flat_fixture_and_preserves_hand_labeled_origin(tmp_path):
    _write(tmp_path, _flat_payload())
    run = load_fixture_observations(tmp_path)
    assert run.run_id == "fixture-run-1"
    assert run.origin == Origin.SAMPLE_HAND_LABELED
    assert run.origin.value == "sample_hand_labeled"
    assert run.model == "hand_labeled"
    assert run.adapter_version == "fixture-v1"
    assert run.created_at == "2026-12-16T00:00:00Z"
    assert run.task == "Join the waitlist"
    assert run.success_cue == "Confirmation of joining"
    assert run.duration_ms == 36000
    assert run.fixture_version == 1
    assert [o.id for o in run.observations] == ["obs-a", "obs-b", "obs-c"]
    assert all(o.origin == Origin.SAMPLE_HAND_LABELED for o in run.observations)
    assert all(o.run_id == "fixture-run-1" for o in run.observations)
    assert run.observations[0].probability == 1.0
    assert run.observations[2].probability == 0.0
    assert run.observations[2].confidence == 0.9
    # Round-trip dict is JSON-safe and retains the explicit origin.
    dumped = run.to_dict()
    assert dumped["origin"] == "sample_hand_labeled"
    assert all(o["origin"] == "sample_hand_labeled" for o in dumped["observations"])
    # Passing the fixture file path directly is tolerated too.
    direct = load_fixture_observations(tmp_path / FIXTURE_FILENAME)
    assert direct.run_id == run.run_id
    assert len(direct.observations) == len(run.observations)


def test_nested_run_metadata_and_date_tolerance(tmp_path):
    payload = {
        "run": {
            "id": "nested-run",
            "origin": "sample_hand_labeled",
            "model": "hand_labeled",
            "date": "2026-12-16",
            "created_at": "2026-12-16T12:30:00+00:00",
        },
        "metadata": {"reviewer": "second-reviewer", "duration_ms": 36000},
        "observations": [
            {"id": "o1", "pts_ms": 10000, "question_id": "error", "probability": 1.0},
            {"id": "o2", "pts_ms": 28000, "question_id": "success", "probability": 0.9},
        ],
    }
    _write(tmp_path, payload)
    run = load_fixture_observations(tmp_path)
    assert run.run_id == "nested-run"
    assert run.created_at == "2026-12-16T12:30:00+00:00"
    assert run.metadata["reviewer"] == "second-reviewer"
    assert run.metadata["date"] == "2026-12-16"
    assert run.duration_ms == 36000
    # Missing per-observation origin/run_id are filled from validated run metadata.
    assert all(o.origin == Origin.SAMPLE_HAND_LABELED for o in run.observations)
    assert all(o.run_id == "nested-run" for o in run.observations)

    # date-only fallback and epoch timestamps are tolerated without failing.
    _write(tmp_path, _flat_payload(created_at=None, date="2026-12-16"))
    date_run = load_fixture_observations(tmp_path)
    assert date_run.created_at == "2026-12-16"

    y2k_ms = 946684800000
    _write(tmp_path, _flat_payload(created_at=y2k_ms))
    epoch_run = load_fixture_observations(tmp_path)
    assert epoch_run.created_at is not None and epoch_run.created_at.startswith("2000-01-01")

    # An unrecognized date string is kept verbatim rather than crashing.
    _write(tmp_path, _flat_payload(created_at="16 December 2026"))
    loose_run = load_fixture_observations(tmp_path)
    assert loose_run.created_at == "16 December 2026"


def test_observations_as_id_keyed_mapping(tmp_path):
    payload = _flat_payload()
    payload["observations"] = {
        "obs-a": {"pts_ms": 1000, "question_id": "error", "probability": 1.0},
        "obs-b": {"id": "explicit-b", "pts_ms": 2000, "question_id": "success", "probability": 0.0},
    }
    _write(tmp_path, payload)
    run = load_fixture_observations(tmp_path)
    assert [o.id for o in run.observations] == ["obs-a", "explicit-b"]


def test_missing_file_is_error_with_no_fallback(tmp_path):
    with pytest.raises(FixtureError, match=FIXTURE_FILENAME):
        load_fixture_observations(tmp_path)
    with pytest.raises(FixtureError):
        load_fixture_observations(tmp_path / "does-not-exist")


def test_invalid_json_and_non_object_fixture_rejected(tmp_path):
    _write(tmp_path, "{not json")
    with pytest.raises(FixtureError, match="valid JSON"):
        load_fixture_observations(tmp_path)
    _write(tmp_path, "[1, 2, 3]")
    with pytest.raises(FixtureError, match="JSON object"):
        load_fixture_observations(tmp_path)


def test_origin_must_be_sample_hand_labeled(tmp_path):
    _write(tmp_path, _flat_payload(origin="live_gemini"))
    with pytest.raises(FixtureError, match="origin"):
        load_fixture_observations(tmp_path)
    _write(tmp_path, _flat_payload(origin="manual"))
    with pytest.raises(FixtureError, match="origin"):
        load_fixture_observations(tmp_path)
    payload = _flat_payload()
    del payload["origin"]
    _write(tmp_path, payload)
    with pytest.raises(FixtureError, match="missing origin"):
        load_fixture_observations(tmp_path)

    # A single observation cannot smuggle live origin into fixture replay.
    payload = _flat_payload()
    payload["observations"][1]["origin"] = "live_gemini"
    _write(tmp_path, payload)
    with pytest.raises(FixtureError, match="origin"):
        load_fixture_observations(tmp_path)

    # Conflicting top-level/run origins are rejected too.
    payload = _flat_payload()
    payload["run"] = {"origin": "live_gemini", "run_id": "fixture-run-1"}
    _write(tmp_path, payload)
    with pytest.raises(FixtureError, match="origin"):
        load_fixture_observations(tmp_path)


def test_run_id_and_observation_ids_validated(tmp_path):
    payload = _flat_payload()
    del payload["run_id"]
    _write(tmp_path, payload)
    with pytest.raises(FixtureError, match="run_id"):
        load_fixture_observations(tmp_path)

    _write(tmp_path, _flat_payload(run_id="   "))
    with pytest.raises(FixtureError, match="run_id"):
        load_fixture_observations(tmp_path)

    payload = _flat_payload()
    payload["observations"][1]["id"] = "obs-a"
    _write(tmp_path, payload)
    with pytest.raises(FixtureError, match="duplicate observation id"):
        load_fixture_observations(tmp_path)

    for bad_id in (None, "", 123):
        payload = _flat_payload()
        payload["observations"][0]["id"] = bad_id
        _write(tmp_path, payload)
        with pytest.raises(FixtureError, match="id"):
            load_fixture_observations(tmp_path)

    payload = _flat_payload()
    payload["observations"][0]["run_id"] = "other-run"
    _write(tmp_path, payload)
    with pytest.raises(FixtureError, match="run_id"):
        load_fixture_observations(tmp_path)


@pytest.mark.parametrize(
    "mutator",
    [
        lambda o: o.update({"probability": 1.5}),
        lambda o: o.update({"probability": -0.1}),
        lambda o: o.update({"probability": "high"}),
        lambda o: o.update({"confidence": True}),
        lambda o: o.update({"pts_ms": -5}),
        lambda o: o.update({"question_id": ""}),
        lambda o: o.update({"unexpected_field": "nope"}),
        lambda o: o.update({"origin": "live_gemini"}),
    ],
)
def test_observation_model_validation(tmp_path, mutator):
    payload = _flat_payload()
    mutator(payload["observations"][0])
    _write(tmp_path, payload)
    with pytest.raises(FixtureError):
        load_fixture_observations(tmp_path)


def test_observation_null_probability_is_preserved_as_unknown(tmp_path):
    payload = _flat_payload()
    payload["observations"][0]["probability"] = None
    payload["observations"][0]["error"] = "missing_answer"
    _write(tmp_path, payload)
    run = load_fixture_observations(tmp_path)
    assert run.observations[0].probability is None
    assert run.observations[0].error == "missing_answer"


def test_missing_observations_key_or_bad_metadata_rejected(tmp_path):
    payload = _flat_payload()
    del payload["observations"]
    _write(tmp_path, payload)
    with pytest.raises(FixtureError, match="observations"):
        load_fixture_observations(tmp_path)

    _write(tmp_path, _flat_payload(observations="not-a-list"))
    with pytest.raises(FixtureError, match="observations"):
        load_fixture_observations(tmp_path)

    _write(tmp_path, _flat_payload(observations=[["not", "an", "object"]]))
    with pytest.raises(FixtureError, match="object"):
        load_fixture_observations(tmp_path)

    _write(tmp_path, _flat_payload(duration_ms="36000"))
    with pytest.raises(FixtureError, match="duration_ms"):
        load_fixture_observations(tmp_path)
