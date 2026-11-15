from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit.components.v1 as components


_component = components.declare_component(
    "mpt_image_order_selector",
    path=str(Path(__file__).with_name("components") / "image_order_selector"),
)


def image_order_selector(
    images: list[dict[str, str]],
    *,
    initial_order: list[int] | None = None,
    key: str,
) -> list[int]:
    """Return image indexes in the order selected by clicking thumbnails."""
    value: Any = _component(
        images=images,
        initial_order=initial_order or [],
        key=key,
        default=initial_order or [],
    )
    if not isinstance(value, list):
        return []
    valid = []
    for item in value:
        if isinstance(item, int) and 0 <= item < len(images) and item not in valid:
            valid.append(item)
    return valid
