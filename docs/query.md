# Query reference

`takefork query` filters **already stored** timestamped observations. It never
calls Gemini, never needs an API key and never changes the project. Thresholds
or detector changes are evaluated locally; if an observation is missing, the
result is unknown rather than zero.

```bash
uv run takefork query sample --where "error >= 0.85" --format json
uv run takefork query trial --where "error >= 0.85 AND waiting < 0.30" --before 5s --after 3s --format json
```

## Grammar

```
expr       := or_expr
or_expr    := and_expr ( "OR" and_expr )*
and_expr   := primary ( "AND" primary )*
primary    := "(" expr ")" | comparison
comparison := identifier operator number
operator   := ">=" | "<=" | "==" | "!=" | ">" | "<"
identifier := [a-z][a-z0-9_]{0,47}
number     := decimal literal between 0 and 1 (for example 0.85 or .5; 0 and 1 allowed)
```

- `AND` binds tighter than `OR`; parentheses override precedence. Keywords and
  operators are matched as whole tokens. Use uppercase `AND`/`OR` in scripts;
  the parser accepts lowercase keywords for convenience.
- Identifiers must be built-in or custom detector IDs known to the project
  (`task_start`, `action`, `waiting`, `error`, `success`, `reset`, `clear`, or
  IDs from `--detectors checks.yaml`). An unknown ID is an error that lists
  available IDs; it is never treated as a false score.
- The parser is a small restricted lexer/recursive-descent evaluator. There is
  no `eval`, no raw SQL, no function calls, no arithmetic, no `NOT`, no string
  literals and no wildcard. Quotes, semicolons, comments, brackets, assignment,
  extra operators and trailing tokens are rejected.
- Numbers are inclusive probabilities in `[0, 1]`. `NaN`, `inf`, negative
  numbers, exponents and out-of-range values are rejected. `==`/`!=` compare
  stored probabilities with a 1e-9 floating-point tolerance (including `0`
  and `1`).
- A detector that exists but has no stored observations in the selected run is
  unscored. The CLI returns a helpful error (exit `2`) rather than making a
  hidden API call or pretending every score is zero.

## Evaluation semantics

- Observations are grouped by their source presentation timestamp (`pts_ms`)
  within one run. All conjuncts in a comparison expression are evaluated at the
  same timestamp; scores at neighbouring timestamps are never mixed.
- `probability` is the model's P(yes) (the Decisions `noul` value), separate
  from `confidence`. Only `probability` is queried.
- Missing, `null` or malformed probabilities are **unknown**. A comparison with
  an unknown operand is unknown; `!=` with an unknown operand is unknown, not
  true. An expression matches only when it evaluates to **true**.
- Boolean evaluation is three-valued (Kleene): `false AND unknown` is false;
  `true AND unknown` is unknown; `true OR unknown` is true; `false OR unknown`
  is unknown. Only true matches are returned.
- If the same detector has more than one numeric observation at the same
  timestamp in a run (for example an overlapping refinement sample), the mean
  of the numeric values is used; unknown observations are ignored for the mean
  unless all are unknown. The contributing value returned in the result is the
  value actually used by the comparison.
- Results are ordered by timestamp, then run ID. The default run is the latest
  completed/available run for the project; `GET /v1/projects/{id}/observations`
  accepts `run_id` and the Python API can filter by run.
- `scores` in each match contains the contributing detector values referenced
  by the query at that timestamp.

## Padding and intervals

`--before` and `--after` accept `500ms`, `5s`, `2m` or a bare millisecond
integer. The default is `0` (no padding); the PRD example passes
`--before 5s --after 3s` explicitly when context is wanted. For each matching
timestamp, TakeFork expands to
`[pts_ms - before, pts_ms + after)`, clamped to the project's included spans.
Excluded/trimmed spans are never re-included. Intersecting or adjacent expanded
ranges are merged. The matches array always lists the original true timestamps;
the intervals array lists the merged exportable context.

## Output

`--format json` writes a single JSON document to stdout (progress and errors go
to stderr) matching `QueryResponse`:

```json
{
  "schema_version": 1,
  "project_id": "sample",
  "query": "error >= 0.85",
  "run_id": "sample-fixture",
  "before_ms": 0,
  "after_ms": 0,
  "matches": [
    {"pts_ms": 10000, "run_id": "sample-fixture", "scores": {"error": 0.98}},
    {"pts_ms": 11000, "run_id": "sample-fixture", "scores": {"error": 0.97}},
    {"pts_ms": 12000, "run_id": "sample-fixture", "scores": {"error": 0.96}},
    {"pts_ms": 13000, "run_id": "sample-fixture", "scores": {"error": 0.96}}
  ],
  "intervals": []
}
```

This is the real output of the canonical offline fixture (hand-labeled scores;
no provider call). With the default zero padding, matches have no expanded
intervals; add `--before`/`--after` (for example `--before 5s --after 3s`) to get
merged context intervals clamped to included spans. `--format table` (default)
prints a compact human summary. Zero matches is a
successful query: exit `0`, with empty `matches` and `intervals`.

## Errors and exit codes

| Exit | Meaning |
|---|---|
| `0` | Query evaluated (including zero matches) |
| `2` | Unknown project/detector, malformed query or duration, or an unscored detector |
| `3` | Local dependency unavailable (for example the database cannot be read) |

Queries read the local SQLite cache/observations only. Changing a threshold in
a query never re-runs inference and never spends provider budget.
