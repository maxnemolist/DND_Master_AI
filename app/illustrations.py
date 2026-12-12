"""Illustration rendering for characters, NPCs and adventure covers.

A single backend: a deterministic offline render (Pillow raster for
portraits, SVG for scenes) seeded by the subject text. It is a stylized
placeholder, always labelled ``local`` in the result, and never pretends
to be a neural generation. AI image backends (an OpenAI-compatible
``/images/generations`` endpoint, VEGA/Seedream and ComfyUI) were removed
on request.

``generate_illustration`` returns metadata plus the file path; the panel
serves files from ``ILLUSTRATIONS_DIR`` and can adopt the raster as a
character portrait through the existing portrait pipeline.
"""
from __future__ import annotations

import hashlib
import io
import random
import re
import urllib.parse
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
ILLUSTRATIONS_DIR = ROOT / "data" / "illustrations"
CHARACTER_PORTRAITS_DIR = ROOT / "data" / "character_portraits"


_STYLES = {
    "fantasy": "rich fantasy book illustration, painterly, muted earthy palette",
    "portrait": "fantasy character portrait, painterly, dramatic rim light",
    "scene": "epic fantasy landscape illustration, painterly, atmospheric haze",
    "dark": "dark fantasy illustration, chiaroscuro, moody candlelight",
}


def build_illustration_prompt(
    subject: str, *, style: str = "fantasy", mood: str = ""
) -> str:
    """Deterministic prompt text for an image model."""
    clean_subject = " ".join(str(subject or "").strip().split())[:400]
    style_key = str(style or "fantasy").strip().casefold()
    style_text = _STYLES.get(style_key, _STYLES["fantasy"])
    mood_text = f", {str(mood).strip()}" if str(mood or "").strip() else ""
    return (
        f"{clean_subject}. {style_text}{mood_text}. "
        "No text, no watermark, no border."
    )


def illustration_available() -> dict[str, Any]:
    """Describe the illustration backend.

    Only the deterministic local renderer remains; AI image backends
    (OpenAI-compatible, VEGA, ComfyUI) were removed on request.
    """
    return {
        "external_configured": False,
        "provider": "local",
        "base_url": "",
        "model": "",
    }


def _slug(subject: str) -> str:
    slug = re.sub(r"[^0-9a-zа-яё]+", "-", str(subject or "").casefold()).strip("-")
    return (slug[:60] or "illustration")


def _seeded_rng(subject: str, seed: str = "") -> random.Random:
    digest = hashlib.sha256(f"{seed}:{subject}".encode("utf-8")).hexdigest()
    return random.Random(int(digest[:16], 16))


def _palette(rng: random.Random) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int]]:
    palettes = [
        ((24, 32, 54), (214, 164, 92), (240, 220, 180)),
        ((32, 48, 38), (168, 196, 120), (232, 240, 200)),
        ((48, 28, 52), (190, 120, 180), (244, 214, 230)),
        ((54, 36, 24), (216, 138, 72), (248, 220, 170)),
        ((20, 44, 62), (96, 180, 200), (210, 240, 246)),
    ]
    return palettes[rng.randrange(len(palettes))]


def render_local_png(subject: str, *, seed: str = "", size: int = 768) -> bytes:
    """Deterministic stylized raster illustration (portrait-friendly)."""
    from PIL import Image, ImageDraw, ImageFont

    rng = _seeded_rng(subject, seed)
    width = height = max(256, min(1600, int(size)))
    sky, accent, light = _palette(rng)
    image = Image.new("RGB", (width, height), sky)
    draw = ImageDraw.Draw(image, "RGBA")
    # Vertical gradient.
    for y in range(height):
        ratio = y / max(1, height - 1)
        color = tuple(int(sky[i] + (accent[i] - sky[i]) * ratio * 0.55) for i in range(3))
        draw.line([(0, y), (width, y)], fill=color)
    # Sun/moon disc + layered mountains.
    cx, cy = rng.uniform(0.25, 0.75) * width, rng.uniform(0.2, 0.4) * height
    radius = rng.uniform(0.07, 0.12) * width
    draw.ellipse([cx - radius, cy - radius, cx + radius, cy + radius], fill=light + (220,))
    horizon = height * rng.uniform(0.55, 0.68)
    for layer in range(3):
        base_y = horizon + layer * height * 0.09
        points = [(0, height)]
        x = 0.0
        while x < width:
            points.append((x, base_y - rng.uniform(0, height * 0.16)))
            x += rng.uniform(width * 0.08, width * 0.2)
        points.append((width, height))
        shade = tuple(max(0, int(accent[i] * (0.35 + layer * 0.18))) for i in range(3))
        draw.polygon(points, fill=shade + (235,))
    # Stars / embers.
    for _ in range(90):
        sx, sy = rng.uniform(0, width), rng.uniform(0, horizon * 0.7)
        r = rng.uniform(1, 3)
        draw.ellipse([sx - r, sy - r, sx + r, sy + r], fill=light + (rng.randrange(90, 230),))
    # Silhouette monogram from the subject.
    initial = next((ch for ch in str(subject or "") if ch.isalpha()), "?").upper()
    try:
        font = ImageFont.load_default(size=int(width * 0.34))
    except TypeError:  # very old Pillow without sized default font
        font = ImageFont.load_default()
    draw.text(
        (width / 2, height * 0.72), initial, font=font, anchor="mm",
        fill=light + (235,), stroke_width=max(2, width // 160), stroke_fill=(10, 10, 14, 200),
    )
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def render_local_svg(subject: str, *, seed: str = "", width: int = 960, height: int = 540) -> str:
    """Deterministic SVG scene illustration (adventure covers)."""
    rng = _seeded_rng(subject, seed)
    sky, accent, light = _palette(rng)

    def css(rgb: tuple[int, int, int]) -> str:
        return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

    ridges: list[str] = []
    for layer in range(3):
        base_y = height * (0.55 + layer * 0.13)
        points = [f"0,{height}"]
        x = 0.0
        while x < width:
            points.append(f"{x:.0f},{base_y - rng.uniform(0, height * 0.18):.0f}")
            x += rng.uniform(width * 0.09, width * 0.22)
        points.append(f"{width},{height}")
        shade = tuple(max(0, int(accent[i] * (0.3 + layer * 0.2))) for i in range(3))
        ridges.append(f'<polygon points="{" ".join(points)}" fill="{css(shade)}"/>')
    stars = "".join(
        f'<circle cx="{rng.uniform(0, width):.0f}" cy="{rng.uniform(0, height * 0.35):.0f}" '
        f'r="{rng.uniform(1, 2.6):.1f}" fill="{css(light)}" opacity="{rng.uniform(0.3, 0.9):.2f}"/>'
        for _ in range(70)
    )
    cx, cy = rng.uniform(0.25, 0.75) * width, rng.uniform(0.18, 0.34) * height
    radius = rng.uniform(0.06, 0.1) * width
    clean = (
        str(subject or "")
        .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img">'
        f"<title>{clean}</title>"
        f'<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">'
        f'<stop offset="0" stop-color="{css(sky)}"/>'
        f'<stop offset="1" stop-color="{css(accent)}"/></linearGradient></defs>'
        f'<rect width="{width}" height="{height}" fill="url(#sky)"/>{stars}'
        f'<circle cx="{cx:.0f}" cy="{cy:.0f}" r="{radius:.0f}" fill="{css(light)}" opacity="0.95"/>'
        f'{"".join(ridges)}'
        f'<text x="{width / 2}" y="{height * 0.9:.0f}" text-anchor="middle" '
        f'font-family="Georgia,serif" font-size="{int(height * 0.055)}" fill="{css(light)}">{clean[:80]}</text>'
        "</svg>"
    )


def character_portrait_path(character_id: int) -> Path | None:
    """Возвращает путь к существующему портрету персонажа, если он загружен в профиль."""
    path = CHARACTER_PORTRAITS_DIR / f"{character_id}.webp"
    if path.is_file():
        return path
    return None


def character_has_portrait(character_id: int) -> bool:
    return character_portrait_path(character_id) is not None


def build_portrait_subject(
    character_data: dict[str, Any], extra: str = ""
) -> str:
    """Составляет описание персонажа для генерации портрета по расе и полу.

    Использует поля ``race`` и ``gender`` из JSON-данных персонажа. Если пол
    не указан, используется только раса — этого достаточно для 믿을ного
    фэнтезийного портрета.
    """
    race = str(character_data.get("race", "")).strip()
    gender = str(character_data.get("gender", "")).strip()
    name = str(character_data.get("name", "персонаж")).strip()

    parts: list[str] = []
    if extra:
        parts.append(extra.strip())
    if gender:
        parts.append(gender)
    if race:
        parts.append(f"{race} fantasy character")
    else:
        parts.append("fantasy character")
    parts.append(f"named {name}, detailed character portrait, fantasy art style")
    return ". ".join(p for p in parts if p).strip()


def generate_illustration(
    subject: str,
    *,
    style: str = "fantasy",
    mood: str = "",
    seed: str = "",
    kind: str = "scene",
    directory: Path | None = None,
) -> dict[str, Any]:
    """Render a local illustration file and describe it.

    Returns ``{path, filename, url, prompt, provider, kind, subject}``.
    ``provider`` is always ``"local"``: the deterministic offline render
    (PNG for portraits, SVG for scenes).
    """
    clean_subject = " ".join(str(subject or "").strip().split())[:400]
    if not clean_subject:
        raise ValueError("Не указана тема иллюстрации.")
    prompt = build_illustration_prompt(clean_subject, style=style, mood=mood)
    target_dir = Path(directory or ILLUSTRATIONS_DIR)
    target_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(
        f"{kind}:{style}:{seed}:{clean_subject}".encode("utf-8")
    ).hexdigest()[:12]
    slug = _slug(clean_subject)

    if str(kind).casefold() == "portrait":
        filename = f"{slug}-{digest}.png"
        path = target_dir / filename
        path.write_bytes(render_local_png(clean_subject, seed=seed or clean_subject))
    else:
        filename = f"{slug}-{digest}.svg"
        path = target_dir / filename
        path.write_text(
            render_local_svg(clean_subject, seed=seed or clean_subject),
            encoding="utf-8",
        )
    return {
        "path": str(path),
        "filename": filename,
        "url": f"/illustrations/{urllib.parse.quote(filename)}",
        "prompt": prompt,
        "provider": "local",
        "kind": str(kind or "scene"),
        "subject": clean_subject,
    }
