"""Versioned outcome, segmentation, pairing and ranking policy (PRD §4.4).

Every default in this module is a *versioned hypothesis*, not a fact about a
particular video. Change constants together with ``OutcomePolicy.version`` and
record the reason in ``docs/decisions.md``. The policy object can be passed to
core functions; the module-level ``DEFAULT_POLICY`` is the v1 default.

Key defaults
------------
* Evidence: yes at ``probability >= 0.80``, no at ``probability <= 0.20``,
  anything between is uncertain. ``None`` / errors / non-finite values are
  unknown (never coerced to zero).
* Confirmation: two agreeing samples at distinct PTS within 1.5 s, or one
  strong sample (``>= 0.95``) plus a distinct agreeing higher-density sample
  or user confirmation. Duplicate samples at the same PTS count once.
  Persistent outcomes must be confirmed at a separate later PTS.
* Failure evidence: ``[max(start, anchor - 5s), min(end, outcome + 3s))``,
  clamped to included spans and never overlapping another attempt.
* Success hold: preserve setup -> action -> outcome through a readable hold
  of 2-4 s (target 4 s when available).
* Ranking: ``0.55*success + 0.30*clear + 0.15*(1-idle_fraction)`` over
  complete, unambiguous successes only. Scores rank candidates only.
* Pairing: same task tag, both anchors, pre-action similarity >= 0.85 across
  at least two matched frames, lead >= 0.10 over the next candidate (or an
  explicit model/hand-label match), and no conflicting context.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from takefork.core.models import DEFAULT_POLICY_VERSION

POLICY_VERSION = DEFAULT_POLICY_VERSION

# --- Evidence thresholds -----------------------------------------------------
YES_THRESHOLD = 0.80
NO_THRESHOLD = 0.20
STRONG_THRESHOLD = 0.95

# --- Confirmation ------------------------------------------------------------
CONFIRM_WINDOW_MS = 1500
#: Maximum gap over which agreeing samples at distinct PTS are treated as the
#: same persistent observation (with no explicit ``no`` sample between them).
PERSIST_CONFIRM_MS = 3000
MIN_AGREEING_SAMPLES = 2

# --- Segmentation / context --------------------------------------------------
FAILURE_PRE_CONTEXT_MS = 5000
FAILURE_POST_CONTEXT_MS = 3000
SUCCESS_HOLD_MIN_MS = 2000
SUCCESS_HOLD_TARGET_MS = 4000
#: Small tolerance used when comparing timestamps for boundary handling.
BOUNDARY_EPS_MS = 1

# --- Ranking weights ---------------------------------------------------------
WEIGHT_SUCCESS = 0.55
WEIGHT_CLEAR = 0.30
WEIGHT_ACTIVE = 0.15

#: Half-width of the local activity window used when estimating idle time
#: from stored observations (when no explicit activity ranges are supplied).
IDLE_ACTIVITY_WINDOW_MS = 500
#: Detector probability at/above which an observation counts as meaningful
#: activity for the deterministic idle-fraction estimate.
IDLE_ACTIVITY_THRESHOLD = 0.50

# --- Pairing -----------------------------------------------------------------
PAIR_MIN_SIMILARITY = 0.85
PAIR_MIN_MATCHED_FRAMES = 2
PAIR_MIN_LEAD = 0.10


class EvidenceLabel(StrEnum):
    """Three-valued (plus unknown) interpretation of a single probability."""

    YES = "yes"
    NO = "no"
    UNCERTAIN = "uncertain"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class OutcomePolicy:
    """A complete, hashable policy configuration.

    Only the fields that affect deterministic core behaviour live here so a
    run manifest can serialize the policy without hidden globals.
    """

    version: str = POLICY_VERSION
    yes_threshold: float = YES_THRESHOLD
    no_threshold: float = NO_THRESHOLD
    strong_threshold: float = STRONG_THRESHOLD
    confirm_window_ms: int = CONFIRM_WINDOW_MS
    persist_confirm_ms: int = PERSIST_CONFIRM_MS
    min_agreeing_samples: int = MIN_AGREEING_SAMPLES
    failure_pre_context_ms: int = FAILURE_PRE_CONTEXT_MS
    failure_post_context_ms: int = FAILURE_POST_CONTEXT_MS
    success_hold_min_ms: int = SUCCESS_HOLD_MIN_MS
    success_hold_target_ms: int = SUCCESS_HOLD_TARGET_MS
    weight_success: float = WEIGHT_SUCCESS
    weight_clear: float = WEIGHT_CLEAR
    weight_active: float = WEIGHT_ACTIVE
    idle_activity_window_ms: int = IDLE_ACTIVITY_WINDOW_MS
    idle_activity_threshold: float = IDLE_ACTIVITY_THRESHOLD
    pair_min_similarity: float = PAIR_MIN_SIMILARITY
    pair_min_matched_frames: int = PAIR_MIN_MATCHED_FRAMES
    pair_min_lead: float = PAIR_MIN_LEAD

    def validate(self) -> None:
        if not (0.0 <= self.no_threshold < self.yes_threshold <= 1.0):
            raise ValueError("policy requires 0 <= no_threshold < yes_threshold <= 1")
        if not (self.strong_threshold >= self.yes_threshold):
            raise ValueError("strong_threshold must be >= yes_threshold")
        if self.min_agreeing_samples < 2:
            raise ValueError("confirmation requires at least two distinct samples")
        total_weight = self.weight_success + self.weight_clear + self.weight_active
        if abs(total_weight - 1.0) > 1e-9:
            raise ValueError("ranking weights must sum to 1.0")

    # -- evidence helpers -------------------------------------------------
    def evidence_label(self, probability: float | None) -> EvidenceLabel:
        """Classify one probability as yes/no/uncertain/unknown."""
        if probability is None:
            return EvidenceLabel.UNKNOWN
        try:
            value = float(probability)
        except (TypeError, ValueError):
            return EvidenceLabel.UNKNOWN
        if not math.isfinite(value) or value < 0.0 or value > 1.0:
            return EvidenceLabel.UNKNOWN
        if value >= self.yes_threshold:
            return EvidenceLabel.YES
        if value <= self.no_threshold:
            return EvidenceLabel.NO
        return EvidenceLabel.UNCERTAIN

    def is_yes(self, probability: float | None) -> bool:
        return self.evidence_label(probability) is EvidenceLabel.YES

    def is_no(self, probability: float | None) -> bool:
        return self.evidence_label(probability) is EvidenceLabel.NO

    def is_strong(self, probability: float | None) -> bool:
        if probability is None:
            return False
        try:
            value = float(probability)
        except (TypeError, ValueError):
            return False
        return math.isfinite(value) and value >= self.strong_threshold


DEFAULT_POLICY = OutcomePolicy()
DEFAULT_POLICY.validate()

#: Policy fields that must accompany a run manifest for reproducibility.
POLICY_FIELDS: tuple[str, ...] = tuple(OutcomePolicy.__dataclass_fields__.keys())

#: Independently versioned component identifiers (PRD §4.5).
POLICY_COMPONENTS: dict[str, str] = {
    "policy": POLICY_VERSION,
    "schema": "1",
}

__all__ = [
    "CONFIRM_WINDOW_MS",
    "DEFAULT_POLICY",
    "FAILURE_POST_CONTEXT_MS",
    "FAILURE_PRE_CONTEXT_MS",
    "IDLE_ACTIVITY_THRESHOLD",
    "IDLE_ACTIVITY_WINDOW_MS",
    "MIN_AGREEING_SAMPLES",
    "NO_THRESHOLD",
    "OutcomePolicy",
    "PAIR_MIN_LEAD",
    "PAIR_MIN_MATCHED_FRAMES",
    "PAIR_MIN_SIMILARITY",
    "PERSIST_CONFIRM_MS",
    "POLICY_COMPONENTS",
    "POLICY_FIELDS",
    "POLICY_VERSION",
    "STRONG_THRESHOLD",
    "SUCCESS_HOLD_MIN_MS",
    "SUCCESS_HOLD_TARGET_MS",
    "WEIGHT_ACTIVE",
    "WEIGHT_CLEAR",
    "WEIGHT_SUCCESS",
    "YES_THRESHOLD",
    "EvidenceLabel",
]
