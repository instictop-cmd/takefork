"""Match repeated attempts and compute shared-clock comparison offsets.

Pair eligibility (PRD §4.4):
  same task tag, both attempts have a reliable action anchor, strong matching
  evidence (pre-action perceptual-hash similarity >= 0.85 across at least two
  matched frames with a lead >= 0.10 over the next candidate), or an explicit
  model / hand-label match. Conflicting context or mismatched task tags are
  rejected. Ambiguous candidates (insufficient lead) are returned as
  suggestions and never auto-paired.

Offset semantics (see ``Pair`` in ``core/models.py``): ``offset_ms`` is a
*shared action-relative* playhead. At offset ``o`` the left source time is
``left.anchor_ms + o`` and the right source time is
``right.anchor_ms + o``. When both sides have confirmed terminal outcomes that
differ, ``offset_ms = max(left_rel, right_rel)`` and
``difference_start_ms = min(...)`` / ``difference_end_ms = max(...)`` where
``rel = outcome_ms - anchor_ms``. Equal confirmed outcomes produce no
divergence pair. If only one side has a terminal outcome (or neither), the
pair is unresolved (``resolved=False``) and has no difference interval.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from pydantic import Field, model_validator

from takefork.core.models import Attempt, Origin, Outcome, Pair, ReviewStatus, TFModel
from takefork.core.policy import DEFAULT_POLICY, OutcomePolicy


class PairMatchEvidence(TFModel):
    """Local visual/model match evidence for a candidate pair of attempts."""

    left_id: str
    right_id: str
    similarity: float | None = Field(default=None, ge=0.0, le=1.0)
    matched_frames: int = Field(default=2, ge=0, le=64)
    #: Lead over the next-best candidate. If omitted, ``propose_pairs``
    #: computes it from the evidence graph.
    lead: float | None = None
    explicit: bool = False
    conflicting_context: bool = False
    context_reason: str | None = None
    evidence: list[str] = Field(default_factory=list)
    caption_left: str | None = None
    caption_right: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_short_keys(cls, data: Any) -> Any:
        if isinstance(data, Mapping):
            copied = dict(data)
            if "left" in copied and "left_id" not in copied:
                copied["left_id"] = copied.pop("left")
            if "right" in copied and "right_id" not in copied:
                copied["right_id"] = copied.pop("right")
            if "similarity_score" in copied and "similarity" not in copied:
                copied["similarity"] = copied.pop("similarity_score")
            if "frame_matches" in copied and "matched_frames" not in copied:
                copied["matched_frames"] = copied.pop("frame_matches")
            return copied
        return data


@dataclass(frozen=True)
class Divergence:
    offset_ms: int
    difference_start_ms: int | None
    difference_end_ms: int | None
    resolved: bool
    reason: str
    left_rel_ms: int | None = None
    right_rel_ms: int | None = None


@dataclass
class PairingResult:
    pairs: list[Pair] = field(default_factory=list)
    suggestions: list[Pair] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)
    explanations: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _coerce_attempt(item: Attempt | Mapping[str, Any]) -> Attempt:
    if isinstance(item, Attempt):
        return item
    return Attempt.model_validate(item)


def _coerce_evidence(
    item: PairMatchEvidence | Mapping[str, Any] | None,
) -> PairMatchEvidence | None:
    if item is None:
        return None
    if isinstance(item, PairMatchEvidence):
        return item
    return PairMatchEvidence.model_validate(dict(item))


def _terminal(attempt: Attempt) -> tuple[str, int] | None:
    """Return ``(outcome, rel_ms)`` for a confirmed terminal outcome."""
    if attempt.review_status != ReviewStatus.OK:
        return None
    if attempt.outcome not in (Outcome.SUCCESS, Outcome.ERROR):
        return None
    if attempt.outcome_ms is None or attempt.anchor_ms is None:
        return None
    return attempt.outcome.value, attempt.outcome_ms - attempt.anchor_ms


def _anchors_ok(left: Attempt, right: Attempt) -> bool:
    return left.anchor_ms is not None and right.anchor_ms is not None


def _task_compatible(left: Attempt, right: Attempt) -> bool:
    return left.task_tag == right.task_tag


def compute_divergence(
    left: Attempt,
    right: Attempt,
    *,
    offset_ms: int | None = None,
    force_offset: bool = False,
) -> Divergence | None:
    """Compute shared offset and divergence interval for two attempts.

    Returns ``None`` when both sides have the same confirmed terminal outcome
    (no divergence pair exists). ``force_offset`` honours an explicit manual
    offset (used by ``update_pair``); otherwise differing confirmed terminal
    outcomes always produce ``max(relative outcome offsets)``.
    """
    left_terminal = _terminal(left)
    right_terminal = _terminal(right)
    left_rel = left_terminal[1] if left_terminal else None
    right_rel = right_terminal[1] if right_terminal else None

    if left_terminal is not None and right_terminal is not None:
        if left_terminal[0] == right_terminal[0]:
            return None
        lo = min(left_rel, right_rel)  # type: ignore[type-var]
        hi = max(left_rel, right_rel)  # type: ignore[type-var]
        if hi < 0:
            return Divergence(
                offset_ms=0,
                difference_start_ms=None,
                difference_end_ms=None,
                resolved=False,
                reason="outcome occurred before the action anchor; alignment needs review",
                left_rel_ms=left_rel,
                right_rel_ms=right_rel,
            )
        computed_offset = max(lo, 0, hi)
        chosen_offset = offset_ms if (force_offset and offset_ms is not None) else computed_offset
        if chosen_offset < 0:
            chosen_offset = 0
        return Divergence(
            offset_ms=chosen_offset,
            difference_start_ms=lo,
            difference_end_ms=hi,
            resolved=True,
            reason=(
                f"first differing terminal outcome at shared offset +{computed_offset} ms"
            ),
            left_rel_ms=left_rel,
            right_rel_ms=right_rel,
        )

    known_rel = left_rel if left_rel is not None else right_rel
    if left_terminal is not None or right_terminal is not None:
        default_offset = max(0, known_rel or 0)
        chosen = offset_ms if (force_offset and offset_ms is not None) else default_offset
        if chosen < 0:
            chosen = 0
        pending_side = right.id if left_terminal is not None else left.id
        return Divergence(
            offset_ms=chosen,
            difference_start_ms=None,
            difference_end_ms=None,
            resolved=False,
            reason=(
                f"unresolved: {pending_side} has no confirmed terminal outcome yet; "
                "do not claim a difference until both sides are terminal"
            ),
            left_rel_ms=left_rel,
            right_rel_ms=right_rel,
        )

    chosen = offset_ms if (force_offset and offset_ms is not None) else (offset_ms or 0)
    return Divergence(
        offset_ms=max(0, chosen),
        difference_start_ms=None,
        difference_end_ms=None,
        resolved=False,
        reason="unresolved: neither attempt has a confirmed terminal outcome",
        left_rel_ms=None,
        right_rel_ms=None,
    )


def _default_pair_id(left: Attempt, right: Attempt) -> str:
    return f"pair-{left.id}-{right.id}"


# ---------------------------------------------------------------------------
# Pure pair helper
# ---------------------------------------------------------------------------


def pair_attempts(
    left: Attempt | Mapping[str, Any],
    right: Attempt | Mapping[str, Any],
    *,
    evidence: PairMatchEvidence | Mapping[str, Any] | None = None,
    explicit: bool | None = None,
    policy: OutcomePolicy = DEFAULT_POLICY,
    offset_ms: int | None = None,
    force_offset: bool = False,
    pair_id: str | None = None,
    origin: Origin | None = None,
    confirmed: bool | None = None,
    caption_left: str | None = None,
    caption_right: str | None = None,
    similarity: float | None = None,
    matched_frames: int | None = None,
    lead: float | None = None,
    next_candidate_similarity: float | None = None,
    ignore_lead: bool = False,
    allow_unresolved: bool = True,
    allow_same_outcome: bool = False,
    allow_task_mismatch: bool = False,
    explanation: str | None = None,
    match_evidence: Sequence[str] | None = None,
) -> Pair | None:
    """Match two attempts into a ``Pair`` or return ``None`` if ineligible.

    This is the pure pairing helper used by ``propose_pairs``, review baseline
    construction and manual pairing. It never mutates its inputs.
    """
    left_attempt = _coerce_attempt(left)
    right_attempt = _coerce_attempt(right)
    ev = _coerce_evidence(evidence)

    if left_attempt.id == right_attempt.id:
        return None
    if (
        left_attempt.review_status == ReviewStatus.IGNORED
        or right_attempt.review_status == ReviewStatus.IGNORED
    ):
        return None
    if not _anchors_ok(left_attempt, right_attempt):
        return None
    if not allow_task_mismatch and not _task_compatible(left_attempt, right_attempt):
        return None
    if ev is not None and (ev.conflicting_context or ev.context_reason):
        return None

    is_explicit = bool(explicit) if explicit is not None else bool(ev and ev.explicit)
    sim = similarity if similarity is not None else (ev.similarity if ev else None)
    frames = matched_frames if matched_frames is not None else (ev.matched_frames if ev else 0)

    if not is_explicit:
        if sim is None:
            return None
        if sim < policy.pair_min_similarity:
            return None
        if frames < policy.pair_min_matched_frames:
            return None
        lead_value = lead if lead is not None else (ev.lead if ev is not None else None)
        if lead_value is None and next_candidate_similarity is not None:
            lead_value = sim - next_candidate_similarity
        if (
            lead_value is not None
            and lead_value < policy.pair_min_lead - 1e-9
            and not ignore_lead
        ):
            return None

    divergence = compute_divergence(
        left_attempt, right_attempt, offset_ms=offset_ms, force_offset=force_offset
    )
    if divergence is None:
        if not allow_same_outcome:
            return None
        # Manual pair of attempts with the same confirmed outcome: no
        # divergence interval, unresolved comparison.
        hi = max(
            0,
            min(
                left_attempt.end_ms - (left_attempt.anchor_ms or 0),
                right_attempt.end_ms - (right_attempt.anchor_ms or 0),
            ),
        )
        chosen = offset_ms if offset_ms is not None else 0
        if chosen < 0 or chosen > hi:
            chosen = max(0, min(chosen, hi))
        divergence = Divergence(
            offset_ms=chosen,
            difference_start_ms=None,
            difference_end_ms=None,
            resolved=False,
            reason="same confirmed terminal outcome; no divergence interval",
        )
    if not divergence.resolved and not allow_unresolved and not is_explicit:
        return None

    # Evidence / explanation strings.
    evidence_lines: list[str] = []
    if match_evidence is not None:
        evidence_lines.extend(match_evidence)
    elif ev is not None and ev.evidence:
        evidence_lines.extend(ev.evidence)
    if is_explicit and not evidence_lines:
        evidence_lines.append(
            f"Explicit model/hand-label match between {left_attempt.id} and {right_attempt.id}"
        )
    if sim is not None and not any("similarity" in line.lower() for line in evidence_lines):
        evidence_lines.append(
            f"Pre-action similarity {sim:.2f} across {frames} matched frame(s)"
        )
    if not evidence_lines:
        evidence_lines.append(
            f"Same task tag {left_attempt.task_tag!r} and matching action anchors"
        )
    if offset_ms is not None or force_offset:
        pass

    resolved = divergence.resolved
    if confirmed is not None:
        confirmed_flag = confirmed
    elif is_explicit:
        confirmed_flag = True
    else:
        confirmed_flag = resolved

    if origin is not None:
        pair_origin = origin
    elif left_attempt.origin == right_attempt.origin:
        pair_origin = left_attempt.origin
    else:
        pair_origin = Origin.LIVE_GEMINI

    # Captions: explicit args win; evidence supplies defaults for suggestions.
    cap_left = caption_left if caption_left is not None else (ev.caption_left if ev else None)
    cap_right = caption_right if caption_right is not None else (ev.caption_right if ev else None)

    if explanation is None:
        match_text = "; ".join(evidence_lines)
        if resolved:
            divergence_text = (
                f"First differing outcome at shared offset +{divergence.offset_ms} ms: "
                f"{left_attempt.id} {left_attempt.outcome.value} at {left_attempt.outcome_ms} ms, "
                f"{right_attempt.id} {right_attempt.outcome.value} at {right_attempt.outcome_ms} ms "
                f"(relative offsets {divergence.left_rel_ms}/{divergence.right_rel_ms} ms)."
            )
        else:
            divergence_text = f"Unresolved comparison: {divergence.reason}."
        explanation = f"Matched {left_attempt.id} and {right_attempt.id}: {match_text}. {divergence_text}"

    return Pair(
        id=pair_id or _default_pair_id(left_attempt, right_attempt),
        left=left_attempt.id,
        right=right_attempt.id,
        offset_ms=divergence.offset_ms,
        difference_start_ms=divergence.difference_start_ms,
        difference_end_ms=divergence.difference_end_ms,
        match_similarity=sim,
        match_evidence=evidence_lines,
        confirmed=confirmed_flag,
        origin=pair_origin,
        caption_left=cap_left,
        caption_right=cap_right,
        resolved=resolved,
        explanation=explanation,
    )


# ---------------------------------------------------------------------------
# Proposal over many attempts
# ---------------------------------------------------------------------------


def _candidate_pairs(
    attempts: Sequence[Attempt],
) -> list[tuple[Attempt, Attempt]]:
    eligible = [
        attempt
        for attempt in attempts
        if attempt.review_status != ReviewStatus.IGNORED
        and attempt.anchor_ms is not None
        and attempt.outcome != Outcome.UNKNOWN
    ]
    ordered = sorted(eligible, key=lambda item: (item.start_ms, item.id))
    candidates: list[tuple[Attempt, Attempt]] = []
    for index, left in enumerate(ordered):
        for right in ordered[index + 1 :]:
            if left.task_tag != right.task_tag:
                continue
            candidates.append((left, right))
    return candidates


def propose_pairs(
    attempts: Sequence[Attempt | Mapping[str, Any]],
    evidences: Sequence[PairMatchEvidence | Mapping[str, Any]] = (),
    *,
    policy: OutcomePolicy = DEFAULT_POLICY,
    origin: Origin | None = None,
    pair_id_prefix: str | None = None,
) -> PairingResult:
    """Propose pairs from local match evidence and optional explicit matches.

    Candidate pairs are ordered chronologically (left starts earlier). A pair
    is auto-paired only when the match is explicit or similarity >= 0.85 over
    at least two matched frames with a lead >= 0.10 over the next competing
    candidate. Ambiguous candidates become ``suggestions``. Candidates with
    conflicting context, mismatched task tags or missing anchors are rejected.
    Equal confirmed terminal outcomes produce no pair.
    """
    coerced = [_coerce_attempt(item) for item in attempts]
    by_id = {attempt.id: attempt for attempt in coerced}
    evidence_list = [_coerce_evidence(item) for item in evidences]
    evidence_list = [item for item in evidence_list if item is not None]

    # Index evidence by unordered attempt pair (first occurrence wins).
    evidence_by_pair: dict[frozenset[str], PairMatchEvidence] = {}
    for ev in evidence_list:
        if ev.left_id == ev.right_id:
            continue
        if ev.left_id not in by_id or ev.right_id not in by_id:
            continue
        key = frozenset((ev.left_id, ev.right_id))
        evidence_by_pair.setdefault(key, ev)

    result = PairingResult()

    # Candidate structure keyed by sorted ids; left/right oriented chronologically.
    ordered_pairs = _candidate_pairs(coerced)
    contexts: dict[frozenset[str], tuple[Attempt, Attempt, PairMatchEvidence | None]] = {}
    for left, right in ordered_pairs:
        key = frozenset((left.id, right.id))
        ev = evidence_by_pair.get(key)
        contexts[key] = (left, right, ev)

    # Pre-compute candidate similarity and eligibility of each pair for lead.
    candidate_info: dict[frozenset[str], dict[str, Any]] = {}
    for key, (left, right, ev) in contexts.items():
        info: dict[str, Any] = {"left": left, "right": right, "evidence": ev}
        if ev is not None and (ev.conflicting_context or ev.context_reason):
            info["reject"] = ev.context_reason or "conflicting context rejected the pair"
        elif not _anchors_ok(left, right):
            info["reject"] = "both attempts need action anchors"
        elif left.task_tag != right.task_tag:
            info["reject"] = "task tags differ"
        elif ev is None:
            info["reject"] = "no matching evidence"
        else:
            divergence = compute_divergence(left, right)
            if divergence is None:
                info["reject"] = "same confirmed terminal outcome; no divergence pair"
            else:
                info["divergent"] = True
                info["raw_similarity"] = ev.similarity
                info["match_ok"] = ev.matched_frames >= policy.pair_min_matched_frames
                if not ev.explicit:
                    sim = ev.similarity
                    if sim is None or sim < policy.pair_min_similarity:
                        info["reject"] = (
                            f"similarity {sim if sim is not None else 'missing'} below "
                            f"{policy.pair_min_similarity}"
                        )
                    elif ev.matched_frames < policy.pair_min_matched_frames:
                        info["reject"] = (
                            f"only {ev.matched_frames} matched frame(s); "
                            f"need {policy.pair_min_matched_frames}"
                        )
                    else:
                        info["eligible"] = True
                        info["similarity"] = sim
                        info["divergence"] = divergence
                else:
                    info["eligible"] = True
                    info["similarity"] = ev.similarity if ev.similarity is not None else 0.0
                    info["divergence"] = divergence
        candidate_info[key] = info

    ambiguous_keys: set[frozenset[str]] = set()
    suggestions_by_key: dict[frozenset[str], Pair] = {}

    # Determine lead for each eligible pair.
    for key, info in candidate_info.items():
        if info.get("reject"):
            result.rejected.append(
                {
                    "left": info["left"].id,
                    "right": info["right"].id,
                    "reason": str(info["reject"]),
                }
            )
            continue
        ev: PairMatchEvidence | None = info["evidence"]
        left: Attempt = info["left"]
        right: Attempt = info["right"]
        assert ev is not None
        similarity = float(ev.similarity) if ev.similarity is not None else 0.0
        lead_value = ev.lead
        competitor_sim: float | None = None
        if lead_value is None and not ev.explicit:
            for other_key, other in candidate_info.items():
                if other_key == key or not other.get("match_ok"):
                    continue
                other_left: Attempt = other["left"]
                other_right: Attempt = other["right"]
                if left.id in (other_left.id, other_right.id) or right.id in (
                    other_left.id,
                    other_right.id,
                ):
                    other_sim = other.get("raw_similarity")
                    if other_sim is None:
                        continue
                    if competitor_sim is None or other_sim > competitor_sim:
                        competitor_sim = other_sim
            if competitor_sim is not None:
                lead_value = similarity - competitor_sim
        info["lead"] = lead_value
        info["competitor"] = competitor_sim

        if (
            not ev.explicit
            and lead_value is not None
            and lead_value < policy.pair_min_lead - 1e-9
        ):
            ambiguous_keys.add(key)
            suggestion = pair_attempts(
                left,
                right,
                evidence=ev,
                policy=policy,
                origin=origin,
                confirmed=False,
                ignore_lead=True,
                pair_id=(f"{pair_id_prefix}-{left.id}-{right.id}" if pair_id_prefix else None),
            )
            if suggestion is not None:
                suggestion = suggestion.model_copy(
                    update={
                        "confirmed": False,
                        "explanation": (
                            f"Ambiguous match suggestion (lead {lead_value:.2f} < "
                            f"{policy.pair_min_lead:.2f} over next candidate): "
                            f"{suggestion.explanation}"
                        ),
                    }
                )
                suggestions_by_key[key] = suggestion
            continue

        pair = pair_attempts(
            left,
            right,
            evidence=ev,
            policy=policy,
            origin=origin,
            lead=lead_value,
            next_candidate_similarity=competitor_sim,
            pair_id=(f"{pair_id_prefix}-{left.id}-{right.id}" if pair_id_prefix else None),
        )
        if pair is None:
            result.rejected.append(
                {"left": left.id, "right": right.id, "reason": "pair criteria not met"}
            )
            continue
        info["pair"] = pair

    # Emit non-ambiguous pairs strongest first, keeping confirmed pairs disjoint
    # (an attempt may still appear in an unresolved/unconfirmed pair only if it
    # is not already in a confirmed pair).
    ready: list[tuple[float, Pair, frozenset[str]]] = []
    for key, info in candidate_info.items():
        pair = info.get("pair")
        if pair is None:
            continue
        ready.append((float(info.get("similarity") or 0.0), pair, key))
    ready.sort(key=lambda item: (-item[0], item[1].id))
    used_in_confirmed: set[str] = set()
    for _sim, pair, key in ready:
        if pair.confirmed:
            if pair.left in used_in_confirmed or pair.right in used_in_confirmed:
                suggestion = pair.model_copy(
                    update={
                        "confirmed": False,
                        "explanation": (
                            "Ambiguous match suggestion (another stronger pair uses one of these "
                            f"attempts): {pair.explanation}"
                        ),
                    }
                )
                suggestions_by_key[key] = suggestion
                continue
            used_in_confirmed.update((pair.left, pair.right))
        result.pairs.append(pair)

    # Stable suggestions ordered by similarity desc then left/right.
    result.suggestions = sorted(
        suggestions_by_key.values(),
        key=lambda item: (-(item.match_similarity or 0.0), item.left, item.right),
    )
    return result


__all__ = [
    "Divergence",
    "PairMatchEvidence",
    "PairingResult",
    "compute_divergence",
    "pair_attempts",
    "propose_pairs",
]
