"""Deterministic fixture checks for the canonical TakeFork sample.

Covers the inputs owned by the fixture package:
  - examples/sample/recording.mp4 (H.264 yuv420p, 1280x800, 30 fps CFR,
    36.000 s, silent, faststart) and its content-based trim provenance
  - examples/sample/manifest.json (exact portable manifest)
  - examples/sample/sample_meta.json (hand-labeled UI metadata)
  - examples/sample/fixture_observations.json + generator
  - examples/sample/posters/*.jpg
  - examples/sample/capture.json (hash, probe, events, frame checks)
  - examples/mock-waitlist/ static app and reproducible capture scripts

No demo/evidence exports are rendered by this package; the tests assert none
sit in the fixture inputs. No network or git access is used.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from takefork.core.detectors import BUILTIN_DETECTOR_IDS
from takefork.core.models import Observation, Origin, PortableManifest

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "examples" / "sample"
MOCK_APP = ROOT / "examples" / "mock-waitlist"
POSTERS = SAMPLE / "posters"

EXPECTED_MANIFEST: dict[str, Any] = {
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
        {"file": "evidence/attempt-a.mp4", "source": "a", "range_ms": [3000, 13000]},
    ],
}

EXPECTED_QUESTIONS = (
    "task_start",
    "action",
    "waiting",
    "error",
    "success",
    "reset",
    "clear",
)
EXPECTED_PTS = tuple(range(0, 36000, 1000))

POSTER_SPECS = {
    "posters/capture-initial.jpg": {"pts_ms": 1000, "frame": 30},
    "posters/capture-a-failed.jpg": {"pts_ms": 10000, "frame": 300},
    "posters/capture-b-worked.jpg": {"pts_ms": 28000, "frame": 840},
}

ALLOWED_SAMPLE_FILES = {
    "README.md",
    "capture.json",
    "fixture_observations.json",
    "generate_fixture_observations.py",
    "manifest.json",
    "recording.mp4",
    "sample_meta.json",
    "posters/capture-a-failed.jpg",
    "posters/capture-b-worked.jpg",
    "posters/capture-initial.jpg",
}


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def run_tool(cmd: list[str]) -> str:
    proc = subprocess.run(cmd, check=False, text=True, capture_output=True)
    assert proc.returncode == 0, f"{cmd[0]} failed: {proc.stderr[-400:]}"
    return proc.stdout


def ffprobe_json(path: Path, extra: list[str]) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    assert ffprobe, "ffprobe must be on PATH for fixture media checks"
    out = run_tool([ffprobe, "-v", "error", "-print_format", "json", *extra, str(path)])
    return json.loads(out)


def top_level_boxes(path: Path) -> list[tuple[str, int, int]]:
    boxes: list[tuple[str, int, int]] = []
    total = path.stat().st_size
    with path.open("rb") as handle:
        offset = 0
        while offset + 8 <= total:
            handle.seek(offset)
            header = handle.read(8)
            size = int.from_bytes(header[:4], "big")
            box_type = header[4:8].decode("latin1")
            header_len = 8
            if size == 1:
                size = int.from_bytes(handle.read(8), "big")
                header_len = 16
            elif size == 0:
                size = total - offset
            assert size >= header_len
            boxes.append((box_type, offset, size))
            offset += size
    return boxes


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    return load_json(SAMPLE / "manifest.json")


@pytest.fixture(scope="module")
def capture() -> dict[str, Any]:
    return load_json(SAMPLE / "capture.json")


@pytest.fixture(scope="module")
def meta() -> dict[str, Any]:
    return load_json(SAMPLE / "sample_meta.json")


@pytest.fixture(scope="module")
def fixture_doc() -> dict[str, Any]:
    return load_json(SAMPLE / "fixture_observations.json")


@pytest.fixture(scope="module")
def score_map(fixture_doc: dict[str, Any]) -> dict[str, dict[int, float]]:
    scores: dict[str, dict[int, float]] = {}
    for item in fixture_doc["observations"]:
        scores.setdefault(item["question_id"], {})[item["pts_ms"]] = item["probability"]
    return scores


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------


def test_manifest_is_exact_canonical_portable_manifest(manifest: dict[str, Any]) -> None:
    assert manifest == EXPECTED_MANIFEST
    assert set(manifest) == {
        "schema_version",
        "origin",
        "duration_ms",
        "attempts",
        "pair",
        "outputs",
    }
    model = PortableManifest.model_validate(manifest)
    assert model.model_dump(mode="json") == EXPECTED_MANIFEST
    assert model.origin is Origin.SAMPLE_HAND_LABELED
    assert model.duration_ms == 36000
    assert model.pair is not None
    assert model.pair.model_dump(mode="json") == {"left": "a", "right": "b", "offset_ms": 2000}

    attempts = {attempt.id: attempt for attempt in model.attempts}
    assert set(attempts) == {"a", "b"}
    for attempt in model.attempts:
        assert set(attempt.model_dump(mode="json")) == {
            "id",
            "start_ms",
            "end_ms",
            "anchor_ms",
            "outcome_ms",
            "outcome",
        }
        assert (
            attempt.start_ms
            < (attempt.anchor_ms or 0)
            <= (attempt.outcome_ms or 0)
            < attempt.end_ms
        )

    # Shared offset semantics: at +2000 ms left is at 10000 (error) and right at 28000 (success).
    left = attempts[model.pair.left]
    right = attempts[model.pair.right]
    assert (left.anchor_ms or 0) + model.pair.offset_ms == left.outcome_ms == 10000
    assert (right.anchor_ms or 0) + model.pair.offset_ms == right.outcome_ms == 28000
    assert left.outcome.value == "error"
    assert right.outcome.value == "success"

    outputs = [output.model_dump(mode="json") for output in model.outputs]
    assert outputs == EXPECTED_MANIFEST["outputs"]
    assert all(set(item) == {"file", "source", "range_ms"} for item in outputs)
    demo, evidence = model.outputs
    assert demo.source == "b" and demo.range_ms == [18000, 32000]
    assert evidence.source == "a" and evidence.range_ms == [3000, 13000]
    # Evidence window follows the failure rule: anchor - 5 s .. outcome + 3 s.
    assert evidence.range_ms[0] == (left.anchor_ms or 0) - 5000
    assert evidence.range_ms[1] == (left.outcome_ms or 0) + 3000


# ---------------------------------------------------------------------------
# Hand-labeled UI metadata
# ---------------------------------------------------------------------------


def test_sample_meta_is_hand_labeled_and_consistent(
    manifest: dict[str, Any], meta: dict[str, Any]
) -> None:
    assert set(meta) == {
        "schema_version",
        "origin",
        "project_title",
        "task",
        "success_cue",
        "pair",
        "attempts",
    }
    assert meta["schema_version"] == 1
    assert meta["origin"] == "sample_hand_labeled"
    assert meta["project_title"] == "Staged waitlist retry"
    assert meta["task"] == "Join the waitlist"
    assert meta["success_cue"] == "A confirmation says I joined"

    pair = meta["pair"]
    assert set(pair) == {
        "id",
        "left",
        "right",
        "offset_ms",
        "caption_left",
        "caption_right",
        "match_similarity",
        "match_evidence",
        "confirmed",
    }
    assert pair["id"] == "pair-a-b"
    assert pair["left"] == "a" and pair["right"] == "b"
    assert pair["offset_ms"] == 2000
    assert pair["caption_left"] == "Couldn't join"
    assert pair["caption_right"] == "You're on the list."
    assert isinstance(pair["match_similarity"], (int, float))
    assert math.isfinite(pair["match_similarity"]) and 0.0 <= pair["match_similarity"] <= 1.0
    assert pair["match_similarity"] == pytest.approx(0.96)
    assert pair["confirmed"] is True
    assert isinstance(pair["match_evidence"], list) and len(pair["match_evidence"]) >= 2
    assert all(isinstance(item, str) and item.strip() for item in pair["match_evidence"])
    assert any("hand-labeled" in item.lower() for item in pair["match_evidence"])
    # Pair metadata must agree with the portable manifest pair.
    manifest_pair = manifest["pair"]
    assert pair["left"] == manifest_pair["left"]
    assert pair["right"] == manifest_pair["right"]
    assert pair["offset_ms"] == manifest_pair["offset_ms"]

    attempts = meta["attempts"]
    assert set(attempts) == {"a", "b"}
    for entry in attempts.values():
        assert set(entry) == {"evidence_label", "explanation", "uncertainty"}
        assert all(isinstance(value, str) and value.strip() for value in entry.values())
    assert "Couldn't join" in attempts["a"]["evidence_label"]
    assert "You're on the list." in attempts["b"]["evidence_label"]
    assert "no model" in json.dumps(meta).lower() or "hand-labeled" in json.dumps(meta).lower()


# ---------------------------------------------------------------------------
# Fixture observations
# ---------------------------------------------------------------------------


def test_fixture_observations_validate_and_match_generator(
    fixture_doc: dict[str, Any],
) -> None:
    assert set(fixture_doc) == {"schema_version", "origin", "run_id", "notes", "observations"}
    assert fixture_doc["schema_version"] == 1
    assert fixture_doc["origin"] == "sample_hand_labeled"
    assert fixture_doc["run_id"] == "sample-fixture"
    assert (
        fixture_doc["notes"]
        == "Hand-labeled fixture scores for offline replay; no model was called."
    )
    observations = fixture_doc["observations"]
    assert isinstance(observations, list) and len(observations) == 252

    seen_ids: set[str] = set()
    seen_pairs: set[tuple[str, int]] = set()
    for item in observations:
        assert set(item) == {
            "id",
            "run_id",
            "pts_ms",
            "question_id",
            "probability",
            "confidence",
            "origin",
        }
        assert re.fullmatch(r"obs-\d{4}", item["id"])
        assert item["run_id"] == "sample-fixture"
        assert item["origin"] == "sample_hand_labeled"
        assert item["question_id"] in BUILTIN_DETECTOR_IDS
        assert isinstance(item["pts_ms"], int) and item["pts_ms"] >= 0
        for field in ("probability", "confidence"):
            value = item[field]
            assert isinstance(value, (int, float)) and not isinstance(value, bool)
            assert math.isfinite(value) and 0.0 <= value <= 1.0
        parsed = Observation.model_validate(item)
        assert parsed.origin is Origin.SAMPLE_HAND_LABELED
        assert parsed.run_id == "sample-fixture"
        assert parsed.request_id is None and parsed.error is None
        assert parsed.frame_hash is None and parsed.question_hash is None
        seen_ids.add(item["id"])
        key = (item["question_id"], item["pts_ms"])
        assert key not in seen_pairs, f"duplicate observation for {key}"
        seen_pairs.add(key)

    assert seen_ids == {f"obs-{i:04d}" for i in range(1, 253)}
    expected_pairs = {(q, pts) for q in EXPECTED_QUESTIONS for pts in EXPECTED_PTS}
    assert seen_pairs == expected_pairs
    assert set(EXPECTED_QUESTIONS) == set(BUILTIN_DETECTOR_IDS)

    # Stable deterministic order: PTS ascending, built-in question order within a PTS.
    order = {q: i for i, q in enumerate(EXPECTED_QUESTIONS)}
    keys = [(item["pts_ms"], order[item["question_id"]]) for item in observations]
    assert keys == sorted(keys)

    # On-disk JSON must equal a fresh deterministic build from the auditable generator.
    generator_path = SAMPLE / "generate_fixture_observations.py"
    source = generator_path.read_text(encoding="utf-8")
    namespace: dict[str, Any] = {
        "__name__": "sample_generator_under_test",
        "__file__": str(generator_path),
    }
    exec(compile(source, str(generator_path), "exec"), namespace)
    rebuilt = json.loads(namespace["render_json"](namespace["build_document"]()))
    assert rebuilt == fixture_doc


def test_fixture_key_scores_support_canonical_attempts(
    score_map: dict[str, dict[int, float]],
) -> None:
    assert set(score_map) == set(EXPECTED_QUESTIONS)
    for question in EXPECTED_QUESTIONS:
        assert tuple(sorted(score_map[question])) == EXPECTED_PTS

    error = score_map["error"]
    success = score_map["success"]
    action = score_map["action"]
    reset = score_map["reset"]
    waiting = score_map["waiting"]
    task_start = score_map["task_start"]
    clear = score_map["clear"]

    # Error confirmed at two distinct PTS in a 1.5 s window, strongly >= 0.95.
    assert error[10000] >= 0.95 and error[11000] >= 0.95
    assert error[11000] - error[10000] <= 1500
    assert error[9000] <= 0.20
    assert error[14000] <= 0.20
    assert all(error[pts] <= 0.20 for pts in EXPECTED_PTS if pts < 10000 or pts >= 14000)

    # Success confirmed at two distinct PTS, strongly >= 0.95, after the pending state.
    assert success[28000] >= 0.95 and success[29000] >= 0.95
    assert success[29000] - success[28000] <= 1500
    assert all(success[pts] <= 0.20 for pts in EXPECTED_PTS if pts < 28000)
    assert success[35000] >= 0.80  # confirmation remains visible through the excluded tail

    # Action pulses ONLY at the two anchors; hovering is a low hard negative.
    assert action[8000] >= 0.95 and action[26000] >= 0.95
    assert all(action[pts] <= 0.20 for pts in EXPECTED_PTS if pts not in {8000, 26000})
    assert action[7000] <= 0.20 and action[25000] <= 0.20  # hover on the button
    assert action[9000] <= 0.20 and action[27000] <= 0.20  # pending is not a second action
    assert action[13000] <= 0.20  # clicking the reset control is not the task action

    # Reset confirmed across 14000-17000 ms; clean no elsewhere.
    assert all(reset[pts] >= 0.80 for pts in (14000, 15000, 16000, 17000))
    assert all(reset[pts] <= 0.20 for pts in EXPECTED_PTS if not 14000 <= pts <= 17000)
    assert reset[13000] <= 0.20 and reset[18000] <= 0.20

    # Waiting relates to the action only around 9000 and 27000 ms. At the exact
    # click frames (8000/26000) the pressed button is visible but the pending view
    # arrives ~70 ms later, so the sampled frame is a clean low (0.18).
    assert waiting[9000] >= 0.80 and waiting[27000] >= 0.80
    assert waiting[8000] == 0.18 and waiting[26000] == 0.18
    assert all(waiting[pts] <= 0.20 for pts in EXPECTED_PTS if pts not in {9000, 27000})
    # The click-frame task_start judgment is deliberately uncertain (transition).
    assert 0.20 < task_start[8000] < 0.80 and 0.20 < task_start[26000] < 0.80

    # Initial actionable form visible during both form-entry phases.
    for pts in (0, 1000, 3000, 5000, 7000, 14000, 15000, 17000, 18000, 19000, 22000, 25000):
        assert task_start[pts] >= 0.80, f"task_start should be high at {pts}"
    for pts in (9000, 10000, 11000, 13000, 27000, 28000, 30000, 35000):
        assert task_start[pts] <= 0.20, f"task_start should be low at {pts}"

    # Clear is readable throughout and especially high at outcomes.
    assert all(clear[pts] >= 0.80 for pts in EXPECTED_PTS)
    assert clear[10000] >= 0.95 and clear[28000] >= 0.95
    assert min(clear.values()) >= 0.90

    # Hard negatives for error/success are low: accents, pending states, filled forms.
    assert all(error[pts] <= 0.20 for pts in (0, 1000, 2000, 5000, 8000, 9000, 20000, 25000, 28000))
    assert all(success[pts] <= 0.20 for pts in (0, 5000, 7000, 8000, 9000, 25000, 26000, 27000))


# ---------------------------------------------------------------------------
# Recording probe, hash, and capture provenance
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_recording_mp4_probe_and_sha256(capture: dict[str, Any]) -> None:
    recording = SAMPLE / "recording.mp4"
    assert recording.is_file()
    size = recording.stat().st_size
    assert 100_000 < size < 8 * 1024 * 1024, f"unexpected recording size {size}"

    digest = sha256_file(recording)
    assert capture["source"] == "recording.mp4"
    assert capture["source_sha256"] == digest
    assert capture["provenance"] == "original staged footage; no third-party footage or logos"
    assert capture["schema_version"] == 1
    assert capture["capture_date"] == "2026-12-16"

    probe = ffprobe_json(recording, ["-count_frames", "-show_format", "-show_streams"])
    streams = probe["streams"]
    fmt = probe["format"]
    video_streams = [s for s in streams if s["codec_type"] == "video"]
    audio_streams = [s for s in streams if s["codec_type"] == "audio"]
    assert len(video_streams) == 1
    assert audio_streams == [], "canonical recording must be silent (no audio stream)"
    video = video_streams[0]

    assert fmt["format_name"] and "mp4" in fmt["format_name"]
    assert float(fmt["duration"]) == pytest.approx(36.0, abs=0.0005)
    assert round(float(fmt["duration"]) * 1000) == 36000
    assert video["codec_name"] == "h264"
    assert video["width"] == 1280 and video["height"] == 800
    assert video["pix_fmt"] == "yuv420p"
    assert video["avg_frame_rate"] == "30/1"
    assert video["r_frame_rate"] == "30/1"
    assert int(video["nb_read_frames"]) == 1080
    assert int(fmt["size"]) == size

    # Faststart: ftyp first, moov before mdat.
    boxes = top_level_boxes(recording)
    types = [box[0] for box in boxes]
    assert types[0] == "ftyp"
    assert "moov" in types and "mdat" in types
    assert types.index("moov") < types.index("mdat")

    # CFR 30 fps frame timestamps: 1080 frames, 0.000 .. 35.9667, 33.333 ms spacing.
    ffprobe = shutil.which("ffprobe")
    assert ffprobe
    pts_out = run_tool(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "frame=pts_time",
            "-of",
            "csv=p=0",
            str(recording),
        ]
    )
    pts = [float(line.strip().rstrip(",")) for line in pts_out.splitlines() if line.strip()]
    assert len(pts) == 1080
    assert pts[0] == pytest.approx(0.0, abs=1e-6)
    assert pts[-1] == pytest.approx(1079 / 30, abs=5e-4)
    diffs = [pts[i] - pts[i - 1] for i in range(1, len(pts))]
    assert all(d == pytest.approx(1 / 30, abs=5e-4) for d in diffs)

    # capture.json probe facts agree with the measured file.
    facts = capture["probe"]
    assert facts["sha256"] == digest
    assert facts["duration_ms"] == 36000
    assert facts["width"] == 1280 and facts["height"] == 800
    assert facts["fps"] == 30.0
    assert facts["frame_count"] == 1080
    assert facts["video_codec"] == "h264" and facts["pix_fmt"] == "yuv420p"
    assert facts["audio_streams"] == 0 and facts["has_audio"] is False
    assert facts["faststart"] is True and facts["moov_before_mdat"] is True
    assert facts["size_bytes"] == size
    assert facts["cfr"]["ok"] is True
    assert facts["cfr"]["first_pts_ms"] == 0 and facts["cfr"]["last_pts_ms"] == 35967
    assert capture["fixture"] == {
        "duration_ms": 36000,
        "width": 1280,
        "height": 800,
        "fps": 30,
        "frame_count": 1080,
        "video_codec": "h264",
        "pix_fmt": "yuv420p",
        "audio_streams": 0,
        "silent": True,
    }


def test_capture_events_trim_and_frame_checks(capture: dict[str, Any]) -> None:
    trim = capture["trim_alignment"]
    assert trim["raw_fps"] == 25.0
    assert trim["raw_duration_ms"] == 37480
    assert trim["raw_frame_count"] == 937
    assert trim["anchor_frame_index"] == 19
    assert trim["t0_raw_pts_ms"] == 760
    assert trim["pre_anchor_yavg_max"] <= 100.0
    assert trim["post_anchor_yavg_min"] >= 150.0
    assert trim["remaining_raw_ms_after_anchor"] >= 36000
    assert trim["trimmed_duration_ms"] == 36000
    assert trim["trim_start_ms_in_raw"] == 760
    assert "slate" in trim["method"].lower() and "yavg" in trim["method"].lower()

    assert capture["captured_at"] and capture["generated_at"]
    tools = capture["tools"]
    assert tools["capture"]["playwright_core"]
    assert tools["capture"]["browser_version"]
    assert tools["capture"]["node"].startswith("v")
    assert tools["ffmpeg"] and tools["ffprobe"] and tools["python"]
    env = capture["capture_environment"]
    assert env["external_requests"] == []
    assert env["page_errors"] == []
    assert env["console_errors"] == []
    assert env["network_used"] is False
    assert {req["url"] for req in env["server_requests"]} >= {
        "/index.html?capture=1",
        "/styles.css",
        "/app.js",
    }

    timings = capture["actual_event_timings_ms"]
    assert timings["stage_begin"] is not None and timings["stage_begin"] < 50
    assert 7800 <= timings["a_join_clicked"] <= 8400
    assert timings["a_join_mouse_down"] < timings["a_join_clicked"]
    assert 8800 <= timings["a_error_shown"] <= 9800
    assert 13000 <= timings["reset_clicked"] <= 14200
    assert 25800 <= timings["b_join_clicked"] <= 26400
    assert 26800 <= timings["b_success_shown"] <= 27800
    assert timings["a_typing_start"] < timings["a_typing_end"] < timings["a_join_clicked"]
    assert timings["b_typing_start"] < timings["b_typing_end"] < timings["b_join_clicked"]
    # Spinner duration is 1060 ms in app.js.
    assert timings["a_error_shown"] - timings["a_join_clicked"] == pytest.approx(1060, abs=60)
    assert timings["b_success_shown"] - timings["b_join_clicked"] == pytest.approx(1060, abs=60)

    events = capture["events"]
    assert len(events) >= 15
    names = [event["name"] for event in events]
    assert names.count("join_clicked") == 2
    for expected in (
        "stage_begin",
        "error_shown",
        "reset_clicked",
        "success_shown",
        "timeline_end",
    ):
        assert expected in names
    times = [event["timeline_ms"] for event in events]
    assert times == sorted(times)

    checks = capture["frame_checks"]
    assert checks["error"]["onset_ms"] < 10000
    assert checks["error"]["last_visible_ms"] < 14000
    assert checks["success"]["onset_ms"] < 28000
    assert checks["error"]["lead_before_10000_ms"] >= 500
    assert checks["success"]["lead_before_28000_ms"] >= 500
    assert checks["checks"] and all(checks["checks"].values())
    assert checks["checks"]["error_visible_at_10000"] is True
    assert checks["checks"]["success_visible_at_28000"] is True
    assert checks["checks"]["error_not_visible_at_9000"] is True
    assert checks["checks"]["success_not_visible_at_27000"] is True
    assert checks["error"]["px_at_10000"] >= checks["threshold_px"]
    assert checks["success"]["px_at_28000"] >= checks["threshold_px"]
    samples = checks["samples_at_ms"]
    assert (
        samples["10000"]["error_visible"] is True and samples["10000"]["success_visible"] is False
    )
    assert (
        samples["28000"]["success_visible"] is True and samples["28000"]["error_visible"] is False
    )
    assert samples["9000"]["error_visible"] is False and samples["9000"]["success_visible"] is False
    assert (
        samples["27000"]["error_visible"] is False and samples["27000"]["success_visible"] is False
    )
    assert samples["14000"]["error_visible"] is False


# ---------------------------------------------------------------------------
# Posters
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_posters_exist_and_match_capture(capture: dict[str, Any]) -> None:
    entries = {entry["file"]: entry for entry in capture["posters"]}
    assert set(entries) == set(POSTER_SPECS)
    for rel, spec in POSTER_SPECS.items():
        path = SAMPLE / rel
        assert path.is_file(), f"missing poster {rel}"
        raw = path.read_bytes()
        assert len(raw) >= 20_000, f"poster {rel} suspiciously small ({len(raw)} bytes)"
        assert raw.startswith(b"\xff\xd8\xff") and raw.endswith(b"\xff\xd9"), f"{rel} is not a JPEG"
        probe = ffprobe_json(path, ["-select_streams", "v:0", "-show_streams"])
        stream = probe["streams"][0]
        assert stream["codec_name"] == "mjpeg"
        assert stream["width"] == 1280 and stream["height"] == 800
        entry = entries[rel]
        assert entry["pts_ms"] == spec["pts_ms"]
        assert entry["source_frame"] == spec["frame"]
        assert entry["width"] == 1280 and entry["height"] == 800
        assert entry["size_bytes"] == len(raw)
        assert entry["sha256"] == sha256_file(path)


# ---------------------------------------------------------------------------
# Fixture hygiene and reproducible app/capture assets
# ---------------------------------------------------------------------------


def test_no_demo_or_evidence_exports_in_fixture_inputs(manifest: dict[str, Any]) -> None:
    assert not (SAMPLE / "demo.mp4").exists()
    assert not (SAMPLE / "evidence").exists()
    assert not (SAMPLE / ".git").exists()
    # `output/` holds generated reference exports produced by the real CLI
    # (`scripts/build_sample_exports.py`); it is not a fixture input. Keep
    # fixture inputs at the sample root free of exports.
    files = sorted(
        str(path.relative_to(SAMPLE)).replace("\\", "/")
        for path in SAMPLE.rglob("*")
        if path.is_file() and path.relative_to(SAMPLE).parts[0] != "output"
    )
    assert set(files) == ALLOWED_SAMPLE_FILES, (
        f"unexpected fixture files: {set(files) ^ ALLOWED_SAMPLE_FILES}"
    )
    assert not [f for f in files if f.endswith((".webm", ".mkv", ".mov"))]
    # Manifest outputs are destinations for the media engine, never stored inputs.
    for output in manifest["outputs"]:
        assert output["file"] not in files
        assert not (SAMPLE / output["file"]).exists()


def test_mock_app_and_capture_scripts_are_present_and_offline() -> None:
    for name in ("index.html", "styles.css", "app.js", "capture.cjs", "encode_recording.py"):
        assert (MOCK_APP / name).is_file(), f"missing {name}"

    html = (MOCK_APP / "index.html").read_text(encoding="utf-8")
    css = (MOCK_APP / "styles.css").read_text(encoding="utf-8")
    js = (MOCK_APP / "app.js").read_text(encoding="utf-8")

    for exact in (
        "Join the waitlist",
        "Couldn't join. Try again.",
        "You're on the list.",
        "Staged sample",
        "demo@example.test",
    ):
        assert exact in html, f"app HTML missing required text: {exact!r}"
    assert "progress" in html.lower() and "reset" in html.lower()

    # No runtime network dependencies in the static app.
    for asset_name, text in (("index.html", html), ("styles.css", css), ("app.js", js)):
        assert not re.search(r"""(?:src|href)\s*=\s*["']https?://""", text), asset_name
        assert "@import" not in text, asset_name
        assert re.search(r"url\(\s*['\"]?https?://", text) is None, asset_name
        assert "fetch(" not in text and "XMLHttpRequest" not in text, asset_name
        assert "WebSocket" not in text and "sendBeacon" not in text, asset_name
    assert "<form" in html and 'action="http' not in html

    capture_js = (MOCK_APP / "capture.cjs").read_text(encoding="utf-8")
    encode_py = (MOCK_APP / "encode_recording.py").read_text(encoding="utf-8")
    assert "playwright-core" in capture_js and "recordVideo" in capture_js
    assert "127.0.0.1" in capture_js and "demo@example.test" in capture_js
    assert "libx264" in encode_py and "yuv420p" in encode_py and "+faststart" in encode_py
    assert "fixture_observations" not in capture_js
