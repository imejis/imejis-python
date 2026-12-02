"""The sync (:class:`Imejis`) and async (:class:`AsyncImejis`) clients.

Both drive the same operations from ``_base.py``; they differ only in how a
request is sent.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, AsyncIterator, Dict, Generator, Iterator, List, Mapping, Optional, Sequence, TypeVar, Union

import httpx

from . import _core as core
from ._base import (
    DEFAULT_MAX_RETRIES,
    DEFAULT_RENDER_KEY_NAME,
    DEFAULT_TIMEOUT,
    BaseClient,
    _Request,
    _Response,
    backoff_seconds,
    finish,
    retry_after_seconds,
    should_retry,
)
from ._errors import ConnectionError, TimeoutError
from ._types import (
    BulkItem,
    BulkResponse,
    Delivery,
    DesignConfig,
    DesignPage,
    DesignSummary,
    FieldSpec,
    Overrides,
    RenderedImage,
    RenderFormat,
    SizeVariation,
    StoredRender,
)

T = TypeVar("T")


def _httpx_kwargs(client: BaseClient, req: _Request) -> Dict[str, Any]:
    headers = {
        "accept": "application/json" if req.expect == "json" else "*/*",
        "user-agent": client._user_agent,
        **req.headers,
    }
    kwargs: Dict[str, Any] = {"headers": headers}
    if req.params:
        kwargs["params"] = req.params
    if req.json is not None:
        kwargs["json"] = req.json
    return kwargs


def _network_error(exc: Exception, timeout: float) -> Exception:
    if isinstance(exc, httpx.TimeoutException):
        return TimeoutError(f"imejis did not answer within {timeout} s.")
    return ConnectionError(f"Could not reach imejis: {exc}")


# ── sync ─────────────────────────────────────────────────────────────────────


class Designs:
    """Design listing, search and fields. These need an access token."""

    def __init__(self, client: "Imejis") -> None:
        self._c = client

    def list(self, *, page: int = 1, limit: int = core.MAX_PAGE_SIZE) -> DesignPage:
        """One page of designs, newest first."""
        return self._c._run(self._c._op_list(page, limit))

    def iterate(self, *, page_size: int = core.MAX_PAGE_SIZE) -> Iterator[DesignSummary]:
        """Every design, fetched page by page."""
        page = 1
        while True:
            result = self.list(page=page, limit=page_size)
            yield from result.designs
            if not result.has_next_page or not result.designs:
                return
            page += 1

    def search(self, query: str, *, max_pages: int = 10, limit: int = 25) -> List[DesignSummary]:
        """Designs whose name contains ``query`` (case-insensitive), exact matches first."""
        return self._c._run(self._c._op_search(query, max_pages, limit))

    def config(self, design_id: str) -> DesignConfig:
        """A design's render code, editable fields and sizes."""
        return self._c._run(self._c._op_config(design_id))

    def fields(self, design_id: str) -> List[FieldSpec]:
        """The fields a render can override, text fields first."""
        return self.config(design_id).fields

    def sizes(self, design_id: str) -> List[SizeVariation]:
        """The design's sizes, ``master`` first; empty for a single-size design."""
        return self.config(design_id).sizes


class Imejis(BaseClient):
    """The imejis client.

    >>> from imejis import Imejis
    >>> imejis = Imejis(api_key="...")
    >>> image = imejis.render("etpd-V1CzPXpw", {"title.text": "Hello"})
    >>> image.save("hello.png")
    """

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
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            access_token=access_token,
            render_key_name=render_key_name,
            base_url=base_url,
            render_base_url=render_base_url,
            timeout=timeout,
            max_retries=max_retries,
        )
        self._owns_http = http_client is None
        self._http = http_client or httpx.Client(timeout=timeout)
        self.designs = Designs(self)

    def close(self) -> None:
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "Imejis":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def _send(self, req: _Request) -> _Response:
        attempt = 0
        while True:
            try:
                r = self._http.request(req.method, req.url, **_httpx_kwargs(self, req))
            except httpx.TransportError as exc:
                if attempt < self._max_retries:
                    attempt += 1
                    time.sleep(backoff_seconds(attempt))
                    continue
                raise _network_error(exc, self._timeout) from exc
            if r.status_code >= 400 and attempt < self._max_retries and should_retry(r.status_code, r.headers):
                attempt += 1
                time.sleep(retry_after_seconds(r.headers) or backoff_seconds(attempt))
                continue
            return finish(req, r.status_code, r.headers, r.content)

    def _run(self, op: Generator[_Request, _Response, T]) -> T:
        try:
            req = next(op)
            while True:
                req = op.send(self._send(req))
        except StopIteration as done:
            result: T = done.value
            return result

    def profile(self) -> Dict[str, Any]:
        """The signed-in person (needs an access token). A cheap connection test."""
        return self._run(self._op_profile())

    def render(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        size: Optional[str] = None,
    ) -> RenderedImage:
        """Render a design and return the image bytes. Nothing is stored.

        ``design`` is the render code (or, with an access token, the design id).
        """
        return self._run(self._op_render(design, overrides, format, quality, size))

    def render_to_url(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        size: Optional[str] = None,
    ) -> StoredRender:
        """Render, store publicly on imejis and return a permanent URL."""
        return self._run(self._op_render_stored(design, overrides, "hosted", format, quality, size, None))

    def render_signed_url(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        expires_in: Optional[int] = None,
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        size: Optional[str] = None,
    ) -> StoredRender:
        """Render, store privately and return a signed URL that expires (minutes, default 60)."""
        return self._run(self._op_render_stored(design, overrides, "signed", format, quality, size, expires_in))

    def render_all_sizes(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        sizes: Optional[Sequence[str]] = None,
        delivery: Delivery = "hosted",
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        expires_in: Optional[int] = None,
    ) -> BulkResponse:
        """Render one design in several sizes with the same values; one URL per size.

        Without ``sizes``, renders the main size plus every other size of the design.
        """
        return self._run(self._op_all_sizes(design, overrides, sizes, delivery, format, quality, expires_in))

    def render_bulk(
        self,
        items: Sequence[Union[BulkItem, Mapping[str, Any]]],
        *,
        delivery: Delivery = "hosted",
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        expires_in: Optional[int] = None,
    ) -> BulkResponse:
        """Render up to 25 items in one call, each stored and returned as a URL, in input order."""
        return self._run(self._op_bulk(items, delivery, format, quality, expires_in))


# ── async ────────────────────────────────────────────────────────────────────


class AsyncDesigns:
    """Async design listing, search and fields. These need an access token."""

    def __init__(self, client: "AsyncImejis") -> None:
        self._c = client

    async def list(self, *, page: int = 1, limit: int = core.MAX_PAGE_SIZE) -> DesignPage:
        return await self._c._run(self._c._op_list(page, limit))

    async def iterate(self, *, page_size: int = core.MAX_PAGE_SIZE) -> AsyncIterator[DesignSummary]:
        page = 1
        while True:
            result = await self.list(page=page, limit=page_size)
            for design in result.designs:
                yield design
            if not result.has_next_page or not result.designs:
                return
            page += 1

    async def search(self, query: str, *, max_pages: int = 10, limit: int = 25) -> List[DesignSummary]:
        return await self._c._run(self._c._op_search(query, max_pages, limit))

    async def config(self, design_id: str) -> DesignConfig:
        return await self._c._run(self._c._op_config(design_id))

    async def fields(self, design_id: str) -> List[FieldSpec]:
        return (await self.config(design_id)).fields

    async def sizes(self, design_id: str) -> List[SizeVariation]:
        return (await self.config(design_id)).sizes


class AsyncImejis(BaseClient):
    """The async imejis client. Same methods as :class:`Imejis`, awaited."""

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
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        super().__init__(
            api_key=api_key,
            access_token=access_token,
            render_key_name=render_key_name,
            base_url=base_url,
            render_base_url=render_base_url,
            timeout=timeout,
            max_retries=max_retries,
        )
        self._owns_http = http_client is None
        self._http = http_client or httpx.AsyncClient(timeout=timeout)
        self.designs = AsyncDesigns(self)

    async def aclose(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "AsyncImejis":
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self.aclose()

    async def _send(self, req: _Request) -> _Response:
        attempt = 0
        while True:
            try:
                r = await self._http.request(req.method, req.url, **_httpx_kwargs(self, req))
            except httpx.TransportError as exc:
                if attempt < self._max_retries:
                    attempt += 1
                    await asyncio.sleep(backoff_seconds(attempt))
                    continue
                raise _network_error(exc, self._timeout) from exc
            if r.status_code >= 400 and attempt < self._max_retries and should_retry(r.status_code, r.headers):
                attempt += 1
                await asyncio.sleep(retry_after_seconds(r.headers) or backoff_seconds(attempt))
                continue
            return finish(req, r.status_code, r.headers, r.content)

    async def _run(self, op: Generator[_Request, _Response, T]) -> T:
        try:
            req = next(op)
            while True:
                req = op.send(await self._send(req))
        except StopIteration as done:
            result: T = done.value
            return result

    async def profile(self) -> Dict[str, Any]:
        return await self._run(self._op_profile())

    async def render(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        size: Optional[str] = None,
    ) -> RenderedImage:
        return await self._run(self._op_render(design, overrides, format, quality, size))

    async def render_to_url(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        size: Optional[str] = None,
    ) -> StoredRender:
        return await self._run(self._op_render_stored(design, overrides, "hosted", format, quality, size, None))

    async def render_signed_url(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        expires_in: Optional[int] = None,
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        size: Optional[str] = None,
    ) -> StoredRender:
        return await self._run(self._op_render_stored(design, overrides, "signed", format, quality, size, expires_in))

    async def render_all_sizes(
        self,
        design: str,
        overrides: Optional[Overrides] = None,
        *,
        sizes: Optional[Sequence[str]] = None,
        delivery: Delivery = "hosted",
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        expires_in: Optional[int] = None,
    ) -> BulkResponse:
        return await self._run(self._op_all_sizes(design, overrides, sizes, delivery, format, quality, expires_in))

    async def render_bulk(
        self,
        items: Sequence[Union[BulkItem, Mapping[str, Any]]],
        *,
        delivery: Delivery = "hosted",
        format: Optional[RenderFormat] = None,
        quality: Optional[int] = None,
        expires_in: Optional[int] = None,
    ) -> BulkResponse:
        return await self._run(self._op_bulk(items, delivery, format, quality, expires_in))
