"""Every failure is an :class:`ImejisError`; subclasses name the common cases."""

from __future__ import annotations

from typing import Any, Optional

from ._core import describe_api_failure, server_message


class ImejisError(Exception):
    def __init__(
        self,
        message: str,
        *,
        status: Optional[int] = None,
        body: Any = None,
        request_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.body = body
        self.request_id = request_id


class ImejisConfigError(ImejisError, ValueError):
    """The SDK was used wrongly (no credentials, a bad argument)."""


class BadRequestError(ImejisError):
    """400: imejis rejected the request."""


class AuthenticationError(ImejisError):
    """401: the API key or access token is missing, wrong or expired."""


class PermissionDeniedError(ImejisError):
    """403: the credentials cannot use this resource."""


class NotFoundError(ImejisError):
    """404: no such design, or it belongs to another workspace."""


class GoneError(ImejisError):
    """410: the design was made in the retired editor."""


class RateLimitError(ImejisError):
    """429: the render quota is used up, or too many requests."""


class InternalServerError(ImejisError):
    """5xx: imejis failed. The SDK already retried."""


class ConnectionError(ImejisError):  # noqa: A001 - mirrors the HTTP layer's name
    """The request never got a response."""


class TimeoutError(ConnectionError):  # noqa: A001
    """The request took longer than ``timeout``."""


def error_from_response(status: int, body: Any, request_id: Optional[str] = None) -> ImejisError:
    detail = server_message(body)
    kw = {"status": status, "body": body, "request_id": request_id}
    if status == 400:
        return BadRequestError(detail or describe_api_failure(status, body), **kw)
    if status == 401:
        msg = (
            detail
            if detail and detail != "Unauthorized"
            else "imejis rejected the credentials. Check the API key or access token."
        )
        return AuthenticationError(msg, **kw)
    if status == 403:
        return PermissionDeniedError(describe_api_failure(status, body), **kw)
    if status == 404:
        return NotFoundError(describe_api_failure(status, body), **kw)
    if status == 410:
        return GoneError(describe_api_failure(status, body), **kw)
    if status == 429:
        return RateLimitError(describe_api_failure(status, body), **kw)
    if status >= 500:
        return InternalServerError(detail or describe_api_failure(status, body), **kw)
    return ImejisError(describe_api_failure(status, body), **kw)
