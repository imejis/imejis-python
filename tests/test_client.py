from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Union
from urllib.parse import quote

import httpx
import pytest

import imejis
from imejis import (
    AsyncImejis,
    AuthenticationError,
    BulkItem,
    Imejis,
    ImejisConfigError,
    ImejisError,
    NotFoundError,
    RateLimitError,
    TimeoutError,
)

PNG = b"\x89PNG"
DESIGN_ID = "6650f1c2a1b2c3d4e5f60718"
CONFIG = {
    "render": "https://render.imejis.io/v1/etpd-V1CzPXpw",
    "data": {
        "pure": {
            "headline": {"text": "Hello", "color": "#000000"},
            "logo": {"image": "https://example.com/logo.png"},
            "chart": {"data": [1, 2], "show": True, "size": 3},
        }
    },
    "variations": [
        {"id": "master", "name": "Master", "dimensions": {"width": 1200, "height": 630}},
        {"id": "story", "name": "Story", "dimensions": {"width": 1080, "height": 1920}},
    ],
}

Handler = Callable[[httpx.Request], httpx.Response]


class Router:
    """A MockTransport handler answering by ``METHOD host/path``, recording requests."""

    def __init__(self, routes: Dict[str, Union[Handler, List[Handler]]]) -> None:
        self.routes = routes
        self.calls: List[httpx.Request] = []
        self.counts: Dict[str, int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        key = f"{request.method} {request.url.host}{request.url.path}"
        route = self.routes.get(key)
        if route is None:
            raise AssertionError(f"unexpected {key}")
        n = self.counts[key] = self.counts.get(key, 0) + 1
        handler = route[min(n, len(route)) - 1] if isinstance(route, list) else route
        return handler(request)

    def body(self, i: int) -> Any:
        return json.loads(self.calls[i].content)


def ok_json(body: Any, status: int = 200, headers: Dict[str, str] | None = None) -> Handler:
    return lambda _r: httpx.Response(status, json=body, headers=headers or {})


def ok_bytes(data: bytes = PNG, headers: Dict[str, str] | None = None) -> Handler:
    return lambda _r: httpx.Response(200, content=data, headers=headers or {"content-type": "image/png"})


def client(router: Router, **kw: Any) -> Imejis:
    return Imejis(http_client=httpx.Client(transport=httpx.MockTransport(router)), **kw)


@pytest.fixture(autouse=True)
def no_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("IMEJIS_API_KEY", raising=False)
    monkeypatch.delenv("IMEJIS_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr("imejis._client.time.sleep", lambda _s: None)


def test_needs_credentials() -> None:
    with pytest.raises(ImejisConfigError):
        Imejis()


def test_reads_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("IMEJIS_API_KEY", "env-key")
    r = Router({"POST render.imejis.io/v1/abc": ok_bytes()})
    client(r).render("abc")
    assert r.calls[0].headers["dma-api-key"] == "env-key"


def test_render_bytes() -> None:
    warnings = quote(json.dumps(['"nope" matched no layer']))
    r = Router(
        {
            "POST render.imejis.io/v1/etpd-V1CzPXpw": ok_bytes(
                PNG, {"content-type": "image/jpeg", "x-dma-warnings": warnings}
            )
        }
    )
    image = client(r, api_key="k1").render(
        "etpd-V1CzPXpw", {"headline.text": "Hi", "logo": {"image": "u"}}, format="jpeg", quality=80, size="story"
    )
    assert image.data == PNG
    assert image.content_type == "image/jpeg"
    assert image.format == "jpeg"
    assert image.warnings == ['"nope" matched no layer']
    call = r.calls[0]
    assert call.headers["dma-api-key"] == "k1"
    assert "authorization" not in call.headers
    assert dict(call.url.params) == {"delivery": "stream", "format": "jpeg", "quality": "80", "variation": "story"}
    assert r.body(0) == {"headline.text": "Hi", "logo": {"image": "u"}}


def test_render_save(tmp_path: Any) -> None:
    r = Router({"POST render.imejis.io/v1/abc": ok_bytes()})
    image = client(r, api_key="k").render("abc")
    image.save(str(tmp_path / "x.png"))
    assert (tmp_path / "x.png").read_bytes() == PNG
    assert image.format == "png"


def test_rejects_render_options_in_overrides_and_bad_values() -> None:
    r = Router({})
    c = client(r, api_key="k")
    with pytest.raises(ImejisConfigError, match="render option"):
        c.render("abc", {"format": "jpeg"})
    with pytest.raises(ImejisConfigError, match="format"):
        c.render("abc", format="gif")  # type: ignore[arg-type]
    with pytest.raises(ImejisConfigError, match="quality"):
        c.render("abc", quality=0)
    with pytest.raises(ImejisConfigError, match="expires_in"):
        c.render_signed_url("abc", expires_in=99999)
    assert r.calls == []


def test_hosted_and_signed_urls() -> None:
    r = Router(
        {
            "POST render.imejis.io/v1/abc": [
                ok_json({"success": True, "url": "https://cdn/x.png", "format": "png", "file": {"size": 12}}),
                ok_json({"success": True, "url": "https://signed/x", "expiresAt": "2026-12-02T14:00:00Z"}),
            ]
        }
    )
    c = client(r, api_key="k")
    hosted = c.render_to_url("abc", {"a.text": "b"})
    assert (hosted.url, hosted.size, hosted.expires_at) == ("https://cdn/x.png", 12, None)
    assert r.calls[0].url.params["delivery"] == "hosted"
    assert "expiresIn" not in r.calls[0].url.params
    signed = c.render_signed_url("abc", expires_in=30)
    assert signed.expires_at == "2026-12-02T14:00:00Z"
    assert r.calls[1].url.params["delivery"] == "signed"
    assert r.calls[1].url.params["expiresIn"] == "30"


def test_access_token_fetches_key_once_and_resolves_render_code() -> None:
    r = Router(
        {
            "GET api.imejis.io/settings/api-keys": ok_json(
                {
                    "docs": [
                        {"name": "Old", "key": "old", "active": False},
                        {"name": "Zapier", "key": "zk", "active": True},
                    ]
                }
            ),
            f"GET api.imejis.io/designs/v2/{DESIGN_ID}/config": ok_json(CONFIG),
            "POST render.imejis.io/v1/etpd-V1CzPXpw": ok_bytes(),
        }
    )
    c = client(r, access_token="tok")
    c.render(DESIGN_ID)
    c.render(DESIGN_ID)
    assert [f"{x.method} {x.url.path}" for x in r.calls] == [
        f"GET /designs/v2/{DESIGN_ID}/config",
        "GET /settings/api-keys",
        "POST /v1/etpd-V1CzPXpw",
        "POST /v1/etpd-V1CzPXpw",
    ]
    assert r.calls[0].headers["authorization"] == "Bearer tok"
    assert r.calls[2].headers["dma-api-key"] == "zk"


def test_creates_a_render_key_when_none() -> None:
    r = Router(
        {
            "GET api.imejis.io/settings/api-keys": ok_json({"docs": []}),
            "POST api.imejis.io/settings/api-keys/create": ok_json({"name": "imejis SDK", "key": "new"}),
            "POST render.imejis.io/v1/abc": ok_bytes(),
        }
    )
    client(r, access_token="tok").render("abc")
    assert r.body(1) == {"name": "imejis SDK"}
    assert r.calls[2].headers["dma-api-key"] == "new"


def test_api_key_cannot_list() -> None:
    with pytest.raises(ImejisConfigError, match="access_token"):
        client(Router({}), api_key="k").designs.list()


def page(docs: List[Dict[str, Any]], n: int, more: bool) -> Handler:
    return ok_json({"docs": docs, "page": n, "hasNextPage": more, "totalDocs": 3})


def test_list_search_iterate() -> None:
    r = Router(
        {
            "GET api.imejis.io/designs/v2": [
                page(
                    [
                        {
                            "_id": "a1",
                            "name": "Summer sale banner",
                            "designId": "c1",
                            "dimension": {"width": 10, "height": 5},
                        },
                        {"_id": "a2", "name": "Blog"},
                    ],
                    1,
                    True,
                ),
                page([{"_id": "a3", "name": "summer sale"}], 2, False),
            ]
        }
    )
    c = client(r, access_token="t")
    first = c.designs.list(page=1, limit=10)
    assert first.designs[0].render_code == "c1"
    assert first.designs[0].width == 10
    assert first.has_next_page and first.total == 3
    assert r.calls[0].url.params["$limit"] == "10"
    r.counts.clear()
    assert [d.id for d in c.designs.search("Summer Sale")] == ["a3", "a1"]
    r.counts.clear()
    assert [d.id for d in c.designs.iterate()] == ["a1", "a2", "a3"]


def test_config_fields_and_sizes() -> None:
    r = Router({f"GET api.imejis.io/designs/v2/{DESIGN_ID}/config": ok_json(CONFIG)})
    config = client(r, access_token="t").designs.config(DESIGN_ID)
    assert config.render_code == "etpd-V1CzPXpw"
    kinds = {f.key: f.kind for f in config.fields}
    assert kinds == {
        "headline.text": "text",
        "headline.color": "color",
        "logo.image": "image",
        "chart.data": "json",
        "chart.show": "boolean",
        "chart.size": "number",
    }
    assert [f.key for f in config.fields][:3] == ["headline.text", "logo.image", "chart.data"]
    assert next(f for f in config.fields if f.key == "chart.data").default_value == "[1,2]"
    assert [s.id for s in config.sizes] == ["master", "story"]


def test_all_sizes() -> None:
    r = Router(
        {
            f"GET api.imejis.io/designs/v2/{DESIGN_ID}/config": ok_json(CONFIG),
            "GET api.imejis.io/settings/api-keys": ok_json(
                {"docs": [{"name": "imejis SDK", "key": "sk", "active": True}]}
            ),
            "POST render.imejis.io/bulk": ok_json(
                {
                    "success": True,
                    "results": [
                        {
                            "index": 0,
                            "designId": "etpd-V1CzPXpw",
                            "variation": "master",
                            "success": True,
                            "url": "https://cdn/m.png",
                            "format": "png",
                        },
                        {
                            "index": 1,
                            "designId": "etpd-V1CzPXpw",
                            "variation": "story",
                            "success": False,
                            "error": "boom",
                        },
                    ],
                }
            ),
        }
    )
    res = client(r, access_token="t").render_all_sizes(DESIGN_ID, {"headline.text": "Hi"})
    assert r.body(-1) == {
        "designId": "etpd-V1CzPXpw",
        "variations": ["master", "story"],
        "overrides": {"headline.text": "Hi"},
        "delivery": "hosted",
    }
    assert (res.succeeded, res.failed) == (1, 1)
    assert res.results[0].ok and res.results[0].url == "https://cdn/m.png"
    assert not res.results[1].ok and res.results[1].error == "boom"


def test_all_sizes_with_api_key_asks_for_all() -> None:
    r = Router({"POST render.imejis.io/bulk": ok_json({"success": True, "results": []})})
    client(r, api_key="k").render_all_sizes("abc", delivery="signed", expires_in=5)
    assert r.body(0) == {
        "designId": "abc",
        "variations": "all",
        "overrides": {},
        "delivery": "signed",
        "expiresIn": 5,
    }


def test_bulk_signed() -> None:
    r = Router(
        {
            "POST render.imejis.io/bulk": ok_json(
                {
                    "success": True,
                    "results": [{"index": 0, "designId": "a", "success": True, "url": "u", "expiresAt": "e"}],
                }
            )
        }
    )
    res = client(r, api_key="k").render_bulk(
        [BulkItem(design="a", overrides={"x.text": "1"}, size="story", filename="one")],
        delivery="signed",
        expires_in=15,
        format="jpeg",
    )
    assert r.body(0) == {
        "items": [{"designId": "a", "variation": "story", "overrides": {"x.text": "1"}, "filename": "one"}],
        "delivery": "signed",
        "format": "jpeg",
        "expiresIn": 15,
    }
    assert res.results[0].expires_at == "e"


def test_bulk_accepts_dicts_and_caps_at_25() -> None:
    r = Router({"POST render.imejis.io/bulk": ok_json({"success": True, "results": []})})
    client(r, api_key="k").render_bulk([{"design": "a"}])
    assert r.body(0)["items"] == [{"designId": "a", "overrides": {}}]
    with pytest.raises(ImejisConfigError, match="at most 25"):
        client(r, api_key="k").render_bulk([{"design": "a"}] * 26)


@pytest.mark.parametrize(
    "status,body,err",
    [
        (401, {"error": True, "message": "Invalid API key"}, AuthenticationError),
        (404, {"error": True, "message": "nope"}, NotFoundError),
        (429, {"error": True, "message": "Render quota exceeded"}, RateLimitError),
    ],
)
def test_typed_errors_without_retry(status: int, body: Any, err: type) -> None:
    r = Router({"POST render.imejis.io/v1/abc": ok_json(body, status, {"x-request-id": "r1"})})
    with pytest.raises(err) as info:
        client(r, api_key="k").render("abc")
    assert isinstance(info.value, ImejisError)
    assert info.value.status == status
    assert info.value.request_id == "r1"
    assert len(r.calls) == 1


def test_retries_5xx_and_network_errors() -> None:
    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("reset")

    r = Router({"POST render.imejis.io/v1/abc": [ok_json({}, 503), boom, ok_bytes()]})
    assert client(r, api_key="k").render("abc").data == PNG
    assert len(r.calls) == 3


def test_retries_429_with_retry_after() -> None:
    r = Router({"POST render.imejis.io/v1/abc": [ok_json({}, 429, {"retry-after": "1"}), ok_bytes()]})
    client(r, api_key="k").render("abc")
    assert len(r.calls) == 2


def test_gives_up_and_times_out() -> None:
    r = Router({"POST render.imejis.io/v1/abc": ok_json({}, 500)})
    with pytest.raises(ImejisError) as info:
        client(r, api_key="k", max_retries=0).render("abc")
    assert info.value.status == 500

    def slow(_r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(TimeoutError):
        client(Router({"POST render.imejis.io/v1/abc": slow}), api_key="k", max_retries=0).render("abc")


def test_soft_failure() -> None:
    r = Router({"GET api.imejis.io/designs/v2": ok_json({"success": False, "message": "Verify your email first"})})
    with pytest.raises(ImejisError, match="Verify your email first"):
        client(r, access_token="t").designs.list()


async def test_async_client() -> None:
    r = Router(
        {
            f"GET api.imejis.io/designs/v2/{DESIGN_ID}/config": ok_json(CONFIG),
            "GET api.imejis.io/settings/api-keys": ok_json(
                {"docs": [{"name": "imejis SDK", "key": "sk", "active": True}]}
            ),
            "POST render.imejis.io/v1/etpd-V1CzPXpw": ok_bytes(),
            "GET api.imejis.io/designs/v2": [
                page([{"_id": "a1", "name": "A"}], 1, True),
                page([{"_id": "a2", "name": "B"}], 2, False),
            ],
        }
    )
    async with AsyncImejis(access_token="t", http_client=httpx.AsyncClient(transport=httpx.MockTransport(r))) as c:
        image = await c.render(DESIGN_ID, {"headline.text": "Hi"})
        assert image.data == PNG
        assert [f.key for f in await c.designs.fields(DESIGN_ID)][0] == "headline.text"
        assert [d.id async for d in c.designs.iterate()] == ["a1", "a2"]


def test_version_is_in_changelog() -> None:
    from pathlib import Path

    changelog = (Path(__file__).parent.parent / "CHANGELOG.md").read_text()
    assert f"## {imejis.__version__}" in changelog
