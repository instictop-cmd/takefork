"""Uniform ErrorResponse JSON serialization and exception handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from takefork.service import ServiceError

logger = logging.getLogger(__name__)

MAX_MESSAGE_LENGTH = 400


def _clean_message(message: str) -> str:
    text = " ".join(str(message).split())
    if len(text) > MAX_MESSAGE_LENGTH:
        text = text[: MAX_MESSAGE_LENGTH - 1] + "…"
    return text or "Request failed."


def error_response(
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": _clean_message(message)}}
    if details:
        body["error"]["details"] = details
    response_headers = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}
    if headers:
        response_headers.update(headers)
    return JSONResponse(status_code=status_code, content=body, headers=response_headers)


def _status_defaults(status_code: int) -> tuple[str, str]:
    mapping = {
        400: ("invalid_input", "Bad request."),
        401: ("unauthorized", "Authentication required."),
        403: ("forbidden", "Forbidden."),
        404: ("not_found", "Not found."),
        405: ("method_not_allowed", "Method not allowed."),
        409: ("conflict", "Conflict."),
        413: ("payload_too_large", "Request is too large."),
        415: ("unsupported_media", "Unsupported media type."),
        422: ("invalid_input", "Invalid request input."),
        429: ("rate_limited", "Too many requests."),
    }
    if status_code in mapping:
        return mapping[status_code]
    if status_code >= 500:
        return ("internal_error", "An unexpected error occurred.")
    return ("http_error", "Request failed.")


def _sanitized_validation_errors(exc: RequestValidationError) -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    for item in exc.errors()[:20]:
        loc = ".".join(str(part) for part in item.get("loc", ()))[:120]
        msg = _clean_message(str(item.get("msg", "invalid value")))
        errors.append({"loc": loc, "message": msg})
    return errors


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServiceError)
    async def _handle_service_error(_request: Request, exc: ServiceError) -> JSONResponse:
        status = exc.status if 400 <= int(exc.status) <= 599 else 400
        return error_response(status, exc.code, exc.message, exc.details)

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = _sanitized_validation_errors(exc)
        message = "Invalid request input."
        if errors:
            first = errors[0]
            where = f" ({first['loc']})" if first["loc"] else ""
            message = f"Invalid request input{where}: {first['message']}"
        return error_response(422, "invalid_input", message, {"errors": errors})

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code, message = _status_defaults(int(exc.status_code))
        headers: dict[str, str] = {}
        if exc.headers:
            # Only forward headers that are safe and useful (e.g. ``Allow``).
            if "allow" in exc.headers:
                headers["Allow"] = str(exc.headers["allow"])
        return error_response(int(exc.status_code), code, message, headers=headers)

    @app.exception_handler(Exception)
    async def _handle_unexpected(_request: Request, exc: Exception) -> JSONResponse:
        # Log only the exception type: never values, bodies, paths or keys.
        logger.error("unhandled API error: %s", type(exc).__name__)
        return error_response(500, "internal_error", "An unexpected error occurred.")
