"""Restricted query language tests (T10, T07: no provider calls)."""

from __future__ import annotations

import pytest

from takefork.core.detectors import get_default_detectors
from takefork.core.errors import (
    DurationParseError,
    QueryError,
    QueryParseError,
    UnknownDetectorError,
    UnscoredDetectorError,
)
from takefork.core.models import Observation, Origin, TimeRange
from takefork.core.query import (
    And,
    Comparison,
    Or,
    ensure_detectors_scored,
    evaluate_node,
    parse_duration_ms,
    parse_query,
    referenced_identifiers,
    run_query,
    tokenize,
)

AVAILABLE = ["action", "clear", "error", "reset", "success", "task_start", "waiting"]


def obs(
    pts: int, q: str, p: float | None, run: str = "run-1", oid: str | None = None
) -> Observation:
    return Observation(
        id=oid,
        run_id=run,
        pts_ms=pts,
        question_id=q,
        probability=p,
        origin=Origin.LIVE_GEMINI,
    )


class TestParser:
    def test_parses_precedence_and_parentheses(self) -> None:
        ast = parse_query("error >= 0.85 AND waiting < 0.30 OR clear > 0.5")
        assert isinstance(ast, Or)
        assert isinstance(ast.left, And)
        assert isinstance(ast.left.left, Comparison)
        assert ast.left.left.identifier == "error"
        assert ast.left.left.op == ">="
        assert ast.left.left.value == 0.85

        ast2 = parse_query("error >= 0.85 AND (waiting < 0.30 OR clear > 0.5)")
        assert isinstance(ast2, And)
        assert isinstance(ast2.right, Or)

    def test_case_insensitive_keywords_and_all_operators(self) -> None:
        for op in (">=", ">", "<=", "<", "==", "!="):
            ast = parse_query(f"error {op} 0.5")
            assert isinstance(ast, Comparison)
            assert ast.op == op
        ast = parse_query("error >= 0.8 and waiting <= 0.2 or success == 1")
        assert isinstance(ast, Or)
        assert isinstance(ast.left, And)

    def test_integer_zero_and_one_allowed(self) -> None:
        assert parse_query("success == 1").value == 1.0
        assert parse_query("error > 0").value == 0.0
        assert parse_query("error >= 0.0").value == 0.0
        assert parse_query("error <= 1.0").value == 1.0
        assert parse_query("error < .5").value == 0.5

    def test_referenced_identifiers_deduplicated_in_order(self) -> None:
        ast = parse_query("error >= 0.5 AND waiting < 0.2 OR error > 0.9")
        assert referenced_identifiers(ast) == ["error", "waiting"]

    @pytest.mark.parametrize(
        "expr",
        [
            "",
            "   ",
            "error >= 0.5 AND",
            "AND error >= 0.5",
            "error >= 0.5 error < 0.2",
            "error >= 0.5)",
            "(error >= 0.5",
            "error >= 0.5 OR (waiting < 0.2 AND)",
            "error",
            "error >=",
            "error 0.5",
            "0.5 < error",
            "error >= 1.5",
            "error >= -0.1",
            "error >= 2",
            "error >= 01",
            "error >= 1e-2",
            "error >= nan",
            "error >= inf",
            "error >= True",
            "error >= false",
            "error = 0.5",
            "error === 0.5",
            "error <> 0.5",
            "error ! 0.5",
            "error >= 0.5 && waiting < 0.2",
            "error >= 0.5 || waiting < 0.2",
            "NOT error >= 0.5",
            "error >= 0.5; DROP TABLE observations",
            "error >= 0.5 -- comment",
            "error >= 0.5 # comment",
            "error >= 0.5;",
            "'; DROP TABLE projects; --",
            '"error" >= 0.5',
            "error >= '0.5'",
            "func(error) >= 0.5",
            "error >= 0.5 AND (SELECT 1)",
            "ERROR >= 0.5",  # uppercase identifiers are not allowed
            "error_1x >= 0.5",  # valid identifier shape actually
            "1error >= 0.5",
            "error >= 0.5 AND AND waiting < 0.2",
            "foo.bar >= 0.5",
            "error >= 0.5 UNION SELECT 1",
            "error>=0.5\x00",
            "error >= 0.5 ’",
            "(" * 40 + "error >= 0.5" + ")" * 40,
            "error >= 0.5" + " AND error >= 0.1" * 200,
        ],
    )
    def test_rejects_malformed_or_executable_input(self, expr: str) -> None:
        # `error_1x` is a valid identifier shape; that single case is checked separately.
        if expr.startswith("error_1x"):
            assert isinstance(parse_query(expr), Comparison)
            return
        with pytest.raises(QueryParseError):
            parse_query(expr)

    def test_error_messages_include_position(self) -> None:
        with pytest.raises(QueryParseError) as info:
            parse_query("error = 0.5")
        assert info.value.position == 6
        assert "==" in str(info.value)

    def test_tokenize_empty_and_non_string(self) -> None:
        assert [token.kind for token in tokenize("")] == ["EOF"]
        with pytest.raises(QueryParseError):
            parse_query("")
        with pytest.raises(QueryParseError):
            parse_query(123)  # type: ignore[arg-type]


class TestDurationParsing:
    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("5s", 5000),
            ("500ms", 500),
            ("0s", 0),
            ("0ms", 0),
            (250, 250),
            ("250", 250),
            (" 5s ", 5000),
        ],
    )
    def test_valid(self, text: object, expected: int) -> None:
        assert parse_duration_ms(text) == expected  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "value",
        [
            "",
            "s",
            "ms",
            "-5s",
            "-1",
            "+5s",
            "1.5s",
            "5 s",
            "5sec",
            "1m",
            "nan",
            "inf",
            "5S",
            True,
            1.5,
            None,
        ],
    )
    def test_invalid(self, value: object) -> None:
        with pytest.raises(DurationParseError):
            parse_duration_ms(value)  # type: ignore[arg-type]


class TestThreeValuedEvaluation:
    def test_kleene_logic(self) -> None:
        ast = parse_query("error >= 0.8 AND waiting < 0.2")
        assert evaluate_node(ast, {"error": 0.9, "waiting": 0.1}) is True
        assert evaluate_node(ast, {"error": 0.9, "waiting": 0.9}) is False
        assert evaluate_node(ast, {"error": 0.9}) is None
        assert evaluate_node(ast, {"error": 0.1}) is False
        assert evaluate_node(ast, {"error": 0.1, "waiting": None}) is False
        or_ast = parse_query("error >= 0.8 OR waiting < 0.2")
        assert evaluate_node(or_ast, {"error": 0.9}) is True
        assert evaluate_node(or_ast, {"error": 0.1}) is None
        assert evaluate_node(or_ast, {"error": 0.1, "waiting": 0.9}) is False
        assert evaluate_node(or_ast, {}) is None

    def test_eq_and_neq_tolerance(self) -> None:
        assert evaluate_node(parse_query("error == 0.5"), {"error": 0.5}) is True
        assert evaluate_node(parse_query("error == 0.5"), {"error": 0.5000000001}) is True
        assert evaluate_node(parse_query("error != 0.5"), {"error": 0.6}) is True
        assert evaluate_node(parse_query("error != 0.5"), {"error": 0.5}) is False
        assert evaluate_node(parse_query("error != 0.5"), {}) is None


class TestRunQuery:
    def test_basic_match_and_scores(self) -> None:
        observations = [
            obs(1000, "error", 0.9),
            obs(1000, "waiting", 0.1),
            obs(2000, "error", 0.9),
            obs(2000, "waiting", 0.8),
            obs(3000, "error", 0.4),
        ]
        result = run_query(
            "error >= 0.85 AND waiting < 0.30",
            observations,
            project_id="p1",
            run_id="run-1",
            available_detector_ids=AVAILABLE,
        )
        assert result.project_id == "p1"
        assert result.run_id == "run-1"
        assert result.before_ms == 0 and result.after_ms == 0
        assert [m.pts_ms for m in result.matches] == [1000]
        assert result.matches[0].run_id == "run-1"
        assert result.matches[0].scores == {"error": 0.9, "waiting": 0.1}
        # Zero padding returns matches only, no expansion intervals.
        assert result.intervals == []

    def test_missing_observation_is_unknown_never_matches(self) -> None:
        observations = [
            obs(1000, "error", 0.95),
            obs(2000, "error", 0.95),
            obs(2000, "waiting", None),
        ]
        AND = run_query(
            "error >= 0.85 AND waiting < 0.30",
            observations,
            available_detector_ids=AVAILABLE,
        )
        assert AND.matches == []
        # A missing waiting score is unknown; OR with a true error still matches,
        # and contributing scores only include observed numeric values.
        OR = run_query(
            "error >= 0.85 OR waiting < 0.30",
            observations,
            available_detector_ids=AVAILABLE,
        )
        assert [m.pts_ms for m in OR.matches] == [1000, 2000]
        assert OR.matches[1].scores == {"error": 0.95}

    def test_duplicate_same_pts_numeric_uses_mean(self) -> None:
        observations = [
            obs(1000, "error", 0.6, oid="a"),
            obs(1000, "error", 1.0, oid="b"),
        ]
        # mean is 0.8 -> matches >= 0.8 exactly; below 0.81 does not.
        matched = run_query("error >= 0.8", observations, available_detector_ids=AVAILABLE)
        assert [m.pts_ms for m in matched.matches] == [1000]
        assert matched.matches[0].scores["error"] == pytest.approx(0.8)
        not_matched = run_query("error > 0.8", observations, available_detector_ids=AVAILABLE)
        assert not_matched.matches == []

    def test_all_none_rows_are_unknown_not_matches(self) -> None:
        observations = [obs(1000, "error", None), obs(2000, "error", None)]
        result = run_query("error < 0.5", observations, available_detector_ids=AVAILABLE)
        assert result.matches == []

    def test_expansion_clamps_to_included_spans_and_merges(self) -> None:
        observations = [
            obs(500, "error", 0.9),
            obs(1500, "error", 0.9),
            obs(4000, "error", 0.9),
            obs(5000, "error", 0.9),
        ]
        spans = [TimeRange(start_ms=0, end_ms=2000), TimeRange(start_ms=3000, end_ms=6000)]
        result = run_query(
            "error >= 0.85",
            observations,
            included_spans=spans,
            before_ms=500,
            after_ms=600,
        )
        assert [m.pts_ms for m in result.matches] == [500, 1500, 4000, 5000]
        # 500 -> [0,1100); 1500 -> [1000,2000) merge to [0,2000)
        # 4000 -> [3500,4600); 5000 -> [4500,5600) merge to [3500,5600)
        assert [(i.start_ms, i.end_ms) for i in result.intervals] == [(0, 2000), (3500, 5600)]

    def test_excluded_observations_ignored_and_gap_respected(self) -> None:
        spans = [TimeRange(start_ms=0, end_ms=1000), TimeRange(start_ms=2000, end_ms=3000)]
        observations = [
            obs(500, "error", 0.9),
            obs(1500, "error", 0.9),  # excluded gap
            obs(2500, "error", 0.9),
        ]
        result = run_query(
            "error >= 0.85",
            observations,
            included_spans=spans,
            before_ms=1000,
            after_ms=1000,
        )
        assert [m.pts_ms for m in result.matches] == [500, 2500]
        # 500 -> [0,1000) clamped (500-1000<0, 500+1000>1000);
        # 2500 -> [1500,3000) clamped to [2000,3000)
        assert [(i.start_ms, i.end_ms) for i in result.intervals] == [(0, 1000), (2000, 3000)]

    def test_adjacent_expanded_intervals_merge(self) -> None:
        spans = [TimeRange(start_ms=0, end_ms=5000)]
        observations = [obs(1000, "error", 0.9), obs(2000, "error", 0.9)]
        result = run_query(
            "error >= 0.85",
            observations,
            included_spans=spans,
            before_ms=500,
            after_ms=500,
        )
        # [500,1500) and [1500,2500) are adjacent and merge.
        assert [(i.start_ms, i.end_ms) for i in result.intervals] == [(500, 2500)]

    def test_zero_hits_returns_empty(self) -> None:
        result = run_query(
            "error >= 0.99",
            [obs(1000, "error", 0.1)],
            available_detector_ids=AVAILABLE,
            before_ms=500,
            after_ms=500,
        )
        assert result.matches == []
        assert result.intervals == []

    def test_unknown_detector_lists_available(self) -> None:
        with pytest.raises(UnknownDetectorError) as info:
            run_query(
                "erorr >= 0.5",
                [obs(1000, "error", 0.9)],
                available_detector_ids=AVAILABLE,
            )
        assert info.value.identifier == "erorr"
        assert "error" in str(info.value)
        assert "available detectors:" in str(info.value)

    def test_unscored_detector_raises_without_provider_call(self) -> None:
        observations = [obs(1000, "error", 0.9)]
        with pytest.raises(UnscoredDetectorError) as info:
            run_query(
                "success >= 0.5",
                observations,
                available_detector_ids=AVAILABLE,
                run_id="run-1",
            )
        assert info.value.identifiers == ["success"]
        assert "no stored observations" in str(info.value)

    def test_ensure_detectors_scored_helpers(self) -> None:
        dets = get_default_detectors()
        ensure_detectors_scored(["error"], detectors=dets, scored_detector_ids=["error"])
        with pytest.raises(UnknownDetectorError):
            ensure_detectors_scored(["nope"], detectors=dets, scored_detector_ids=["error"])
        with pytest.raises(UnscoredDetectorError):
            ensure_detectors_scored(
                ["success"], detectors=dets, scored_detector_ids=["error"], run_id="r1"
            )
        # Present observation even with probability None counts as scored (unknown).
        ensure_detectors_scored(
            ["success"],
            detectors=dets,
            observations=[obs(0, "success", None, run="r1")],
            run_id="r1",
        )

    def test_custom_detectors_supported(self) -> None:
        observations = [obs(1000, "confirmation_visible", 0.9)]
        result = run_query(
            "confirmation_visible >= 0.85",
            observations,
            available_detector_ids=["confirmation_visible"],
        )
        assert [m.pts_ms for m in result.matches] == [1000]

    def test_run_id_filter_stable_order(self) -> None:
        observations = [
            obs(3000, "error", 0.9, run="r2"),
            obs(2000, "error", 0.9, run="r1"),
            obs(1000, "error", 0.9, run="r1"),
        ]
        result = run_query(
            "error >= 0.85", observations, run_id="r1", available_detector_ids=AVAILABLE
        )
        assert [m.pts_ms for m in result.matches] == [1000, 2000]
        assert all(m.run_id == "r1" for m in result.matches)
        assert result.run_id == "r1"

    def test_precedence_affects_results(self) -> None:
        observations = [
            obs(1000, "error", 0.1),
            obs(1000, "waiting", 0.9),
            obs(1000, "clear", 0.9),
        ]
        # AND binds tighter: (error AND waiting) FALSE, OR clear TRUE -> match.
        result = run_query(
            "error >= 0.8 AND waiting < 0.2 OR clear >= 0.8",
            observations,
            available_detector_ids=AVAILABLE,
        )
        assert [m.pts_ms for m in result.matches] == [1000]
        result2 = run_query(
            "error >= 0.8 AND (waiting < 0.2 OR clear >= 0.8)",
            observations,
            available_detector_ids=AVAILABLE,
        )
        assert result2.matches == []

    def test_ast_input_accepted(self) -> None:
        ast = parse_query("error >= 0.85")
        result = run_query(ast, [obs(1000, "error", 0.9)], available_detector_ids=AVAILABLE)
        assert [m.pts_ms for m in result.matches] == [1000]
        assert result.query == "error >= 0.85"

    def test_duration_clamps_observation_times(self) -> None:
        observations = [obs(1000, "error", 0.9), obs(5000, "error", 0.9)]
        result = run_query(
            "error >= 0.85", observations, duration_ms=3000, available_detector_ids=AVAILABLE
        )
        assert [m.pts_ms for m in result.matches] == [1000]

    def test_bad_padding_rejected(self) -> None:
        with pytest.raises(QueryError):
            run_query("error >= 0.5", [], before_ms=-1, available_detector_ids=AVAILABLE)
