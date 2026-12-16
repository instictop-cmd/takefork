"""Typed errors shared by TakeFork core modules and the store.

All errors carry a stable machine ``code`` and optional structured ``details``
so the API/CLI can map them onto ``ErrorResponse`` and exit codes without
parsing message text.
"""

from __future__ import annotations

from typing import Any


class CoreError(ValueError):
    """Base class for core-logic failures with a stable error code."""

    code: str = "invalid_input"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        self.details: dict[str, Any] = dict(details or {})


class EditError(CoreError):
    """An edit action is invalid for the current review state (HTTP 422)."""

    code = "invalid_edit"


class StaleRevisionError(EditError):
    """A write was attempted against a review revision that is no longer current."""

    code = "stale_revision"

    def __init__(
        self,
        expected_revision: int | None = None,
        current_revision: int | None = None,
        *,
        message: str | None = None,
    ) -> None:
        self.expected_revision = expected_revision
        self.current_revision = current_revision
        details: dict[str, Any] = {}
        if expected_revision is not None:
            details["expected_revision"] = expected_revision
        if current_revision is not None:
            details["current_revision"] = current_revision
        if message is None:
            message = (
                f"review revision {expected_revision} is stale; "
                f"current revision is {current_revision}"
            )
        super().__init__(message, code="stale_revision", details=details)


class QueryError(CoreError):
    """Base class for restricted query language errors (CLI exit 2)."""

    code = "invalid_query"


class QueryParseError(QueryError):
    """Syntax or grammar error in a query expression."""

    code = "invalid_query"

    def __init__(
        self,
        message: str,
        *,
        position: int | None = None,
        query: str | None = None,
    ) -> None:
        details: dict[str, Any] = {}
        if position is not None:
            details["position"] = position
        if query is not None:
            details["query"] = query
        self.position = position
        super().__init__(message, code="invalid_query", details=details)


class UnknownDetectorError(QueryError):
    """A query referenced a detector id outside the available pack."""

    code = "unknown_detector"

    def __init__(self, identifier: str, available: list[str] | tuple[str, ...]) -> None:
        self.identifier = identifier
        self.available = list(available)
        listing = ", ".join(self.available) if self.available else "(none)"
        super().__init__(
            f"unknown detector id '{identifier}'; available detectors: {listing}",
            code="unknown_detector",
            details={"identifier": identifier, "available": self.available},
        )


class UnscoredDetectorError(QueryError):
    """A query referenced a detector that has no stored scores for this run."""

    code = "unscored_detector"

    def __init__(self, identifiers: list[str], run_id: str | None = None) -> None:
        self.identifiers = list(identifiers)
        self.run_id = run_id
        names = ", ".join(self.identifiers)
        where = f" in run '{run_id}'" if run_id else ""
        super().__init__(
            f"detector(s) {names} have no stored observations{where}; "
            "score them in an analysis run first (query never calls the provider)",
            code="unscored_detector",
            details={"detectors": list(self.identifiers), "run_id": run_id},
        )


class DurationParseError(QueryError):
    """A duration argument such as ``--before 5s`` could not be parsed."""

    code = "invalid_duration"


class ScoringError(CoreError):
    """Invalid scoring input (programming/contract error)."""

    code = "invalid_scoring_input"
