"""Illustration generation for characters, NPCs and adventure covers.

Two backends, chosen honestly:

* ``ai`` — an OpenAI-compatible ``/images/generations`` endpoint, used only
  when ``REALM_IMAGE_API_KEY`` (and optionally ``REALM_IMAGE_BASE_URL`` /
  ``REALM_IMAGE_MODEL``) is configured in the environment.
* ``local`` — a deterministic offline render (Pillow raster for portraits,
  SVG for scenes) seeded by the subject text. This is a stylized
  placeholder illustration, always labelled ``local`` in the result — it
  never pretends to be a neural generation.

``generate_illustration`` returns metadata plus the file path; the panel
serves files from ``ILLUSTRATIONS_DIR`` and can also adopt a generated
raster as a character portrait through the existing portrait pipeline.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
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


def _image_provider() -> str:
    """Which illustration backend is active.

    ``REALM_IMAGE_PROVIDER`` wins when set (``vega`` / ``openai`` / ``local``).
    Otherwise an OpenAI-compatible key (``REALM_IMAGE_API_KEY``) opts into
    ``openai``; a VEGA key (``VEGA_API_KEY``) opts into ``vega``; nothing
    configured stays ``local``.
    """
    explicit = os.getenv("REALM_IMAGE_PROVIDER", "").strip().casefold()
    if explicit in {"vega", "openai", "comfyui", "local"}:
        return explicit
    if os.getenv("REALM_IMAGE_API_KEY", "").strip():
        return "openai"
    if os.getenv("VEGA_API_KEY", "").strip():
        return "vega"
    return "local"


def _vega_image_config() -> dict[str, str]:
    """VEGA/Seedream image settings, with ``REALM_IMAGE_*`` overrides."""
    return {
        "api_key": (
            os.getenv("REALM_IMAGE_API_KEY", "").strip()
            or os.getenv("VEGA_API_KEY", "").strip()
        ),
        "base_url": (
            os.getenv("REALM_IMAGE_BASE_URL", "").strip().rstrip("/")
            or os.getenv("VEGA_BASE_URL", "").strip().rstrip("/")
            or "https://api.vega.chat/api/v1"
        ),
        "model": (
            os.getenv("REALM_IMAGE_MODEL", "").strip()
            or os.getenv("SEEDREAM_MODEL", "").strip()
            or "bytedance-seed/seedream-4.5"
        ),
    }


def illustration_available() -> dict[str, Any]:
    """Describe the active illustration backend."""
    provider = _image_provider()
    if provider == "comfyui":
        config = _comfy_config()
        return {
            "external_configured": True,
            "provider": "comfyui",
            "base_url": config["base_url"],
            "model": config["model"],
        }
    if provider == "vega":
        config = _vega_image_config()
        configured = bool(config["api_key"])
        return {
            "external_configured": configured,
            "provider": "vega",
            "base_url": config["base_url"] if configured else "",
            "model": config["model"] if configured else "",
        }
    if provider == "openai":
        api_key = os.getenv("REALM_IMAGE_API_KEY", "").strip()
        model = os.getenv("REALM_IMAGE_MODEL", "").strip() or "dall-e-3"
        base_url = (
            os.getenv("REALM_IMAGE_BASE_URL", "").strip().rstrip("/")
            or "https://api.openai.com/v1"
        )
        return {
            "external_configured": bool(api_key),
            "provider": "openai",
            "base_url": base_url if api_key else "",
            "model": model if api_key else "",
        }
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


def _generate_external(prompt: str) -> bytes | None:
    """OpenAI-compatible image generation; None when unavailable/fails."""
    config = illustration_available()
    if not config["external_configured"]:
        return None
    import httpx

    try:
        response = httpx.post(
            f"{config['base_url']}/images/generations",
            headers={
                "Authorization": f"Bearer {os.getenv('REALM_IMAGE_API_KEY', '').strip()}",
                "Content-Type": "application/json",
            },
            json={"model": config["model"], "prompt": prompt, "n": 1, "size": "1024x1024"},
            timeout=120.0,
            trust_env=False,
        )
        response.raise_for_status()
        payload = response.json()
        items = payload.get("data") or []
        if not items:
            return None
        first = items[0]
        encoded = first.get("b64_json")
        if encoded:
            return _ensure_png(base64.b64decode(encoded))
        url = str(first.get("url") or "")
        if url.startswith(("https://", "http://")):
            downloaded = httpx.get(url, timeout=60.0, trust_env=False)
            downloaded.raise_for_status()
            return _ensure_png(downloaded.content)
    except Exception:
        return None
    return None


def _ensure_png(raw: bytes) -> bytes:
    """Re-encode arbitrary image bytes as PNG.

    VEGA/Seedream returns JPEG even when asked for PNG, and the VK photo
    upload path labels the payload ``image/png`` — so normalise here.
    """
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return raw
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as image:
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
            return buffer.getvalue()
    except Exception:
        return raw


def _generate_vega(prompt: str) -> bytes | None:
    """VEGA/Seedream text-to-image; None when unavailable or on failure.

    VEGA exposes an OpenAI-style payload on ``/images`` (not
    ``/images/generations``) and returns ``data[0].b64_json``. Seedream 4.5
    rejects small canvases, so the default resolution is ``2K``.
    """
    config = _vega_image_config()
    if not config["api_key"]:
        return None
    import httpx

    resolution = os.getenv("REALM_IMAGE_RESOLUTION", "").strip() or "2K"
    try:
        response = httpx.post(
            f"{config['base_url']}/images",
            headers={
                "Authorization": f"Bearer {config['api_key']}",
                "Content-Type": "application/json",
            },
            json={
                "model": config["model"],
                "prompt": prompt,
                "resolution": resolution,
                "output_format": "png",
                "n": 1,
            },
            timeout=240.0,
            trust_env=False,
        )
        response.raise_for_status()
        payload = response.json()
        items = payload.get("data") or []
        if not items:
            return None
        first = items[0]
        encoded = first.get("b64_json")
        if encoded:
            return _ensure_png(base64.b64decode(encoded))
        url = str(first.get("url") or "")
        if url.startswith(("https://", "http://")):
            downloaded = httpx.get(url, timeout=60.0, trust_env=False)
            downloaded.raise_for_status()
            return _ensure_png(downloaded.content)
    except Exception:
        return None
    return None


_COMFY_NEGATIVE = (
    "blurry, deformed hands, extra fingers, missing fingers, bad anatomy, "
    "low quality, oversaturated, watermark, text, logo"
)

_COMFY_DEFAULT_MODEL = "Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors"


def _comfy_config() -> dict[str, str]:
    """Local ComfyUI settings (free, offline)."""
    return {
        "base_url": (
            os.getenv("COMFY_BASE_URL", "").strip().rstrip("/")
            or os.getenv("REALM_IMAGE_BASE_URL", "").strip().rstrip("/")
            or "http://127.0.0.1:8188"
        ),
        "model": (
            os.getenv("COMFY_MODEL", "").strip()
            or os.getenv("REALM_IMAGE_MODEL", "").strip()
            or _COMFY_DEFAULT_MODEL
        ),
    }


def _generate_comfyui(prompt: str, *, kind: str = "scene") -> bytes | None:
    """Local ComfyUI SDXL text-to-image; None when unavailable or on failure.

    Submits a minimal txt2img workflow to ``/prompt``, polls ``/history``
    and downloads the result from ``/view``. Free and offline — the local
    counterpart of the VEGA/OpenAI backends.
    """
    import random
    import time
    import uuid

    import httpx

    config = _comfy_config()
    base = config["base_url"]
    if str(kind).casefold() == "portrait":
        width, height = 832, 1216
    else:
        width, height = 1216, 832
    workflow = {
        "1": {"class_type": "CheckpointLoaderSimple",
              "inputs": {"ckpt_name": config["model"]}},
        "2": {"class_type": "CLIPTextEncode",
              "inputs": {"text": prompt, "clip": ["1", 1]}},
        "3": {"class_type": "CLIPTextEncode",
              "inputs": {"text": _COMFY_NEGATIVE, "clip": ["1", 1]}},
        "4": {"class_type": "EmptyLatentImage",
              "inputs": {"width": width, "height": height, "batch_size": 1}},
        "5": {"class_type": "KSampler",
              "inputs": {
                  "seed": random.randrange(0, 2**63 - 1),
                  "steps": 28, "cfg": 7.0, "sampler_name": "dpmpp_2m",
                  "scheduler": "karras", "denoise": 1.0,
                  "model": ["1", 0], "positive": ["2", 0],
                  "negative": ["3", 0], "latent_image": ["4", 0],
              }},
        "6": {"class_type": "VAEDecode",
              "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
        "7": {"class_type": "SaveImage",
              "inputs": {"filename_prefix": "dnd", "images": ["6", 0]}},
    }
    try:
        with httpx.Client(
            timeout=httpx.Timeout(600.0, connect=30.0), trust_env=False
        ) as client:
            submitted = client.post(
                f"{base}/prompt",
                json={"prompt": workflow, "client_id": uuid.uuid4().hex},
            )
            submitted.raise_for_status()
            prompt_id = submitted.json().get("prompt_id")
            if not prompt_id:
                return None
            image_info: dict[str, Any] | None = None
            for _ in range(300):
                history = client.get(
                    f"{base}/history/{prompt_id}", timeout=httpx.Timeout(30.0)
                )
                history.raise_for_status()
                entry = (history.json() or {}).get(prompt_id)
                if isinstance(entry, dict):
                    for node_output in (entry.get("outputs") or {}).values():
                        images = (node_output or {}).get("images") or []
                        if images and images[0].get("filename"):
                            image_info = images[0]
                            break
                if image_info:
                    break
                time.sleep(2.0)
            if not image_info:
                return None
            view = client.get(
                f"{base}/view",
                params={
                    "filename": image_info.get("filename", ""),
                    "subfolder": image_info.get("subfolder", ""),
                    "type": image_info.get("type", "output"),
                },
                timeout=httpx.Timeout(180.0),
            )
            view.raise_for_status()
            return _ensure_png(view.content)
    except Exception:
        return None


def generate_illustration(
    subject: str,
    *,
    style: str = "fantasy",
    mood: str = "",
    seed: str = "",
    kind: str = "scene",
    directory: Path | None = None,
) -> dict[str, Any]:
    """Generate (or render locally) an illustration file and describe it.

    Returns ``{path, filename, url, prompt, provider, kind, subject}``.
    ``provider`` is ``"ai"`` only for a real external generation and
    ``"local"`` for the deterministic offline render.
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

    provider_choice = _image_provider()
    if provider_choice == "vega":
        raw = _generate_vega(prompt)
    elif provider_choice == "comfyui":
        raw = _generate_comfyui(prompt, kind=kind)
    elif provider_choice == "openai":
        raw = _generate_external(prompt)
    else:
        raw = None
    if raw:
        filename = f"{slug}-{digest}.png"
        path = target_dir / filename
        path.write_bytes(raw)
        provider = "ai"
    elif str(kind).casefold() == "portrait":
        filename = f"{slug}-{digest}.png"
        path = target_dir / filename
        path.write_bytes(render_local_png(clean_subject, seed=seed or clean_subject))
        provider = "local"
    else:
        filename = f"{slug}-{digest}.svg"
        path = target_dir / filename
        path.write_text(render_local_svg(clean_subject, seed=seed or clean_subject), encoding="utf-8")
        provider = "local"
    return {
        "path": str(path),
        "filename": filename,
        "url": f"/illustrations/{urllib.parse.quote(filename)}",
        "prompt": prompt,
        "provider": provider,
        "kind": str(kind or "scene"),
        "subject": clean_subject,
    }
