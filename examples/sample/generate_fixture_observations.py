#!/usr/bin/env python3
"""Generate the deterministic hand-labeled fixture observations for TakeFork.

IMPORTANT PROVENANCE
--------------------
Every score in ``fixture_observations.json`` is a HAND LABEL written against
the staged footage in ``recording.mp4``. No model, provider, network call or
API key was involved. The labels are fixture inputs for offline replay and
deterministic tests; they are never presented as live Gemini output. The
origin is ``sample_hand_labeled`` and the run id is ``sample-fixture``.

This script is the single audit trail for those labels: it emits exactly the
252 observations (36 one-second PTS x 7 built-in questions) in a stable order
and validates each object against ``takefork.core.models.Observation``.

Label definitions (mirroring the built-in pack in ``core/detectors.py``)
-----------------------------------------------------------------------
``task_start``  Is the initial actionable waitlist form visible? High while
                the empty/filling form is the active UI (0-7 s and 14-25 s).
                It drops once submission begins and during error/success.
``action``      Did a visible transition indicate the Join action was
                attempted? High (>= 0.95) ONLY at 8000 ms and 26000 ms, when
                the Join button is pressed with click feedback and the
                pending view follows immediately. Hovering (7 s, 25 s) is a
                hard negative kept at 0.12.
``waiting``     Is a pending indicator related to this action visible? High
                at 9000 ms and 27000 ms (spinner + determinate progress bar,
                "Joining the waitlist..."). Low before and after; at the exact
                click frames (8 s, 26 s) the pressed button is visible but the
                pending view arrives ~70 ms later, so the sampled frame is 0.18.
``error``       Is an explicit failure message visible? High at 10000-13000 ms
                ("Couldn't join. Try again."). Low everywhere else; red brand
                and accent colors are hard negatives kept at 0.01-0.05.
``success``     Is the join visibly confirmed? High from 28000 ms to the end
                ("You're on the list."). Filled inputs, the pending spinner
                and the success-adjacent copy ("invite is ready") before the
                confirmation are hard negatives kept at 0.01-0.02.
``reset``       Does the sequence visibly return to the starting state? High
                at 14000-17000 ms after the "Try again" reset clears the form
                (reset banner + empty field + step 1 active). It is low
                before the reset click (~13.7 s) and at 18000 ms when the
                second attempt is starting anew rather than returning.
``clear``       Is task-relevant UI readable and unobstructed? High (>= 0.90)
                throughout: no toast or window ever covers the form, progress,
                error or success messages. Slightly lower during typing and
                progress transitions.

Timing basis and uncertainty
----------------------------
Samples are taken at 1000 ms spacing from 0 to 35000 ms. Measured in the
final video, the error panel is on screen from 9233 ms to 13767 ms and the
success panel from 27233 ms to the end, so the 10000/11000 ms and 28000/29000
ms samples sit well inside stable states. Boundary seconds (8 s and 26 s) are
annotated as uncertain where the screen is mid-transition; those probabilities
sit between the 0.20/0.80 evidence thresholds on purpose. Confidence values
express the labeler's certainty in each hand label, not a model score.

Regenerate from the repository root:
    .venv/bin/python examples/sample/generate_fixture_observations.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_ROOT / "src"
if SRC_DIR.is_dir() and str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

OUTPUT_PATH = Path(__file__).resolve().parent / "fixture_observations.json"

SCHEMA_VERSION = 1
ORIGIN = "sample_hand_labeled"
RUN_ID = "sample-fixture"
NOTES = "Hand-labeled fixture scores for offline replay; no model was called."

QUESTIONS: tuple[str, ...] = (
    "task_start",
    "action",
    "waiting",
    "error",
    "success",
    "reset",
    "clear",
)
PTS_GRID_MS: tuple[int, ...] = tuple(range(0, 36000, 1000))

# Hand labels, one row per sampled PTS:
#   (pts_ms, task_start, action, waiting, error, success, reset, clear)
LABEL_TABLE: tuple[tuple[int, float, float, float, float, float, float, float], ...] = (
    # --- Attempt A: waitlist form entry (0-7 s) -----------------------------
    (0, 0.97, 0.03, 0.02, 0.01, 0.01, 0.02, 0.96),
    (1000, 0.97, 0.03, 0.02, 0.01, 0.01, 0.02, 0.96),
    (2000, 0.95, 0.04, 0.02, 0.01, 0.01, 0.02, 0.95),
    (3000, 0.94, 0.04, 0.02, 0.01, 0.01, 0.02, 0.95),
    (4000, 0.94, 0.04, 0.02, 0.01, 0.01, 0.02, 0.95),
    (5000, 0.96, 0.05, 0.02, 0.01, 0.01, 0.02, 0.96),
    (6000, 0.96, 0.06, 0.02, 0.01, 0.01, 0.02, 0.96),
    (7000, 0.95, 0.12, 0.02, 0.05, 0.01, 0.02, 0.96),
    # --- Attempt A: Join click + progress (8-9 s) ---------------------------
    (8000, 0.35, 0.96, 0.18, 0.02, 0.01, 0.02, 0.90),
    (9000, 0.05, 0.04, 0.96, 0.02, 0.02, 0.02, 0.92),
    # --- Attempt A: error visible (10-13 s) ---------------------------------
    (10000, 0.04, 0.02, 0.03, 0.98, 0.01, 0.02, 0.97),
    (11000, 0.04, 0.02, 0.03, 0.97, 0.01, 0.03, 0.97),
    (12000, 0.04, 0.02, 0.02, 0.96, 0.01, 0.04, 0.96),
    (13000, 0.04, 0.05, 0.02, 0.96, 0.01, 0.08, 0.96),
    # --- Reset and pause (14-17 s) ------------------------------------------
    (14000, 0.97, 0.03, 0.02, 0.02, 0.01, 0.95, 0.96),
    (15000, 0.97, 0.03, 0.02, 0.02, 0.01, 0.96, 0.96),
    (16000, 0.96, 0.03, 0.02, 0.02, 0.01, 0.95, 0.96),
    (17000, 0.96, 0.04, 0.02, 0.02, 0.01, 0.92, 0.96),
    # --- Attempt B: same form, same task (18-25 s) --------------------------
    (18000, 0.96, 0.06, 0.02, 0.01, 0.01, 0.15, 0.95),
    (19000, 0.94, 0.04, 0.02, 0.01, 0.01, 0.03, 0.95),
    (20000, 0.93, 0.04, 0.02, 0.01, 0.01, 0.03, 0.95),
    (21000, 0.95, 0.05, 0.02, 0.01, 0.01, 0.03, 0.96),
    (22000, 0.96, 0.05, 0.02, 0.01, 0.01, 0.03, 0.96),
    (23000, 0.96, 0.07, 0.02, 0.01, 0.01, 0.03, 0.96),
    (24000, 0.96, 0.10, 0.02, 0.01, 0.01, 0.03, 0.96),
    (25000, 0.95, 0.12, 0.02, 0.05, 0.01, 0.03, 0.96),
    # --- Attempt B: Join click + progress (26-27 s) -------------------------
    (26000, 0.35, 0.96, 0.18, 0.02, 0.02, 0.02, 0.90),
    (27000, 0.05, 0.04, 0.96, 0.02, 0.02, 0.02, 0.92),
    # --- Attempt B: success visible (28-31 s) -------------------------------
    (28000, 0.02, 0.02, 0.03, 0.01, 0.98, 0.02, 0.98),
    (29000, 0.02, 0.02, 0.03, 0.01, 0.97, 0.02, 0.97),
    (30000, 0.02, 0.03, 0.02, 0.01, 0.97, 0.02, 0.97),
    (31000, 0.02, 0.03, 0.02, 0.01, 0.96, 0.02, 0.96),
    # --- Unrelated movement + idle tail (32-35 s) ---------------------------
    (32000, 0.02, 0.04, 0.02, 0.01, 0.94, 0.02, 0.94),
    (33000, 0.02, 0.05, 0.02, 0.01, 0.93, 0.02, 0.93),
    (34000, 0.03, 0.06, 0.02, 0.01, 0.93, 0.02, 0.93),
    (35000, 0.03, 0.07, 0.02, 0.01, 0.92, 0.02, 0.92),
)

# Hand-assigned confidence per (pts_ms, question_id); everything else uses
# the base. Lower values mark boundary/transition judgments and hard-negative
# hover frames, never model uncertainty.
CONFIDENCE_BASE = 0.97
CONFIDENCE_OVERRIDES: dict[tuple[int, str], float] = {
    (7000, "action"): 0.88,
    (8000, "task_start"): 0.84,
    (8000, "action"): 0.95,
    (8000, "clear"): 0.93,
    (9000, "clear"): 0.94,
    (10000, "error"): 0.98,
    (11000, "error"): 0.97,
    (13000, "reset"): 0.92,
    (17000, "reset"): 0.93,
    (18000, "task_start"): 0.95,
    (18000, "reset"): 0.86,
    (24000, "action"): 0.90,
    (25000, "action"): 0.88,
    (26000, "task_start"): 0.84,
    (26000, "action"): 0.95,
    (26000, "clear"): 0.93,
    (27000, "clear"): 0.94,
    (28000, "success"): 0.98,
    (29000, "success"): 0.97,
    (32000, "success"): 0.94,
    (32000, "clear"): 0.94,
    (33000, "success"): 0.94,
    (33000, "clear"): 0.94,
    (34000, "success"): 0.94,
    (34000, "clear"): 0.94,
    (35000, "success"): 0.94,
    (35000, "clear"): 0.94,
}


def confidence_for(pts_ms: int, question_id: str) -> float:
    return CONFIDENCE_OVERRIDES.get((pts_ms, question_id), CONFIDENCE_BASE)


def _check_table() -> None:
    if len(LABEL_TABLE) != len(PTS_GRID_MS):
        raise ValueError("LABEL_TABLE must have one row per sampled PTS")
    seen: set[int] = set()
    for row in LABEL_TABLE:
        pts_ms = row[0]
        values = row[1:]
        if pts_ms in seen:
            raise ValueError(f"duplicate PTS {pts_ms}")
        seen.add(pts_ms)
        if len(values) != len(QUESTIONS):
            raise ValueError(f"row {pts_ms} must have {len(QUESTIONS)} scores")
        for value in values:
            if not (0.0 <= float(value) <= 1.0):
                raise ValueError(f"score out of range at {pts_ms}: {value}")
    if tuple(sorted(seen)) != PTS_GRID_MS:
        raise ValueError("LABEL_TABLE PTS must cover the 1 s grid 0..35000 ms")


def build_observations() -> list[dict[str, object]]:
    _check_table()
    rows = sorted(LABEL_TABLE, key=lambda row: row[0])
    observations: list[dict[str, object]] = []
    counter = 1
    for row in rows:
        pts_ms = int(row[0])
        for question_id, probability in zip(QUESTIONS, row[1:], strict=True):
            observations.append(
                {
                    "id": f"obs-{counter:04d}",
                    "run_id": RUN_ID,
                    "pts_ms": pts_ms,
                    "question_id": question_id,
                    "probability": float(probability),
                    "confidence": float(confidence_for(pts_ms, question_id)),
                    "origin": ORIGIN,
                }
            )
            counter += 1
    return observations


def build_document() -> dict[str, object]:
    return {
        "schema_version": SCHEMA_VERSION,
        "origin": ORIGIN,
        "run_id": RUN_ID,
        "notes": NOTES,
        "observations": build_observations(),
    }


def validate_with_contract(document: dict[str, object]) -> int:
    """Validate every observation with the shared Pydantic contract."""
    try:
        from takefork.core.models import Observation, Origin  # type: ignore
    except ImportError as exc:  # pragma: no cover - environment guard
        raise SystemExit(
            "cannot import takefork.core.models; run with .venv/bin/python from the repo"
        ) from exc
    observations = document["observations"]
    assert isinstance(observations, list)
    for item in observations:
        observation = Observation.model_validate(item)
        if observation.origin is not Origin.SAMPLE_HAND_LABELED:
            raise SystemExit(f"unexpected origin in {item!r}")
    return len(observations)


def render_json(document: dict[str, object]) -> str:
    return json.dumps(document, indent=2, ensure_ascii=False) + "\n"


def main() -> int:
    document = build_document()
    count = validate_with_contract(document)
    OUTPUT_PATH.write_text(render_json(document), encoding="utf-8")
    print(
        f"wrote {OUTPUT_PATH} ({count} observations, {len(QUESTIONS)} questions x {len(PTS_GRID_MS)} PTS)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
