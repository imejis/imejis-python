"""The client's logic, written once.

Each operation is a generator that yields :class:`_Request` objects and gets a
:class:`_Response` back for each, then returns its result. The sync and async
clients only differ in how they send a request (see ``_client.py``), so every
rule (render-key lookup, render-code resolution, validation, parsing) lives
here, once.
"""

from __future__ import annotations

import json
import os
import random
import re
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from time import time
from typing import Any, Dict, Generator, List, Mapping, Optional, Sequence, TypeVar, Union
from urllib.parse import unquote

from . import _core as core
from ._errors import ImejisConfigError, ImejisError, error_from_response
from ._types import (
    BulkItem,
    BulkResponse,
    BulkResult,
    DesignConfig,
    DesignPage,
    DesignSummary,
    Overrides,
    RenderedImage,
    StoredRender,
)
from ._version import __version__

DEFAULT_RENDER_KEY_NAME = "imejis SDK"
DEFAULT_TIMEOUT = 60.0
DEFAULT_MAX_RETRIES = 2
_MONGO_ID = re.compile(r"^[a-f0-9]{24}$", re.I)
_RETRY_STATUSES = {408, 409, 500, 502, 503, 504}


@dataclass
class _Request:
    method: str
    url: str
    expect: str = "json"  # or "bytes"
    headers: Dict[str, str] = field(default_factory=dict)
    params: Dict[str, Any] = field(default_factory=dict)
    json: Any = None


@dataclass
class _Response:
    status: int
    headers: Mapping[str, str]
    data: Any


T = TypeVar("T")
Op = Generator[_Request, _Response, T]


def backoff_seconds(attempt: int) -> float:
    """~0.5s, 1s, 2s ... capped at 8s, with jitter."""
    base: float = min(8.0, 0.5 * 2.0 ** (attempt - 1))
    return base * (0.75 + random.random() * 0.5)


def retry_after_seconds(headers: Mapping[str, str]) -> Optional[float]:
    value = headers.get("retry-after")
    if not value:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(value).timestamp() - time()
        except (TypeError, ValueError):
            return None
    return float(min(max(seconds, 0.0), 60.0))


def should_retry(status: int, headers: Mapping[str, str]) -> bool:
    """A 429 retries only with Retry-After: a spent render quota is a 429 too."""
    if status in _RETRY_STATUSES:
        return True
    return status == 429 and retry_after_seconds(headers) is not None


def parse_body(content: bytes) -> Any:
    if not content:
        return None
    try:
        return json.loads(content)
    except ValueError:
        return content.decode("utf-8", "replace")


def finish(req: _Request, status: int, headers: Mapping[str, str], content: bytes) -> _Response:
    """Turn a raw response into a :class:`_Response`, or raise the right error."""
    request_id = headers.get("x-request-id")
    if status >= 400:
        raise error_from_response(status, parse_body(content), request_id)
    if req.expect == "bytes":
        return _Response(status, headers, content)
    body = parse_body(content)
    soft = core.soft_failure_message(body)
    if soft:
        raise ImejisError(soft, status=status, body=body, request_id=request_id)
    return _Response(status, headers, body)


def _decode_warnings(header: Optional[str]) -> List[str]:
    if not header:
        return []
    try:
        parsed = json.loads(unquote(header))
    except ValueError:
        return []
    return [w for w in parsed if isinstance(w, str)] if isinstance(parsed, list) else []


def _check(fmt: Optional[str] = None, quality: Optional[int] = None, expires_in: Optional[int] = None) -> None:
    if fmt is not None and fmt not in core.RENDER_FORMATS:
        raise ImejisConfigError(f'format must be one of {", ".join(core.RENDER_FORMATS)}; got "{fmt}".')
    if quality is not None and (
        isinstance(quality, bool) or not isinstance(quality, int) or not core.QUALITY_MIN <= quality <= core.QUALITY_MAX
    ):
        raise ImejisConfigError(
            f"quality must be a whole number from {core.QUALITY_MIN} to {core.QUALITY_MAX}; got {quality!r}."
        )
    if expires_in is not None and (
        isinstance(expires_in, bool)
        or not isinstance(expires_in, int)
        or not 1 <= expires_in <= core.EXPIRES_IN_MAX_MINUTES
    ):
        raise ImejisConfigError(
            f"expires_in must be whole minutes from 1 to {core.EXPIRES_IN_MAX_MINUTES}; got {expires_in!r}."
        )


def _clean_overrides(overrides: Optional[Overrides]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for key, value in (overrides or {}).items():
        if not key or value is None:
            continue
        if key in core.RESERVED_RENDER_KEYS:
            raise ImejisConfigError(
                f'"{key}" is a render option, not a layer override. Pass it as a keyword argument instead.'
            )
        out[key] = value
    return out


def _drop_none(d: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in d.items() if v is not None}


class BaseClient:
    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        access_token: Optional[str] = None,
        render_key_name: str = DEFAULT_RENDER_KEY_NAME,
        base_url: str = core.DEFAULT_API_BASE_URL,
        render_base_url: str = core.DEFAULT_RENDER_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        max_retries: int = DEFAULT_MAX_RETRIES,
    ) -> None:
        self._api_key = api_key or os.environ.get("IMEJIS_API_KEY") or None
        self._access_token = access_token or os.environ.get("IMEJIS_ACCESS_TOKEN") or None
        if not self._api_key and not self._access_token:
            raise ImejisConfigError(
                "Pass api_key (a render key from imejis Settings > API keys) or an OAuth "
                "access_token, or set IMEJIS_API_KEY."
            )
        self._render_key_name = render_key_name
        self._api = core.ApiEndpoints(base_url)
        self._render = core.RenderEndpoints(render_base_url)
        self._timeout = timeout
        self._max_retries = max(0, int(max_retries))
        self._user_agent = f"imejis-python/{__version__}"
        self._render_key: Optional[str] = self._api_key
        self._codes: Dict[str, str] = {}

    # ── plumbing ─────────────────────────────────────────────────────────────

    def _bearer(self) -> Dict[str, str]:
        if not self._access_token:
            raise ImejisConfigError(
                "This call reads your imejis account, which needs an OAuth access_token. An API key only renders."
            )
        return {"authorization": f"Bearer {self._access_token}"}

    def _api_get(self, url: str) -> Op[Any]:
        resp = yield _Request("GET", url, headers=self._bearer())
        return resp.data

    def _op_render_key(self) -> Op[str]:
        if self._render_key:
            return self._render_key
        listing = yield from self._api_get(f"{self._api.api_keys}?$limit=100")
        docs = [d for d in (listing or {}).get("docs") or [] if isinstance(d, dict) and d.get("key")]
        reuse: Optional[Dict[str, Any]] = next(
            (d for d in docs if d.get("name") == self._render_key_name and d.get("active") is not False),
            None,
        ) or next((d for d in docs if d.get("active")), None)
        if reuse:
            key = str(reuse["key"])
        else:
            resp = yield _Request(
                "POST", self._api.api_keys_create, headers=self._bearer(), json={"name": self._render_key_name}
            )
            created = resp.data.get("key") if isinstance(resp.data, dict) else None
            if not isinstance(created, str) or not created:
                raise ImejisError(
                    "imejis could not provide a render key for this account. "
                    "Create an API key in imejis settings and pass it as api_key."
                )
            key = created
        self._render_key = key
        return key

    def _op_render_code(self, design: str) -> Op[str]:
        if not design:
            raise ImejisConfigError("A design render code or id is required.")
        if not _MONGO_ID.match(design) or not self._access_token:
            return design
        if design in self._codes:
            return self._codes[design]
        config = yield from self._op_config(design)
        self._codes[design] = config.render_code
        return config.render_code

    def _render_request(self, key: str, url: str, expect: str, params: Dict[str, Any], body: Any) -> _Request:
        return _Request("POST", url, expect=expect, headers={"dma-api-key": key}, params=_drop_none(params), json=body)

    # ── designs ──────────────────────────────────────────────────────────────

    def _op_list(self, page: int = 1, limit: int = core.MAX_PAGE_SIZE) -> Op[DesignPage]:
        body = yield from self._api_get(self._api.list_designs(page, limit))
        return core.parse_design_page(body)

    def _op_search(self, query: str, max_pages: int, limit: int) -> Op[List[DesignSummary]]:
        wanted = query.strip().lower()
        if not wanted:
            return []
        exact: List[DesignSummary] = []
        partial: List[DesignSummary] = []
        for page in range(1, max_pages + 1):
            result = yield from self._op_list(page)
            for d in result.designs:
                name = d.name.lower()
                if name == wanted:
                    exact.append(d)
                elif wanted in name:
                    partial.append(d)
            if len(exact) + len(partial) >= limit or not result.has_next_page:
                break
        return (exact + partial)[:limit]

    def _op_config(self, design_id: str) -> Op[DesignConfig]:
        if not design_id:
            raise ImejisConfigError("design_id is required.")
        body = yield from self._api_get(self._api.design_config(design_id))
        render = body.get("render") if isinstance(body, dict) else None
        render = render if isinstance(render, str) else None
        return DesignConfig(
            id=design_id,
            render_code=core.render_code_from_url(render, design_id),
            render_url=render,
            fields=core.sort_fields_for_form(core.config_to_fields(body)),
            sizes=core.config_to_variations(body),
        )

    def _op_profile(self) -> Op[Dict[str, Any]]:
        body = yield from self._api_get(self._api.profile)
        return body if isinstance(body, dict) else {}

    # ── rendering ────────────────────────────────────────────────────────────

    def _op_render(
        self,
        design: str,
        overrides: Optional[Overrides],
        fmt: Optional[str],
        quality: Optional[int],
        size: Optional[str],
    ) -> Op[RenderedImage]:
        _check(fmt, quality)
        body = _clean_overrides(overrides)
        code = yield from self._op_render_code(design)
        key = yield from self._op_render_key()
        resp = yield self._render_request(
            key,
            self._render.render(code),
            "bytes",
            {"delivery": "stream", "format": fmt, "quality": quality, "variation": size},
            body,
        )
        content_type = (resp.headers.get("content-type") or core.mime_type_for(fmt)).split(";")[0].strip()
        return RenderedImage(
            data=resp.data,
            content_type=content_type,
            format=fmt or core.format_from_mime(content_type),
            warnings=_decode_warnings(resp.headers.get("x-dma-warnings")),
        )

    def _op_render_stored(
        self,
        design: str,
        overrides: Optional[Overrides],
        delivery: str,
        fmt: Optional[str],
        quality: Optional[int],
        size: Optional[str],
        expires_in: Optional[int],
    ) -> Op[StoredRender]:
        _check(fmt, quality, expires_in)
        body = _clean_overrides(overrides)
        code = yield from self._op_render_code(design)
        key = yield from self._op_render_key()
        resp = yield self._render_request(
            key,
            self._render.render(code),
            "json",
            {
                "delivery": delivery,
                "format": fmt,
                "quality": quality,
                "variation": size,
                "expiresIn": expires_in if delivery == "signed" else None,
            },
            body,
        )
        stored = core.parse_stored_image(resp.data)
        if not stored:
            raise ImejisError("imejis answered without an image URL.", body=resp.data)
        return stored

    def _op_all_sizes(
        self,
        design: str,
        overrides: Optional[Overrides],
        sizes: Optional[Sequence[str]],
        delivery: str,
        fmt: Optional[str],
        quality: Optional[int],
        expires_in: Optional[int],
    ) -> Op[BulkResponse]:
        _check(fmt, quality, expires_in)
        body = _clean_overrides(overrides)
        picked = [s for s in (sizes or []) if s]
        variations: Union[List[str], str]
        if picked:
            code = yield from self._op_render_code(design)
            variations = picked
        elif self._access_token:
            config = yield from self._op_config(design)
            code = config.render_code
            variations = [s.id for s in config.sizes] or ["master"]
        else:
            # The render host expands "all" to master plus each of the design's sizes.
            code = yield from self._op_render_code(design)
            variations = "all"
        if isinstance(variations, list) and len(variations) > core.BULK_MAX_ITEMS:
            raise ImejisConfigError(
                f"Too many sizes: {len(variations)}. One call renders at most {core.BULK_MAX_ITEMS}; pass fewer sizes."
            )
        result = yield from self._op_bulk_post(
            _drop_none(
                {
                    "designId": code,
                    "variations": variations,
                    "overrides": body,
                    "delivery": delivery,
                    "format": fmt,
                    "quality": quality,
                    "expiresIn": expires_in if delivery == "signed" else None,
                }
            )
        )
        return result

    def _op_bulk(
        self,
        items: Sequence[Union[BulkItem, Mapping[str, Any]]],
        delivery: str,
        fmt: Optional[str],
        quality: Optional[int],
        expires_in: Optional[int],
    ) -> Op[BulkResponse]:
        _check(fmt, quality, expires_in)
        if not items:
            raise ImejisConfigError("render_bulk needs at least one item.")
        if len(items) > core.BULK_MAX_ITEMS:
            raise ImejisConfigError(
                f"Too many items: {len(items)}. One call renders at most {core.BULK_MAX_ITEMS}; split the batch."
            )
        resolved = []
        for raw in items:
            item = raw if isinstance(raw, BulkItem) else BulkItem(**dict(raw))
            _check(item.format, item.quality)
            code = yield from self._op_render_code(item.design)
            resolved.append(
                _drop_none(
                    {
                        "designId": code,
                        "variation": item.size,
                        "overrides": _clean_overrides(item.overrides),
                        "format": item.format,
                        "quality": item.quality,
                        "filename": item.filename,
                    }
                )
            )
        result = yield from self._op_bulk_post(
            _drop_none(
                {
                    "items": resolved,
                    "delivery": delivery,
                    "format": fmt,
                    "quality": quality,
                    "expiresIn": expires_in if delivery == "signed" else None,
                }
            )
        )
        return result

    def _op_bulk_post(self, body: Dict[str, Any]) -> Op[BulkResponse]:
        key = yield from self._op_render_key()
        resp = yield self._render_request(key, self._render.bulk, "json", {}, body)
        rows = (resp.data or {}).get("results") or [] if isinstance(resp.data, dict) else []
        results: List[BulkResult] = []
        for i, row in enumerate(r for r in rows if isinstance(r, dict)):
            stored = core.parse_stored_image(row)
            ok = row.get("success") is not False and stored is not None
            results.append(
                BulkResult(
                    index=row["index"] if isinstance(row.get("index"), int) else i,
                    ok=ok,
                    design_id=str(row.get("designId") or ""),
                    size=row.get("variation"),
                    url=stored.url if stored else None,
                    format=stored.format if stored else None,
                    expires_at=stored.expires_at if stored else None,
                    filename=row.get("filename"),
                    error=None if ok else (row.get("error") or "render failed"),
                    warnings=stored.warnings if stored else [],
                )
            )
        succeeded = sum(1 for r in results if r.ok)
        return BulkResponse(results=results, succeeded=succeeded, failed=len(results) - succeeded)


__all__ = ["BaseClient"]
