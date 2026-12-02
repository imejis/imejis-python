"""Public result types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Literal, Optional, Union

RenderFormat = Literal["png", "jpeg", "webp", "pdf"]
FieldKind = Literal["text", "number", "boolean", "color", "image", "json"]
Delivery = Literal["hosted", "signed"]

#: Layer overrides, keyed ``layer.property`` (``{"headline.text": "Hi"}``) or
#: nested by layer (``{"headline": {"text": "Hi"}}``).
Overrides = Dict[str, Any]


@dataclass(frozen=True)
class DesignSummary:
    """A design as listed."""

    id: str
    """The design id, what :meth:`Designs.config` takes."""
    name: str
    render_code: str
    """The short render code the render host takes."""
    thumbnail: Optional[str] = None
    width: Optional[float] = None
    height: Optional[float] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


@dataclass(frozen=True)
class DesignPage:
    designs: List[DesignSummary]
    page: int
    has_next_page: bool
    total: Optional[int] = None


@dataclass(frozen=True)
class FieldSpec:
    """One value a render can override."""

    key: str
    """The override key, e.g. ``headline.text``."""
    layer: str
    property: str
    label: str
    kind: FieldKind
    default_value: Optional[Union[str, int, float, bool]] = None
    help_text: str = ""


@dataclass(frozen=True)
class SizeVariation:
    """One size of a multi-size design. ``master`` is the main size."""

    id: str
    name: str
    width: Optional[float] = None
    height: Optional[float] = None


@dataclass(frozen=True)
class DesignConfig:
    id: str
    render_code: str
    render_url: Optional[str]
    fields: List[FieldSpec]
    """Text fields first."""
    sizes: List[SizeVariation]
    """``master`` first; empty for a single-size design."""


@dataclass(frozen=True)
class RenderedImage:
    """A render returned as bytes."""

    data: bytes
    content_type: str
    format: str
    warnings: List[str] = field(default_factory=list)

    def save(self, path: str) -> None:
        """Write the image to ``path``."""
        with open(path, "wb") as fh:
            fh.write(self.data)


@dataclass(frozen=True)
class StoredRender:
    """A render stored by imejis, returned as a URL."""

    url: str
    format: Optional[str] = None
    size: Optional[int] = None
    expires_at: Optional[str] = None
    """Signed URLs only (ISO 8601)."""
    warnings: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class BulkItem:
    design: str
    overrides: Optional[Overrides] = None
    size: Optional[str] = None
    format: Optional[RenderFormat] = None
    quality: Optional[int] = None
    filename: Optional[str] = None


@dataclass(frozen=True)
class BulkResult:
    index: int
    ok: bool
    design_id: str
    size: Optional[str] = None
    url: Optional[str] = None
    format: Optional[str] = None
    expires_at: Optional[str] = None
    filename: Optional[str] = None
    error: Optional[str] = None
    warnings: List[str] = field(default_factory=list)


@dataclass(frozen=True)
class BulkResponse:
    results: List[BulkResult]
    succeeded: int
    failed: int
