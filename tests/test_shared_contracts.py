"""Tests for shared contracts owned by the build lead (models, detectors, paths)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from takefork.core import detectors as det
from takefork.core.models import (
    DEFAULT_DETECTOR_PACK_VERSION,
    Attempt,
    Outcome,
    Pair,
    PortableManifest,
    TimeRange,
)
from takefork.paths import bundled_dir, data_dir, sample_data_dir


def test_time_range_half_open_and_helpers() -> None:
    span = TimeRange(start_ms=3000, end_ms=13000)
    assert span.duration_ms == 10000
    assert span.contains(3000)
    assert not span.contains(13000)
    assert span.clamp(0, 10000) == TimeRange(start_ms=3000, end_ms=10000)
    assert span.clamp(14000, 20000) is None
    assert span.intersection(TimeRange(start_ms=18000, end_ms=32000)) is None
    with pytest.raises(ValidationError):
        TimeRange(start_ms=100, end_ms=100)
    with pytest.raises(ValidationError):
        TimeRange(start_ms=-1, end_ms=100)


def test_attempt_and_pair_validation() -> None:
    attempt = Attempt(
        id="a",
        start_ms=0,
        end_ms=14000,
        anchor_ms=8000,
        outcome=Outcome.ERROR,
        outcome_ms=10000,
        evidence_range=TimeRange(start_ms=3000, end_ms=13000),
    )
    assert attempt.anchor_ms == 8000
    with pytest.raises(ValidationError):
        Attempt(id="bad", start_ms=0, end_ms=100, anchor_ms=101)
    with pytest.raises(ValidationError):
        Attempt(
            id="bad",
            start_ms=0,
            end_ms=100,
            evidence_range=TimeRange(start_ms=0, end_ms=200),
        )
    with pytest.raises(ValidationError):
        Attempt(id="bad", start_ms=10, end_ms=10)

    pair = Pair(
        id="pair-a-b",
        left="a",
        right="b",
        offset_ms=2000,
        caption_left="Couldn't join",
        caption_right="You're on the list.",
    )
    assert pair.offset_ms == 2000
    with pytest.raises(ValidationError):
        Pair(id="same", left="a", right="a")


def test_portable_manifest_canonical_shape() -> None:
    manifest = PortableManifest.model_validate(
        {
            "schema_version": 1,
            "origin": "sample_hand_labeled",
            "duration_ms": 36000,
            "attempts": [
                {
                    "id": "a",
                    "start_ms": 0,
                    "end_ms": 14000,
                    "anchor_ms": 8000,
                    "outcome_ms": 10000,
                    "outcome": "error",
                },
                {
                    "id": "b",
                    "start_ms": 18000,
                    "end_ms": 32000,
                    "anchor_ms": 26000,
                    "outcome_ms": 28000,
                    "outcome": "success",
                },
            ],
            "pair": {"left": "a", "right": "b", "offset_ms": 2000},
            "outputs": [
                {"file": "demo.mp4", "source": "b", "range_ms": [18000, 32000]},
                {
                    "file": "evidence/attempt-a.mp4",
                    "source": "a",
                    "range_ms": [3000, 13000],
                },
            ],
        }
    )
    assert manifest.pair is not None and manifest.pair.offset_ms == 2000
    with pytest.raises(ValidationError):
        PortableManifest.model_validate(
            {
                "schema_version": 1,
                "origin": "sample_hand_labeled",
                "duration_ms": 1000,
                "outputs": [{"file": "x.mp4", "source": "a", "range_ms": [10, 5]}],
            }
        )


def test_default_detector_pack_is_complete_and_contextual() -> None:
    task = "Join the waitlist"
    cue = "A confirmation says I joined"
    pack = det.get_default_detectors(task, cue)
    assert [item.id for item in pack] == list(det.BUILTIN_DETECTOR_IDS)
    assert set(det.BUILTIN_DETECTOR_IDS) == {
        "task_start",
        "action",
        "waiting",
        "error",
        "success",
        "reset",
        "clear",
    }
    by_id = {item.id: item for item in pack}
    assert task in by_id["task_start"].question
    assert cue in by_id["success"].question
    assert "red branding" in by_id["error"].question.lower()
    assert all(item.builtin for item in pack)
    assert all(item.threshold == 0.8 for item in pack)
    assert len(det.detector_hash(pack)) == 64
    assert det.detector_hash(pack) == det.detector_hash(det.get_default_detectors(task, cue))
    assert det.detector_hash(pack) != det.detector_hash(det.get_default_detectors("Other task", cue))
    assert det.detector_pack_version() == DEFAULT_DETECTOR_PACK_VERSION


def test_example_custom_detector_yaml_loads() -> None:
    example = Path(__file__).resolve().parents[1] / "examples" / "detector.example.yaml"
    loaded = det.load_custom_detectors(example)
    assert [item.id for item in loaded] == ["confirmation_visible", "near_duplicate_form_visible"]
    assert loaded[0].threshold == 0.85
    assert not any(item.builtin for item in loaded)


@pytest.mark.parametrize(
    ("yaml_text", "needle"),
    [
        ("version: 2\ndetectors: {}\n", "version: 1"),
        ("version: 1\ndetectors: {}\n", "non-empty"),
        ("version: 1\nextra: 1\ndetectors: {a: {question: hi}}\n", "unknown top-level"),
        ("version: 1\ndetectors: {error: {question: hi}}\n", "override a built-in"),
        ("version: 1\ndetectors: {a: {question: hi, nope: 1}}\n", "unknown fields"),
        ("version: 1\ndetectors: {a: {question: hi, threshold: true}}\n", "threshold"),
        ("version: 1\ndetectors: {a: {question: hi, threshold: 1.5}}\n", "threshold"),
        ("version: 1\ndetectors: {A: {question: hi}}\n", "detector"),
        ("version: 1\ndetectors: {a: {question: ''}}\n", "question"),
        ("version: 1\ndetectors:\n  a: {question: hi}\n  a: {question: again}\n", "duplicate"),
        ("version: 1\ndetectors: {a: &x {question: hi}, b: *x}\n", "alias"),
        ("version: true\ndetectors: {a: {question: hi}}\n", "version: 1"),
        ("- not\n- a\n- mapping\n", "mapping"),
    ],
)
def test_invalid_custom_detector_yaml_rejected(yaml_text: str, needle: str) -> None:
    with pytest.raises(det.DetectorConfigError) as caught:
        det.parse_custom_detectors(yaml_text)
    assert needle.lower() in str(caught.value).lower()


def test_custom_detector_inputs_validate() -> None:
    from takefork.core.models import CustomDetectorInput

    inputs = [
        CustomDetectorInput(id="confirmation_visible", question="Is it visible?", threshold=0.85)
    ]
    pack = det.merged_pack(inputs, "Join the waitlist", "Confirmation")
    assert pack[-1].id == "confirmation_visible" and not pack[-1].builtin
    with pytest.raises(det.DetectorConfigError):
        det.custom_inputs_to_detectors(
            [CustomDetectorInput(id="error", question="Override?")]
        )
    with pytest.raises(det.DetectorConfigError):
        det.custom_inputs_to_detectors(
            [
                CustomDetectorInput(id="custom", question="One?"),
                CustomDetectorInput(id="custom", question="Two?"),
            ]
        )


def test_oversized_detector_file_rejected(tmp_path: Path) -> None:
    big = tmp_path / "big.yaml"
    big.write_text("version: 1\ndetectors: {}\n" + "#" * (det.MAX_DETECTOR_FILE_BYTES + 10))
    with pytest.raises(det.DetectorConfigError, match="larger"):
        det.load_custom_detectors(big)


def test_paths_honor_environment_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "data"
    sample = tmp_path / "sample"
    sample.mkdir()
    monkeypatch.setenv("TAKEFORK_DATA_DIR", str(target))
    monkeypatch.setenv("TAKEFORK_SAMPLE_DIR", str(sample))
    assert data_dir() == target.resolve()
    assert sample_data_dir() == sample.resolve()
    assert bundled_dir("definitely-not-here").name == "definitely-not-here"
