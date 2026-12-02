"""Pure helpers ported from the shared integrations core (integrations/core).

No I/O here: endpoints, response parsing, field mapping and error wording, kept
in step with the TypeScript core so every imejis integration behaves alike.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from ._types import DesignPage, DesignSummary, FieldSpec, SizeVariation, StoredRender

DEFAULT_API_BASE_URL = "https://api.imejis.io"
DEFAULT_RENDER_BASE_URL = "https://render.imejis.io"

RENDER_FORMATS = ("png", "jpeg", "webp", "pdf")
QUALITY_MIN = 1
QUALITY_MAX = 100
EXPIRES_IN_MAX_MINUTES = 7 * 24 * 60
MAX_PAGE_SIZE = 100
BULK_MAX_ITEMS = 25
RESERVED_RENDER_KEYS = (
    "format",
    "quality",
    "delivery",
    "expiresIn",
    "variation",
    "draft",
    "webhookUrl",
)


def _enc(value: str) -> str:
    return quote(value, safe="")


class ApiEndpoints:
    def __init__(self, base: str = DEFAULT_API_BASE_URL) -> None:
        self.base = base.rstrip("/")

    @property
    def profile(self) -> str:
        return f"{self.base}/auth/buildbase/oauth2/profile"

    def list_designs(self, page: int = 1, limit: int = MAX_PAGE_SIZE) -> str:
        page = max(1, int(page))
        limit = min(MAX_PAGE_SIZE, max(1, int(limit)))
        return f"{self.base}/designs/v2?$page={page}&$limit={limit}"

    def design_config(self, design_id: str) -> str:
        return f"{self.base}/designs/v2/{_enc(design_id)}/config"

    @property
    def api_keys(self) -> str:
        return f"{self.base}/settings/api-keys"

    @property
    def api_keys_create(self) -> str:
        return f"{self.base}/settings/api-keys/create"


class RenderEndpoints:
    def __init__(self, base: str = DEFAULT_RENDER_BASE_URL) -> None:
        self.base = base.rstrip("/")

    def render(self, code: str) -> str:
        return f"{self.base}/v1/{_enc(code)}"

    @property
    def bulk(self) -> str:
        return f"{self.base}/bulk"


# ── designs ──────────────────────────────────────────────────────────────────


def _str(v: Any) -> Optional[str]:
    return v if isinstance(v, str) and v else None


def _dict(v: Any) -> Dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _num(v: Any) -> Optional[float]:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    num: float = v  # typed local: older mypy on 3.9 sees isinstance-narrowed v as Any
    return num


def to_design_summary(raw: Dict[str, Any]) -> Optional[DesignSummary]:
    design_id = _str(raw.get("_id")) or _str(raw.get("id"))
    if not design_id:
        return None
    dims = raw.get("dimension") or raw.get("dimensions") or {}
    if not isinstance(dims, dict):
        dims = {}
    return DesignSummary(
        id=design_id,
        name=_str(raw.get("name")) or "Untitled design",
        render_code=_str(raw.get("designId")) or design_id,
        thumbnail=_str(raw.get("thumbnail")),
        width=_num(dims.get("width")),
        height=_num(dims.get("height")),
        created_at=_str(raw.get("createdAt")),
        updated_at=_str(raw.get("updatedAt")),
    )


def parse_design_page(body: Any) -> DesignPage:
    if isinstance(body, list):
        docs, meta = body, {}
    elif isinstance(body, dict) and isinstance(body.get("docs"), list):
        docs, meta = body["docs"], body
    else:
        docs, meta = [], body if isinstance(body, dict) else {}
    designs = [d for d in (to_design_summary(x) for x in docs if isinstance(x, dict)) if d]
    page = _num(meta.get("page"))
    total = _num(meta.get("totalDocs"))
    return DesignPage(
        designs=designs,
        page=int(page) if page is not None else 1,
        has_next_page=meta.get("hasNextPage") is True,
        total=int(total) if total is not None else None,
    )


# ── fields ───────────────────────────────────────────────────────────────────

_IMAGE_PROPS = {"image", "src"}


def humanise(prop: str) -> str:
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", prop)
    words = re.sub(r"[_-]+", " ", words).strip().lower()
    return words[:1].upper() + words[1:]


def _kind_of(prop: str, value: Any) -> str:
    if prop in _IMAGE_PROPS:
        return "image"
    if isinstance(value, (list, dict)):
        return "json"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if re.search(r"colou?r$", prop, re.I) or re.match(r"colou?r", prop, re.I):
        return "color"
    return "text"


def _help_for(kind: str, layer: str, prop: str) -> str:
    h = humanise(prop).lower()
    if kind == "image":
        return f'Public URL of the image to place in the "{layer}" layer.'
    if kind == "color":
        return f'A CSS color such as #1f2937 or transparent, for "{layer}" {h}.'
    if kind == "json":
        return f'JSON for "{layer}" {h}, e.g. [10, 20, 30]. Leave empty to keep the design\'s value.'
    if kind == "number":
        return f'A number for "{layer}" {h}. Leave empty to keep the design\'s value.'
    if kind == "boolean":
        return f'true or false for "{layer}" {h}.'
    return f'Text for the "{layer}" layer. Leave empty to keep the design\'s value.'


def _default_of(kind: str, value: Any) -> Any:
    import json

    if value is None:
        return None
    if kind == "json":
        text = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
        return None if text in ("[]", "{}") else text
    if isinstance(value, str):
        return value or None
    if isinstance(value, (bool, int, float)):
        return value
    return None


def config_to_fields(config: Any) -> List[FieldSpec]:
    data = config.get("data") if isinstance(config, dict) else None
    pure = data.get("pure") if isinstance(data, dict) else None
    fields: List[FieldSpec] = []
    if not isinstance(pure, dict):
        return fields
    for layer, props in pure.items():
        if not isinstance(props, dict):
            continue
        for prop, value in props.items():
            kind = _kind_of(prop, value)
            fields.append(
                FieldSpec(
                    key=f"{layer}.{prop}",
                    layer=layer,
                    property=prop,
                    label=f"{layer}: {humanise(prop)}",
                    kind=kind,  # type: ignore[arg-type]
                    default_value=_default_of(kind, value),
                    help_text=_help_for(kind, layer, prop),
                )
            )
    return fields


def config_to_variations(config: Any) -> List[SizeVariation]:
    items = config.get("variations") if isinstance(config, dict) else None
    if not isinstance(items, list):
        return []
    out: List[SizeVariation] = []
    for v in items:
        if not isinstance(v, dict):
            continue
        vid = str(v.get("id") or "")
        if not vid:
            continue
        dims = _dict(v.get("dimensions"))
        out.append(
            SizeVariation(
                id=vid,
                name=str(v.get("name") or vid),
                width=_num(dims.get("width")),
                height=_num(dims.get("height")),
            )
        )
    return out


def sort_fields_for_form(fields: List[FieldSpec]) -> List[FieldSpec]:
    """Text and image fields first, then JSON, then styling; stable within each."""

    def rank(f: FieldSpec) -> int:
        if f.kind == "image" or f.property in ("text", "value", "label", "data"):
            return 0
        if f.kind == "json":
            return 1
        return 2

    return sorted(fields, key=rank)


def render_code_from_url(render: Optional[str], fallback: str) -> str:
    if not render:
        return fallback
    parts = [p for p in render.split("?")[0].split("/") if p]
    return parts[-1] if parts else fallback


# ── stored renders ───────────────────────────────────────────────────────────


def parse_stored_image(body: Any) -> Optional[StoredRender]:
    if not isinstance(body, dict):
        return None
    file = _dict(body.get("file"))
    url = _str(body.get("url")) or _str(file.get("publicUrl")) or _str(file.get("url"))
    if not url:
        return None
    size = file.get("size") if isinstance(file.get("size"), (int, float)) else body.get("size")
    fmt = _str(body.get("format")) or _str(file.get("format"))
    warnings = body.get("warnings")
    return StoredRender(
        url=url,
        format=fmt,
        size=int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) else None,
        expires_at=_str(body.get("expiresAt")),
        warnings=[w for w in warnings if isinstance(w, str)] if isinstance(warnings, list) else [],
    )


def mime_type_for(fmt: Optional[str]) -> str:
    return {
        "jpeg": "image/jpeg",
        "jpg": "image/jpeg",
        "webp": "image/webp",
        "pdf": "application/pdf",
    }.get(fmt or "", "image/png")


def format_from_mime(mime: str) -> str:
    return {
        "image/jpeg": "jpeg",
        "image/webp": "webp",
        "application/pdf": "pdf",
    }.get(mime, "png")


# ── errors ───────────────────────────────────────────────────────────────────


def server_message(body: Any) -> Optional[str]:
    if not isinstance(body, dict):
        return None
    for key in ("message", "error_description", "error"):
        v = body.get(key)
        if isinstance(v, str) and v:
            return v
    return None


def describe_api_failure(status: int, body: Any = None) -> str:
    detail = server_message(body)
    if status == 403:
        return detail or ("This imejis account cannot use that design. Check it belongs to the connected workspace.")
    if status == 404:
        return "That design was not found. It may have been deleted, or it belongs to another account."
    if status == 410:
        return (
            "That design was made in the retired imejis editor. "
            "Open it in imejis to rebuild it, then pick it again here."
        )
    if status == 429:
        return detail or (
            "The imejis render quota for this workspace is used up. Upgrade the plan or wait for the quota to reset."
        )
    if status >= 500:
        return "imejis had a problem rendering this design. Try again shortly."
    return detail or f"imejis answered with status {status}."


def soft_failure_message(body: Any) -> Optional[str]:
    """Some routes answer a failure with 200 and ``{"success": false}``."""
    if not isinstance(body, dict):
        return None
    if body.get("success") is False or body.get("error") is True:
        return server_message(body) or "imejis could not complete the request."
    return None
