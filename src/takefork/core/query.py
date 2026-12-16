"""Restricted query language over stored timestamped detector observations.

Grammar (case-insensitive ``AND`` / ``OR``, ``AND`` binds tighter)::

    expr       := or_expr EOF
    or_expr    := and_expr ( "OR" and_expr )*
    and_expr   := primary ( "AND" primary )*
    primary    := "(" expr ")" | comparison
    comparison := IDENT OP NUMBER
    OP         := ">=" | ">" | "<=" | "<" | "==" | "!="
    IDENT      := [a-z][a-z0-9_]*
    NUMBER     := decimal literal in [0, 1] (integers 0 and 1 allowed)

There are no function calls, strings, quotes, semicolons, single ``=``,
arithmetic, NOT or arbitrary operators. Anything outside this grammar is a
``QueryParseError``.

Evaluation semantics (PRD §4.6)
--------------------------------
* Conjuncts are evaluated at the same source PTS.
* Missing observations, ``None`` probabilities (provider errors/missing
  fields) and unknown detectors' values are *unknown*, never false.
* Three-valued (Kleene) logic: ``True AND unknown = unknown``,
  ``False AND unknown = False``, ``True OR unknown = True``,
  ``False OR unknown = unknown``. Only expressions that evaluate to ``True``
  are included; unknown never matches.
* Duplicate numeric observations for the same detector at the same PTS are
  collapsed to their arithmetic mean (documented in ``docs`` and tests).
* ``==`` / ``!=`` compare with an absolute tolerance of ``1e-9``.
* Timestamps in excluded spans are ignored. Matches are expanded by
  ``[pts - before_ms, pts + after_ms)``, clamped to included spans and
  intersecting/adjacent intervals are merged.
* A detector id from the available pack that has no stored observations in
  the run raises ``UnscoredDetectorError`` (no provider call is ever made).
  Unknown ids raise ``UnknownDetectorError`` listing the available ids.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from takefork.core.detectors import BUILTIN_DETECTOR_IDS
from takefork.core.errors import (
    DurationParseError,
    QueryError,
    QueryParseError,
    UnknownDetectorError,
    UnscoredDetectorError,
)
from takefork.core.models import (
    DetectorDef,
    Observation,
    QueryMatch,
    QueryResponse,
    TimeRange,
)

MAX_QUERY_LENGTH = 2048
MAX_TOKENS = 256
MAX_NESTING = 32
EQ_TOLERANCE = 1e-9

_IDENT_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_WORD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_KEYWORDS = {"and": "AND", "or": "OR"}
_OPERATORS = (">=", "<=", "==", "!=", ">", "<")
_RESERVED_LITERALS = {"true", "false", "null", "none", "nan", "inf", "infinity"}


# ---------------------------------------------------------------------------
# AST
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Comparison:
    identifier: str
    op: str
    value: float


@dataclass(frozen=True)
class And:
    left: QueryNode
    right: QueryNode


@dataclass(frozen=True)
class Or:
    left: QueryNode
    right: QueryNode


QueryNode = Comparison | And | Or


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Token:
    kind: str  # IDENT, NUMBER, OP, LPAREN, RPAREN, AND, OR, EOF
    text: str
    position: int


def _is_ident_start(ch: str) -> bool:
    return ch.isalpha() or ch == "_"


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch == "_"


def tokenize(text: str) -> list[Token]:
    """Turn a query string into tokens, rejecting anything outside the grammar."""
    if not isinstance(text, str):
        raise QueryParseError("query must be a string")
    if len(text) > MAX_QUERY_LENGTH:
        raise QueryParseError(f"query is longer than {MAX_QUERY_LENGTH} characters")
    tokens: list[Token] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if len(tokens) >= MAX_TOKENS:
            raise QueryParseError("query has too many tokens", position=i, query=text)
        if ch == "(":
            tokens.append(Token("LPAREN", ch, i))
            i += 1
            continue
        if ch == ")":
            tokens.append(Token("RPAREN", ch, i))
            i += 1
            continue
        # Two-character operators first.
        two = text[i : i + 2]
        if two in (">=", "<=", "==", "!="):
            tokens.append(Token("OP", two, i))
            i += 2
            continue
        if ch in (">", "<"):
            tokens.append(Token("OP", ch, i))
            i += 1
            continue
        if ch in ("=", "!"):
            if ch == "=":
                raise QueryParseError(
                    "single '=' is not allowed; use '==' for equality", position=i, query=text
                )
            raise QueryParseError("'!' must be followed by '='", position=i, query=text)
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            start = i
            saw_dot = False
            while i < n and (text[i].isdigit() or (text[i] == "." and not saw_dot)):
                if text[i] == ".":
                    saw_dot = True
                i += 1
            raw = text[start:i]
            if raw == "." or raw.endswith("."):
                raise QueryParseError(
                    f"malformed numeric literal '{raw}'", position=start, query=text
                )
            if i < n and (_is_ident_char(text[i]) or text[i] == "."):
                # Catches '0.5foo', '1e-2', '0.1.2', etc.
                j = i
                while j < n and (_is_ident_char(text[j]) or text[j] == "."):
                    j += 1
                raise QueryParseError(
                    f"malformed numeric literal '{text[start:j]}'", position=start, query=text
                )
            _parse_number(raw, start, text)
            tokens.append(Token("NUMBER", raw, start))
            continue
        if _is_ident_start(ch):
            start = i
            while i < n and _is_ident_char(text[i]):
                i += 1
            word = text[start:i]
            lowered = word.lower()
            if lowered in _KEYWORDS:
                tokens.append(Token(_KEYWORDS[lowered], word, start))
                continue
            if lowered in _RESERVED_LITERALS:
                raise QueryParseError(
                    f"reserved literal '{word}' is not allowed; use a decimal 0..1",
                    position=start,
                    query=text,
                )
            if not _IDENT_RE.match(word):
                raise QueryParseError(
                    f"invalid identifier '{word}'; identifiers must match [a-z][a-z0-9_]*",
                    position=start,
                    query=text,
                )
            tokens.append(Token("IDENT", word, start))
            continue
        raise QueryParseError(f"unexpected character {ch!r}", position=i, query=text)
    tokens.append(Token("EOF", "", n))
    return tokens


def _parse_number(raw: str, position: int, query: str) -> float:
    try:
        value = float(raw) if "." in raw else int(raw)
    except ValueError as exc:  # pragma: no cover - lexer guarantees digits
        raise QueryParseError(
            f"malformed numeric literal '{raw}'", position=position, query=query
        ) from exc
    if isinstance(value, bool):  # pragma: no cover - lexer never produces bool
        raise QueryParseError("boolean literals are not allowed", position=position, query=query)
    if not math.isfinite(float(value)):
        raise QueryParseError("non-finite numbers are not allowed", position=position, query=query)
    if value < 0 or value > 1:
        raise QueryParseError(
            f"numeric literal {raw} is outside the allowed range 0..1",
            position=position,
            query=query,
        )
    if "." not in raw and raw not in ("0", "1"):
        raise QueryParseError(
            f"integer literal {raw} is not allowed; only 0 and 1 are valid integers (use 0.x)",
            position=position,
            query=query,
        )
    return float(value)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------


class _Parser:
    def __init__(self, tokens: list[Token], query: str) -> None:
        self.tokens = tokens
        self.query = query
        self.pos = 0
        self.depth = 0

    def peek(self) -> Token:
        return self.tokens[self.pos]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        if tok.kind != "EOF":
            self.pos += 1
        return tok

    def parse(self) -> QueryNode:
        if self.peek().kind == "EOF":
            raise QueryParseError("query is empty", position=0, query=self.query)
        node = self.parse_or()
        trailing = self.peek()
        if trailing.kind != "EOF":
            raise QueryParseError(
                f"unexpected trailing input {trailing.text!r}",
                position=trailing.position,
                query=self.query,
            )
        return node

    def parse_or(self) -> QueryNode:
        node = self.parse_and()
        while self.peek().kind == "OR":
            self.advance()
            right = self.parse_and()
            node = Or(left=node, right=right)
        return node

    def parse_and(self) -> QueryNode:
        node = self.parse_primary()
        while self.peek().kind == "AND":
            self.advance()
            right = self.parse_primary()
            node = And(left=node, right=right)
        return node

    def parse_primary(self) -> QueryNode:
        tok = self.peek()
        if tok.kind == "LPAREN":
            self.depth += 1
            if self.depth > MAX_NESTING:
                raise QueryParseError(
                    f"parentheses nested deeper than {MAX_NESTING}",
                    position=tok.position,
                    query=self.query,
                )
            self.advance()
            node = self.parse_or()
            closing = self.peek()
            if closing.kind != "RPAREN":
                raise QueryParseError(
                    "expected ')' to close parenthesis", position=closing.position, query=self.query
                )
            self.advance()
            self.depth -= 1
            return node
        if tok.kind == "IDENT":
            return self.parse_comparison()
        if tok.kind == "RPAREN":
            raise QueryParseError("unexpected ')'", position=tok.position, query=self.query)
        if tok.kind in ("AND", "OR"):
            raise QueryParseError(
                f"unexpected keyword '{tok.text}'; expected a detector comparison",
                position=tok.position,
                query=self.query,
            )
        raise QueryParseError(
            f"expected a comparison like 'error >= 0.85', found {tok.text or 'end of query'!r}",
            position=tok.position,
            query=self.query,
        )

    def parse_comparison(self) -> Comparison:
        ident = self.advance()
        if not _IDENT_RE.match(ident.text):
            raise QueryParseError(
                f"invalid identifier '{ident.text}'", position=ident.position, query=self.query
            )
        op_tok = self.peek()
        if op_tok.kind != "OP":
            if op_tok.kind == "LPAREN":
                raise QueryParseError(
                    f"function calls are not allowed (near '{ident.text}')",
                    position=op_tok.position,
                    query=self.query,
                )
            found = op_tok.text or "end of query"
            raise QueryParseError(
                f"expected a comparison operator after '{ident.text}', found {found!r}",
                position=op_tok.position,
                query=self.query,
            )
        self.advance()
        num_tok = self.peek()
        if num_tok.kind != "NUMBER":
            found = num_tok.text or "end of query"
            raise QueryParseError(
                f"expected a decimal literal 0..1 after '{ident.text} {op_tok.text}', found {found!r}",
                position=num_tok.position,
                query=self.query,
            )
        self.advance()
        value = _parse_number(num_tok.text, num_tok.position, self.query)
        return Comparison(identifier=ident.text, op=op_tok.text, value=value)


def parse_query(text: str) -> QueryNode:
    """Parse and validate a restricted query expression into an AST."""
    tokens = tokenize(text)
    return _Parser(tokens, text).parse()


def referenced_identifiers(node: QueryNode) -> list[str]:
    """Return referenced detector ids in first-appearance order (deduplicated)."""
    ordered: list[str] = []

    def visit(current: QueryNode) -> None:
        if isinstance(current, Comparison):
            if current.identifier not in ordered:
                ordered.append(current.identifier)
        elif isinstance(current, And):
            visit(current.left)
            visit(current.right)
        else:
            visit(current.left)
            visit(current.right)

    visit(node)
    return ordered


# ---------------------------------------------------------------------------
# Three-valued evaluation
# ---------------------------------------------------------------------------


def _kand(a: bool | None, b: bool | None) -> bool | None:
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def _kor(a: bool | None, b: bool | None) -> bool | None:
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def _eval_comparison(score: float | None, op: str, value: float) -> bool | None:
    if score is None or not math.isfinite(score):
        return None
    if op == ">=":
        return score >= value
    if op == ">":
        return score > value
    if op == "<=":
        return score <= value
    if op == "<":
        return score < value
    if op == "==":
        return abs(score - value) <= EQ_TOLERANCE
    if op == "!=":
        return abs(score - value) > EQ_TOLERANCE
    raise QueryParseError(f"unsupported operator '{op}'")  # pragma: no cover - parser guards


def evaluate_node(node: QueryNode, scores: Mapping[str, float | None]) -> bool | None:
    """Evaluate an AST with Kleene three-valued logic (True / False / None)."""
    if isinstance(node, Comparison):
        return _eval_comparison(scores.get(node.identifier), node.op, node.value)
    if isinstance(node, And):
        return _kand(evaluate_node(node.left, scores), evaluate_node(node.right, scores))
    return _kor(evaluate_node(node.left, scores), evaluate_node(node.right, scores))


# ---------------------------------------------------------------------------
# Detector validation / scored check
# ---------------------------------------------------------------------------


def _available_ids(
    available_detector_ids: Iterable[str] | None,
    detectors: Sequence[DetectorDef] | None,
    observations: Sequence[Observation] | None,
) -> list[str]:
    if available_detector_ids is not None:
        return sorted(dict.fromkeys(str(item) for item in available_detector_ids))
    if detectors is not None:
        return sorted(dict.fromkeys(det.id for det in detectors))
    available = set(BUILTIN_DETECTOR_IDS)
    if observations:
        available.update(obs.question_id for obs in observations)
    return sorted(available)


def ensure_detectors_scored(
    required_ids: Iterable[str],
    *,
    available_detector_ids: Iterable[str] | None = None,
    detectors: Sequence[DetectorDef] | None = None,
    observations: Sequence[Observation] | None = None,
    scored_detector_ids: Iterable[str] | None = None,
    run_id: str | None = None,
) -> None:
    """Validate detector ids against the available pack and the scored set.

    Raises ``UnknownDetectorError`` (with the available ids listed) for ids
    outside the pack, and ``UnscoredDetectorError`` for pack ids with no stored
    observations in the run. Never contacts a provider.
    """
    required = list(dict.fromkeys(str(item) for item in required_ids))
    available = _available_ids(available_detector_ids, detectors, observations)
    available_set = set(available)
    unknown = [item for item in required if item not in available_set]
    if unknown:
        raise UnknownDetectorError(unknown[0], available)
    if scored_detector_ids is not None:
        scored = set(str(item) for item in scored_detector_ids)
    elif observations is not None:
        scored = set()
        for obs in observations:
            if run_id is not None and obs.run_id is not None and obs.run_id != run_id:
                continue
            scored.add(obs.question_id)
    else:
        scored = set(required)
    missing = [item for item in required if item not in scored]
    if missing:
        raise UnscoredDetectorError(missing, run_id)


# ---------------------------------------------------------------------------
# Durations
# ---------------------------------------------------------------------------

_BARE_INT_RE = re.compile(r"^[0-9]+$")
_DURATION_RE = re.compile(r"^([0-9]+)(ms|s)$")


def parse_duration_ms(value: str | int) -> int:
    """Parse ``"5s"``, ``"500ms"`` or a bare integer (milliseconds).

    Rejects negative values, booleans, floats, fractional units, signs,
    whitespace inside the token and unknown units.
    """
    if isinstance(value, bool):
        raise DurationParseError("duration must be a string like '5s', '500ms' or an integer")
    if isinstance(value, int):
        if value < 0:
            raise DurationParseError("duration must be non-negative")
        return value
    if not isinstance(value, str):
        raise DurationParseError("duration must be a string like '5s', '500ms' or an integer")
    text = value.strip()
    if not text:
        raise DurationParseError("duration is empty")
    if _BARE_INT_RE.match(text):
        return int(text)
    match = _DURATION_RE.match(text)
    if not match:
        raise DurationParseError(
            f"invalid duration {value!r}; use forms like '5s', '500ms' or bare milliseconds"
        )
    amount = int(match.group(1))
    unit = match.group(2)
    if unit == "s":
        return amount * 1000
    return amount


# ---------------------------------------------------------------------------
# Intervals and evaluation
# ---------------------------------------------------------------------------


def _normalize_spans(spans: Sequence[TimeRange]) -> list[TimeRange]:
    ordered = sorted(spans, key=lambda span: (span.start_ms, span.end_ms))
    merged: list[TimeRange] = []
    for span in ordered:
        if merged and span.start_ms <= merged[-1].end_ms:
            if span.end_ms > merged[-1].end_ms:
                merged[-1] = TimeRange(start_ms=merged[-1].start_ms, end_ms=span.end_ms)
        else:
            merged.append(TimeRange(start_ms=span.start_ms, end_ms=span.end_ms))
    return merged


def _pts_in_spans(pts_ms: int, spans: Sequence[TimeRange]) -> bool:
    return any(span.start_ms <= pts_ms < span.end_ms for span in spans)


def _clamp_interval_to_spans(
    start_ms: int, end_ms: int, spans: Sequence[TimeRange]
) -> list[tuple[int, int]]:
    pieces: list[tuple[int, int]] = []
    if end_ms <= start_ms:
        return pieces
    for span in spans:
        start = max(start_ms, span.start_ms)
        end = min(end_ms, span.end_ms)
        if end > start:
            pieces.append((start, end))
    return pieces


def _merge_intervals(intervals: Sequence[tuple[int, int]]) -> list[TimeRange]:
    if not intervals:
        return []
    ordered = sorted(intervals)
    merged: list[tuple[int, int]] = [ordered[0]]
    for start, end in ordered[1:]:
        last_start, last_end = merged[-1]
        if start <= last_end:  # intersecting or adjacent half-open intervals
            merged[-1] = (last_start, max(last_end, end))
        else:
            merged.append((start, end))
    return [TimeRange(start_ms=start, end_ms=end) for start, end in merged]


def _observation_scores_by_pts(
    observations: Sequence[Observation],
    included_spans: Sequence[TimeRange] | None,
    run_id: str | None,
) -> dict[int, tuple[str, dict[str, float | None]]]:
    """Group observations by PTS with mean-collapsed duplicate scores."""
    buckets: dict[int, dict[str, list[float]]] = {}
    run_ids: dict[int, str] = {}
    for obs in observations:
        if run_id is not None and obs.run_id is not None and obs.run_id != run_id:
            continue
        if included_spans is not None and not _pts_in_spans(obs.pts_ms, included_spans):
            continue
        per_pts = buckets.setdefault(obs.pts_ms, {})
        values = per_pts.setdefault(obs.question_id, [])
        if obs.probability is not None and math.isfinite(obs.probability):
            values.append(float(obs.probability))
        if obs.run_id is not None and obs.pts_ms not in run_ids:
            run_ids[obs.pts_ms] = obs.run_id
    result: dict[int, tuple[str, dict[str, float | None]]] = {}
    for pts_ms, per_detector in buckets.items():
        scores: dict[str, float | None] = {}
        for detector_id, values in per_detector.items():
            if values:
                scores[detector_id] = sum(values) / len(values)
            else:
                scores[detector_id] = None
        result[pts_ms] = (run_ids.get(pts_ms, run_id or ""), scores)
    return result


def run_query(
    where: str | QueryNode,
    observations: Sequence[Observation] | None = None,
    *,
    project_id: str = "",
    run_id: str | None = None,
    before_ms: int = 0,
    after_ms: int = 0,
    included_spans: Sequence[TimeRange] | None = None,
    duration_ms: int | None = None,
    detectors: Sequence[DetectorDef] | None = None,
    available_detector_ids: Iterable[str] | None = None,
) -> QueryResponse:
    """Evaluate a restricted query against stored observations.

    Returns a ``QueryResponse`` with true matches sorted by ``pts_ms`` and the
    merged, span-clamped expanded intervals. ``observations`` should be the
    observations for one run (the caller selects the current run); if
    ``run_id`` is supplied, observations from other runs are ignored.
    """
    # Accept keyword calls in either order and an accidental reversed
    # positional call ``run_query(observations, where)`` gracefully.
    if not isinstance(where, (str, Comparison, And, Or)) and isinstance(observations, str):
        where, observations = observations, where  # type: ignore[assignment]
    observations = list(observations or [])
    if isinstance(before_ms, bool) or not isinstance(before_ms, int) or before_ms < 0:
        raise QueryError("before_ms must be a non-negative integer")
    if isinstance(after_ms, bool) or not isinstance(after_ms, int) or after_ms < 0:
        raise QueryError("after_ms must be a non-negative integer")
    if duration_ms is not None and (
        isinstance(duration_ms, bool) or not isinstance(duration_ms, int) or duration_ms < 0
    ):
        raise QueryError("duration_ms must be a non-negative integer")

    ast = where if isinstance(where, (Comparison, And, Or)) else parse_query(where)
    required = referenced_identifiers(ast)

    if included_spans is not None:
        spans = _normalize_spans(included_spans)
    elif duration_ms is not None:
        spans = [TimeRange(start_ms=0, end_ms=duration_ms)] if duration_ms > 0 else []
    else:
        max_pts = max((obs.pts_ms for obs in observations), default=0)
        spans = [TimeRange(start_ms=0, end_ms=max(max_pts + after_ms + 1, 1))]

    ensure_detectors_scored(
        required,
        available_detector_ids=available_detector_ids,
        detectors=detectors,
        observations=observations,
        run_id=run_id,
    )

    grouped = _observation_scores_by_pts(
        observations,
        spans if included_spans is not None or duration_ms is not None else None,
        run_id,
    )

    matches: list[QueryMatch] = []
    raw_intervals: list[tuple[int, int]] = []
    for pts_ms in sorted(grouped):
        obs_run_id, scores = grouped[pts_ms]
        result = evaluate_node(ast, scores)
        if result is True:
            contributing = {
                identifier: float(scores[identifier])
                for identifier in required
                if scores.get(identifier) is not None
            }
            matches.append(
                QueryMatch(
                    pts_ms=pts_ms,
                    run_id=obs_run_id or run_id or "",
                    scores=contributing,
                )
            )
            # With zero padding there is no interval expansion: return matches
            # only and an empty intervals list (CLI/landing default).
            if before_ms == 0 and after_ms == 0:
                continue
            piece_start = max(0, pts_ms - before_ms)
            piece_end = pts_ms + after_ms
            if piece_end <= piece_start:
                continue
            raw_intervals.extend(_clamp_interval_to_spans(piece_start, piece_end, spans))

    if not matches:
        intervals: list[TimeRange] = []
    else:
        intervals = _merge_intervals(raw_intervals)

    response_run_id = run_id
    if response_run_id is None:
        distinct = {m.run_id for m in matches if m.run_id}
        if len(distinct) == 1:
            response_run_id = next(iter(distinct))
        else:
            distinct_obs = {obs.run_id for obs in observations if obs.run_id}
            if len(distinct_obs) == 1:
                response_run_id = next(iter(distinct_obs))

    return QueryResponse(
        project_id=project_id,
        query=where if isinstance(where, str) else _render_ast(ast),
        run_id=response_run_id,
        before_ms=before_ms,
        after_ms=after_ms,
        matches=matches,
        intervals=intervals,
    )


def _render_ast(node: QueryNode) -> str:
    if isinstance(node, Comparison):
        return f"{node.identifier} {node.op} {node.value:g}"
    if isinstance(node, And):
        return f"({_render_ast(node.left)} AND {_render_ast(node.right)})"
    return f"({_render_ast(node.left)} OR {_render_ast(node.right)})"


def query_as_dict(response: QueryResponse) -> dict[str, Any]:
    return response.model_dump(mode="json")


__all__ = [
    "And",
    "Comparison",
    "Or",
    "QueryNode",
    "Token",
    "ensure_detectors_scored",
    "evaluate_node",
    "parse_duration_ms",
    "parse_query",
    "query_as_dict",
    "referenced_identifiers",
    "run_query",
    "tokenize",
]
