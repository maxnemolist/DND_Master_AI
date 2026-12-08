"""Deterministic PNG rendering of the campaign world map for VK chat.

Locations are laid out by BFS layers from the current location (or the
first known node): depth becomes the X coordinate, siblings spread along
Y. The current location is ringed in gold. Pure Pillow, no network.
"""

from __future__ import annotations

from collections import deque
from io import BytesIO
from typing import Any, Iterable


def _font(size: int):
    from PIL import ImageFont

    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _node_parts(node: Any) -> tuple[str, list[str]]:
    if isinstance(node, dict):
        name = str(node.get("name") or "").strip()
        connections = node.get("connections") or []
    else:
        name = str(getattr(node, "name", "") or "").strip()
        connections = getattr(node, "connections", []) or []
    return name, [str(c) for c in connections]


def render_campaign_map_text(nodes: Iterable[Any], current_name: str | None = None) -> str:
    """Text fallback for the map when VK photo upload is unavailable
    (token without the ``photos`` scope): one line per known location."""
    parsed: dict[str, list[str]] = {}
    for node in nodes:
        name, connections = _node_parts(node)
        if name:
            parsed[name] = connections
    if not parsed:
        raise ValueError("Нет известных локаций для карты.")
    lines = ["🗺️ Карта кампании (фото недоступно: токен сообщества без scope photos — перевыпусти токен с правом photos в кабинете VK)."]
    for name in parsed:
        marker = " 📍 вы здесь" if current_name is not None and name == current_name else ""
        exits = ", ".join(parsed[name]) or "—"
        lines.append(f"• {name}{marker} — пути: {exits}")
    return "\n".join(lines)


def render_campaign_map(nodes: Iterable[Any], current_name: str | None = None) -> bytes:
    """Render known locations/connections to a PNG (raises ValueError if empty)."""
    parsed: dict[str, list[str]] = {}
    for node in nodes:
        name, connections = _node_parts(node)
        if name:
            parsed[name] = connections
    if not parsed:
        raise ValueError("Нет известных локаций для карты.")

    names = list(parsed)
    start = current_name if current_name in parsed else names[0]
    # BFS layers from the current location over declared connections.
    depth: dict[str, int] = {start: 0}
    queue = deque([start])
    edges: set[tuple[str, str]] = set()
    for name, connections in parsed.items():
        for target in connections:
            if target in parsed and target != name:
                edges.add(tuple(sorted((name, target))))
    while queue:
        current = queue.popleft()
        for target in parsed.get(current, []):
            if target in parsed and target not in depth:
                depth[target] = depth[current] + 1
                queue.append(target)
    max_depth = max(depth.values(), default=0)
    for index, name in enumerate(names):
        depth.setdefault(name, max_depth + 1)

    layers: dict[int, list[str]] = {}
    for name in names:
        layers.setdefault(depth[name], []).append(name)
    max_layer = max(len(v) for v in layers.values())

    from PIL import Image, ImageDraw

    cell_w, cell_h = 260, 110
    width = max(640, (max(depth.values()) + 1) * cell_w + 80)
    height = max(420, max_layer * cell_h + 120)
    image = Image.new("RGB", (width, height), (24, 30, 44))
    draw = ImageDraw.Draw(image, "RGBA")
    # Parchment-ish vignette bands.
    for y in range(height):
        ratio = y / max(1, height - 1)
        shade = int(18 + 22 * ratio)
        draw.line([(0, y), (width, y)], fill=(24 + shade // 3, 30 + shade // 3, 44 + shade // 2))

    title_font = _font(26)
    label_font = _font(17)
    draw.text((24, 18), "Карта кампании", font=title_font, fill=(240, 220, 180))

    positions: dict[str, tuple[int, int]] = {}
    for layer_depth, layer_names in sorted(layers.items()):
        x = 60 + layer_depth * cell_w
        total_h = len(layer_names) * cell_h
        y0 = max(70, (height - total_h) // 2)
        for index, name in enumerate(layer_names):
            positions[name] = (x, y0 + index * cell_h + cell_h // 2)

    for a, b in sorted(edges):
        if a in positions and b in positions:
            draw.line([positions[a], positions[b]], fill=(180, 160, 110, 200), width=3)

    for name, (x, y) in positions.items():
        is_current = name == (current_name if current_name in parsed else start)
        radius = 26 if is_current else 18
        ring = (240, 200, 90) if is_current else (150, 140, 120)
        draw.ellipse([x - radius, y - radius, x + radius, y + radius],
                     fill=(52, 44, 34), outline=ring, width=4 if is_current else 2)
        draw.ellipse([x - 6, y - 6, x + 6, y + 6], fill=ring)
        label = name if len(name) <= 26 else name[:25] + "…"
        bbox = draw.textbbox((0, 0), label, font=label_font)
        text_w = bbox[2] - bbox[0]
        draw.text((x - text_w // 2, y + radius + 6), label, font=label_font, fill=(235, 225, 200))
        if is_current:
            draw.text((x - text_w // 2, y - radius - 26), "вы здесь",
                      font=label_font, fill=(240, 200, 90))

    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()
