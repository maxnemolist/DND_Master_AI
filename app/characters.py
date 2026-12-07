import os
import json
import sqlite3
import hashlib
import csv
import io
import re
import shutil
import subprocess

# PyMuPDF 2.x recommends the `pymupdf` import. Keep compatibility with
# environments that still expose only the historical `fitz` name.
try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover - older PyMuPDF releases
    import fitz

DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "campaign.db"
)


def connect():
    return sqlite3.connect(DB_PATH)


SCHEMA_VERSION = 3


def _schema_version(db) -> int:
    """Recorded campaign.db schema version (1 for a pre-versioning database)."""
    row = db.execute(
        "SELECT value FROM schema_meta WHERE key = 'schema_version'"
    ).fetchone()
    if row is None:
        return 1
    try:
        return int(row[0])
    except (TypeError, ValueError):
        return 1


def _stamp_schema_version(db, version: int) -> None:
    db.execute(
        """
        INSERT INTO schema_meta(key, value) VALUES ('schema_version', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (str(version),),
    )


def _normalize_temporary_hp_keys(value) -> None:
    """Drop the legacy ``temp_hp`` alias everywhere, keeping ``temporary_hp``.

    ``temporary_hp`` is the one canonical key in persisted JSON states
    (mirrors ``engine.character.models.Character.temporary_hp``). Older
    states wrote both keys; readers still accept the legacy alias, so this
    is a cleanup migration, not a rescue.
    """
    if isinstance(value, dict):
        if "temp_hp" in value:
            legacy = value.pop("temp_hp")
            value.setdefault("temporary_hp", legacy)
        for item in value.values():
            _normalize_temporary_hp_keys(item)
    elif isinstance(value, list):
        for item in value:
            _normalize_temporary_hp_keys(item)


def _migrate_v1_to_v2(db) -> None:
    """v1 -> v2: normalize ``temp_hp`` keys in persisted JSON blobs."""
    targets = [
        ("campaign_character_states", "state_json"),
        ("characters", "data"),
        ("character_archive", "data"),
        ("pending_characters", "data"),
    ]
    tables = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    for table, column in targets:
        if table not in tables:
            continue
        rows = db.execute(f"SELECT rowid, {column} FROM {table}").fetchall()
        for rowid, raw in rows:
            try:
                parsed = json.loads(raw or "{}")
            except (TypeError, ValueError):
                continue
            before = json.dumps(parsed, ensure_ascii=False, sort_keys=True)
            _normalize_temporary_hp_keys(parsed)
            after = json.dumps(parsed, ensure_ascii=False, sort_keys=True)
            if after != before:
                db.execute(
                    f"UPDATE {table} SET {column} = ? WHERE rowid = ?",
                    (json.dumps(parsed, ensure_ascii=False), rowid),
                )


def _migrate_v2_to_v3(db) -> None:
    """v2 -> v3: full-text memory index (FTS5) over campaign messages/facts.

    The index lives in campaign_memory's ensure-path so it also appears on
    databases created before campaign tables existed; here we simply run
    that ensure step when the tables are already present.
    """
    tables = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    if "campaign_messages" in tables and "campaign_world_facts" in tables:
        from app.campaign_memory import _ensure_campaign_tables

        _ensure_campaign_tables(db)


def init_characters():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS schema_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS characters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vk_user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                data TEXT NOT NULL,
                pdf_hash TEXT NOT NULL,
                active INTEGER DEFAULT 1,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_characters_vk_active ON characters(vk_user_id, active)"
        )
        db.execute("""
            CREATE TABLE IF NOT EXISTS character_archive (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                character_id INTEGER NOT NULL,
                vk_user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                data TEXT NOT NULL,
                deleted_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS pending_characters (
                vk_user_id INTEGER PRIMARY KEY,
                data TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS pending_deletions (
                vk_user_id INTEGER PRIMARY KEY,
                character_id INTEGER NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS campaign_character_states (
                campaign_id TEXT NOT NULL,
                vk_user_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                state_json TEXT NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (campaign_id, character_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS campaign_active_characters (
                campaign_id TEXT NOT NULL,
                vk_user_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (campaign_id, vk_user_id)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS campaign_character_exclusions (
                campaign_id TEXT NOT NULL,
                vk_user_id INTEGER NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (campaign_id, vk_user_id)
            )
        """)
        # Forward-only migrations, mirroring db/migrations.ensure_schema:
        # refuse a database stamped by newer code instead of silently
        # running an older writer against a newer schema.
        version = _schema_version(db)
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                f"campaign.db schema version {version} is newer than this code's "
                f"SCHEMA_VERSION ({SCHEMA_VERSION}) — refusing to modify it. "
                "Update the bot instead of downgrading."
            )
        if version < 2:
            _migrate_v1_to_v2(db)
        if version < 3:
            _migrate_v2_to_v3(db)
        _stamp_schema_version(db, SCHEMA_VERSION)


_SKILL_LEGACY_FIELDS = {
    "атлетика": "text_61knsn",
    "акробатика": "text_69srmm",
    "ловкость рук": "text_70obrk",
    "скрытность": "text_71pflk",
    "восприятие": "text_63uhiv",
    "выживание": "text_64odvk",
    "медицина": "text_65hnhb",
    "проницательность": "text_66djlf",
    "уход за животными": "text_67cr",
    "история": "text_55nptn",
    "природа": "text_56ksru",
    "расследование": "text_57bjob",
    "религия": "text_58zoel",
    "магия": "text_59mfqs",
    "выступление": "text_74rkfi",
    "запугивание": "text_75pauh",
    "обман": "text_76vfsc",
    "убеждение": "text_77nads",
}

_SKILL_ABBREVIATIONS = {
    "акр": "акробатика", "ана": "расследование", "атл": "атлетика",
    "вос": "восприятие", "выж": "выживание", "дрес": "уход за животными",
    "зап": "запугивание", "инт": "проницательность", "ист": "история",
    "леч": "медицина", "лов": "ловкость рук", "обм": "обман",
    "пред": "выступление", "прир": "природа", "рел": "религия",
    "скр": "скрытность", "тай": "магия", "убж": "убеждение",
}

_ABILITY_ALIASES = {
    "strength": ("text_23ewgq", "сил", "сила", "силы", "strength"),
    "dexterity": ("text_26ccgh", "лов", "ловкость", "ловкости", "dexterity"),
    "constitution": ("text_28owjh", "тлс", "тел", "телосложение", "constitution"),
    "intelligence": ("text_24rqar", "инт", "интеллект", "intelligence"),
    "wisdom": ("text_25blbj", "муд", "мудрость", "wisdom"),
    "charisma": ("text_27jhio", "хар", "харизма", "charisma"),
}

_ABILITY_DISPLAY = {
    "strength": "СИЛ", "dexterity": "ЛОВ", "constitution": "ТЕЛ",
    "intelligence": "ИНТ", "wisdom": "МДР", "charisma": "ХАР",
}

def _normalise_key(value):
    return re.sub(
        r"[^a-zа-я0-9]", "",
        str(value or "").casefold().replace("ё", "е"),
    )


def _field_map(fields):
    return {_normalise_key(key): str(value).strip() for key, value in (fields or {}).items()}


def _field_value(fields, *aliases):
    mapped = _field_map(fields)
    for alias in aliases:
        value = mapped.get(_normalise_key(alias), "")
        if value:
            return value
    return ""


def _integer(value, *, minimum=None, maximum=None):
    match = re.search(r"(?<!\d)[+-]?\s*(\d{1,3})(?!\d)", str(value or ""))
    if not match:
        return None
    raw = match.group(0).replace(" ", "")
    try:
        number = int(raw)
    except ValueError:
        return None
    if minimum is not None and number < minimum:
        return None
    if maximum is not None and number > maximum:
        return None
    return number


def _signed_text(value):
    number = _integer(value, minimum=-99, maximum=999)
    if number is None:
        return ""
    return f"+{number}" if number > 0 else str(number)


def _page_words_to_dict(words):
    result = []
    for item in words or []:
        if isinstance(item, dict):
            text = str(item.get("text", "")).strip()
            if not text:
                continue
            result.append({
                "x0": float(item.get("x0", 0)),
                "y0": float(item.get("y0", 0)),
                "x1": float(item.get("x1", 0)),
                "y1": float(item.get("y1", 0)),
                "text": text,
            })
        else:
            if len(item) < 5:
                continue
            text = str(item[4]).strip()
            if not text:
                continue
            result.append({
                "x0": float(item[0]), "y0": float(item[1]),
                "x1": float(item[2]), "y1": float(item[3]),
                "text": text,
            })
    return result


def _tesseract_page(page, *, psm=6, scale=2.5):
    """Optional OCR fallback for image-only character sheets.

    Tesseract is an OS dependency, not a mandatory Python dependency. If it is
    absent, text/form-based PDFs still work normally.
    """
    if not shutil.which("tesseract"):
        return "", []
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
    try:
        result = subprocess.run(
            ["tesseract", "stdin", "stdout", "-l", "rus+eng", "--psm", str(psm), "tsv"],
            input=pix.tobytes("png"),
            capture_output=True,
            timeout=45,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "", []
    if result.returncode != 0:
        return "", []

    raw = result.stdout.decode("utf-8", "replace")
    rows = csv.DictReader(io.StringIO(raw), delimiter="\t")
    words = []
    lines = {}
    scale_x = pix.width / max(float(page.rect.width), 1.0)
    scale_y = pix.height / max(float(page.rect.height), 1.0)
    for row in rows:
        if row.get("level") != "5":
            continue
        token = str(row.get("text") or "").strip()
        if not token:
            continue
        try:
            confidence = float(row.get("conf", "-1"))
            x0, y0 = int(row["left"]), int(row["top"])
            x1 = x0 + int(row["width"])
            y1 = y0 + int(row["height"])
        except (TypeError, ValueError, KeyError):
            continue
        if confidence < 12:
            continue
        words.append({
            "x0": x0 / scale_x, "y0": y0 / scale_y,
            "x1": x1 / scale_x, "y1": y1 / scale_y,
            "text": token,
        })
        line_key = (
            row.get("block_num"), row.get("par_num"), row.get("line_num")
        )
        lines.setdefault(line_key, []).append(token)
    text = "\n".join(" ".join(tokens) for tokens in lines.values())
    return text, words


def extract_pdf(path):
    text_parts = []
    fields = {}
    pages = []
    ocr_used = False
    ocr_unavailable = False

    # Always close the PDF handle, including on malformed/encrypted PDFs.
    with fitz.open(path) as document:
        for page_index, page in enumerate(document):
            page_text = page.get_text() or ""
            page_words = _page_words_to_dict(page.get_text("words"))
            ocr_text = ""
            ocr_alt_text = ""
            if len(page_text.strip()) < 50:
                if shutil.which("tesseract"):
                    ocr_text, ocr_words = _tesseract_page(page, psm=6)
                    ocr_used = ocr_used or bool(ocr_text)
                    if ocr_words:
                        page_words = ocr_words
                    # A second segmentation pass improves the dense ability-score
                    # columns of modern raster exports. It is only needed on page 1.
                    if page_index == 0:
                        ocr_alt_text, ocr_alt_words = _tesseract_page(
                            page, psm=11, scale=3.0
                        )
                        ocr_used = ocr_used or bool(ocr_alt_text)
                        # PSM 11 is better at tiny ability-score bubbles. Merge
                        # its coordinates with the block-oriented PSM 6 pass.
                        for extra_word in ocr_alt_words:
                            duplicate = any(
                                word["text"].casefold() == extra_word["text"].casefold()
                                and abs(word["x0"] - extra_word["x0"]) < 2
                                and abs(word["y0"] - extra_word["y0"]) < 2
                                for word in page_words
                            )
                            if not duplicate:
                                page_words.append(extra_word)
                    if not ocr_text and not ocr_alt_text:
                        # Tesseract may exist while rus+eng trained data is missing.
                        ocr_unavailable = True
                else:
                    ocr_unavailable = True

            combined_page_text = page_text.strip()
            if ocr_text:
                combined_page_text = (combined_page_text + "\n" + ocr_text).strip()
            if ocr_alt_text:
                combined_page_text = (combined_page_text + "\n" + ocr_alt_text).strip()
            text_parts.append(combined_page_text)
            pages.append({
                "width": float(page.rect.width),
                "height": float(page.rect.height),
                "words": page_words,
                "ocr_text": ocr_text,
                "ocr_alt_text": ocr_alt_text,
            })

            widgets = page.widgets()
            if widgets:
                for widget in widgets:
                    if widget.field_value not in (None, ""):
                        fields[widget.field_name] = str(widget.field_value)

    digest = hashlib.sha256()
    with open(path, "rb") as file:
        for chunk in iter(lambda: file.read(65536), b""):
            digest.update(chunk)

    return {
        "text": "\n".join(text_parts),
        "fields": fields,
        "pages": pages,
        "ocr_used": ocr_used,
        "ocr_unavailable": ocr_unavailable,
        "sha256": digest.hexdigest(),
    }


def _find_label_word(words, aliases, *, x_max=None, y_min=0, y_max=None):
    wanted = {_normalise_key(alias) for alias in aliases}
    candidates = []
    for word in words:
        token = _normalise_key(word["text"])
        if not token or not any(token == alias or token.startswith(alias) for alias in wanted if alias):
            continue
        if x_max is not None and word["x0"] > x_max:
            continue
        if word["y0"] < y_min:
            continue
        if y_max is not None and word["y0"] > y_max:
            continue
        candidates.append(word)
    return min(candidates, key=lambda word: (word["y0"], word["x0"])) if candidates else None


def _near_label_number(page, aliases, *, y_direction="above", y_tolerance=55, x_tolerance=90):
    words = _page_words_to_dict(page.get("words"))
    if not words:
        return None
    width = float(page.get("width") or 595)
    height = float(page.get("height") or 842)
    label = _find_label_word(
        words, aliases, x_max=width * 0.92, y_min=height * 0.08,
        y_max=height * 0.85,
    )
    if label is None:
        return None
    lx = (label["x0"] + label["x1"]) / 2
    ly = (label["y0"] + label["y1"]) / 2
    candidates = []
    for word in words:
        token = word["text"].replace(" ", "")
        if not re.fullmatch(r"[+-]?\d{1,3}", token):
            continue
        nx = (word["x0"] + word["x1"]) / 2
        ny = (word["y0"] + word["y1"]) / 2
        dx, dy = abs(nx - lx), ny - ly
        if dx > x_tolerance or abs(dy) > y_tolerance:
            continue
        if y_direction == "above" and dy >= 0:
            continue
        if y_direction == "below" and dy <= 0:
            continue
        try:
            number = int(token)
        except ValueError:
            continue
        candidates.append((dx / max(width, 1) + abs(abs(dy) - 22) / max(height, 1), number))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def _spatial_ability_scores(page):
    words = _page_words_to_dict(page.get("words"))
    if not words:
        return {}
    width = float(page.get("width") or 595)
    scores = {}
    headings = {
        "strength": ("сила", "сил"),
        "dexterity": ("ловкость", "лов"),
        "constitution": ("телосложение", "тел"),
        "intelligence": ("интеллект", "инт"),
        "wisdom": ("мудрость", "муд"),
        "charisma": ("харизма", "хар"),
    }
    for ability, aliases in headings.items():
        label = _find_label_word(words, aliases, x_max=width * 0.40, y_max=page.get("height", 842) * 0.68)
        if label is None:
            continue
        lx = (label["x0"] + label["x1"]) / 2
        ly = (label["y0"] + label["y1"]) / 2
        candidates = []
        for word in words:
            if word["x0"] > width * 0.36:
                continue
            token = word["text"].replace(" ", "")
            if not re.fullmatch(r"\d{1,2}", token):
                continue
            nx = (word["x0"] + word["x1"]) / 2
            dx = abs(nx - lx)
            if dx > max(width * 0.06, 25):
                continue
            ny = (word["y0"] + word["y1"]) / 2
            # The modifier is printed immediately below the heading; the raw
            # score sits lower in the same column/panel.
            if not ly + 20 <= ny <= ly + 65:
                continue
            number = int(token)
            if 1 <= number <= 30:
                score = dx / max(width, 1) + abs((ny - ly) - 38) / max(float(page.get("height") or 842), 1)
                candidates.append((score, number))
        if candidates:
            scores[ability] = min(candidates, key=lambda item: item[0])[1]
    return scores


def _spatial_skills_and_saves(page):
    words = _page_words_to_dict(page.get("words"))
    if not words:
        return {}, {}
    width = float(page.get("width") or 595)
    skills = {}
    saves = {}

    skill_aliases = {
        "акробатика": ("акробатика",),
        "анализ": ("анализ",),
        "атлетика": ("атлетика",),
        "восприятие": ("внимательность", "восприятие"),
        "выживание": ("выживание",),
        "выступление": ("выступление",),
        "запугивание": ("запугивание",),
        "история": ("история",),
        "ловкость рук": ("ловкость",),
        "магия": ("магия",),
        "медицина": ("медицина",),
        "обман": ("обман",),
        "природа": ("природа",),
        "проницательность": ("проницательность",),
        "религия": ("религия",),
        "скрытность": ("скрытность",),
        "убеждение": ("убеждение",),
        "уход за животными": ("уход",),
    }
    for key, aliases in skill_aliases.items():
        labels = []
        for word in words:
            token = _normalise_key(word["text"])
            if any(token.startswith(_normalise_key(alias)) for alias in aliases):
                y = (word["y0"] + word["y1"]) / 2
                if width * 0.21 <= word["x0"] <= width * 0.40 and 300 <= y <= page.get("height", 842) * 0.75:
                    labels.append(word)
        for label in labels:
            ly = (label["y0"] + label["y1"]) / 2
            candidates = []
            for word in words:
                if not width * 0.18 <= word["x0"] <= width * 0.235:
                    continue
                token = word["text"].replace(" ", "")
                if not re.fullmatch(r"[+-]\d{1,2}|0", token):
                    continue
                ny = (word["y0"] + word["y1"]) / 2
                if abs(ny - ly) <= 5:
                    candidates.append((abs(ny - ly), word["x0"], token))
            if candidates:
                skills[key] = min(candidates)[2]
                break

    ability_words = {
        "сила": ("сила",), "ловкость": ("ловкость",),
        "телосложение": ("телосложение",), "интеллект": ("интеллект",),
        "мудрость": ("мудрость",), "харизма": ("харизма",),
    }
    for ability, aliases in ability_words.items():
        for label in words:
            token = _normalise_key(label["text"])
            if token not in aliases:
                continue
            ly = (label["y0"] + label["y1"]) / 2
            if not 185 <= ly <= 285:
                continue
            candidates = []
            for word in words:
                if not width * 0.19 <= word["x0"] <= width * 0.235:
                    continue
                value = word["text"].replace(" ", "")
                if not re.fullmatch(r"[+-]\d{1,2}|0", value):
                    continue
                ny = (word["y0"] + word["y1"]) / 2
                if abs(ny - ly) <= 6:
                    candidates.append((abs(ny - ly), value))
            if candidates:
                saves[ability] = min(candidates)[1]
                break
    return skills, saves


def _extract_skills_from_fields(fields):
    result = {}
    mapped = _field_map(fields)
    for skill, field_id in _SKILL_LEGACY_FIELDS.items():
        value = mapped.get(_normalise_key(field_id))
        if value:
            parsed = _signed_text(value)
            if parsed:
                result[skill] = parsed
    for key, value in mapped.items():
        if not key.startswith("знч"):
            continue
        abbreviation = key[3:]
        skill = _SKILL_ABBREVIATIONS.get(abbreviation)
        if skill and skill not in result:
            parsed = _signed_text(value)
            if parsed:
                result[skill] = parsed
    return result


def _extract_skills_from_text(text):
    result = {}
    aliases = {
        "акробатика": ("акробатика",), "анализ": ("анализ",),
        "атлетика": ("атлетика",), "восприятие": ("восприятие", "внимательность"),
        "выживание": ("выживание",), "выступление": ("выступление", "представление"),
        "запугивание": ("запугивание",), "история": ("история",),
        "ловкость рук": ("ловкость рук",), "магия": ("магия", "тайные знания"),
        "медицина": ("медицина", "лечение"), "обман": ("обман",),
        "природа": ("природа",), "проницательность": ("проницательность", "интуиция"),
        "религия": ("религия",), "скрытность": ("скрытность",),
        "убеждение": ("убеждение",), "уход за животными": ("уход за животными", "дрессировка"),
    }
    source = text or ""
    occurrences = []
    for skill, variants in aliases.items():
        for variant in variants:
            for match in re.finditer(
                rf"(?<![а-яa-z]){re.escape(variant)}(?![а-яa-z])",
                source, re.IGNORECASE,
            ):
                occurrences.append((match.start(), match.end(), skill))
    occurrences.sort()
    for index, (start, end, skill) in enumerate(occurrences):
        if skill in result:
            continue
        line_start = source.rfind("\n", 0, start) + 1
        line_end = source.find("\n", end)
        if line_end < 0:
            line_end = len(source)
        previous_skill_end = max(
            (other_end for _, other_end, _ in occurrences[:index]
             if other_end > line_start),
            default=line_start,
        )
        next_skill_start = min(
            (other_start for other_start, _, other_skill in occurrences[index + 1:]
             if other_skill != skill and other_start < line_end),
            default=line_end,
        )
        before = source[previous_skill_end:start]
        after = source[end:next_skill_start]
        bonus = re.search(r"(?<!\d)([+-]\s*\d{1,2}|0)(?!\d)", after)
        if not bonus:
            bonus = re.search(r"(?<!\d)([+-]\s*\d{1,2}|0)(?!\d)", before)
        if bonus:
            result[skill] = bonus.group(1).replace(" ", "")
    return result


def _extract_saves_from_text(text):
    result = {}
    source = text or ""
    section = re.search(
        r"(?is)(?:спасброски|saving\s+throws)(.{0,900})",
        source,
    )
    if not section:
        return result
    block = section.group(1)
    next_section = re.search(
        r"(?i)\b(?:навыки|умения|атаки|снаряжение|equipment|skills|features)\b",
        block,
    )
    if next_section:
        block = block[:next_section.start()]
    abilities = {
        "сила": ("сила", "сил"),
        "ловкость": ("ловкость", "лов"),
        "телосложение": ("телосложение", "тел"),
        "интеллект": ("интеллект", "инт"),
        "мудрость": ("мудрость", "муд"),
        "харизма": ("харизма", "хар"),
    }
    for ability, aliases in abilities.items():
        for alias in aliases:
            escaped = re.escape(alias)
            patterns = (
                rf"(?<![а-яa-z]){escaped}[^\n]{{0,28}}?([+-]\s*\d{{1,2}}|(?<!\d)0)(?!\d)",
                rf"(?<![а-яa-z])([+-]\s*\d{{1,2}}|(?<!\d)0)(?!\d)[^\n]{{0,20}}?{escaped}(?![а-яa-z])",
            )
            for pattern in patterns:
                match = re.search(pattern, block, re.IGNORECASE)
                if match:
                    result[ability] = match.group(1).replace(" ", "")
                    break
            if ability in result:
                break
    return result


def _extract_saves_from_fields(fields):
    result = {}
    aliases = {
        "сила": ("спбрсил", "спбрсила", "спбрstr"),
        "ловкость": ("спбрлов", "спбрловкость", "спбрdex"),
        "телосложение": ("спбртел", "спбртелосложение", "спбрcon"),
        "интеллект": ("спбринт", "спбринтеллект", "спбрint"),
        "мудрость": ("спбрмуд", "спбрмудрость", "спбрwis"),
        "харизма": ("спбрхар", "спбрхаризма", "спбрcha"),
    }
    mapped = _field_map(fields)
    for ability, names in aliases.items():
        for name in names:
            value = mapped.get(_normalise_key(name))
            if value:
                parsed = _signed_text(value)
                if parsed:
                    result[ability] = parsed
                    break
    return result


def _extract_attacks(fields, text, pages):
    attacks = []
    names = (
        ("text_95mtme", "атака1", "attack1"),
        ("text_96nzoa", "атака2", "attack2"),
        ("text_97iydj", "атака3", "attack3"),
    )
    bonuses = (
        ("text_101ohoi", "баб1", "бонусатаки1"),
        ("text_102yibj", "баб2", "бонусатаки2"),
        ("text_103rlae", "баб3", "бонусатаки3"),
    )
    damages = (
        ("text_107qvwl", "урон1", "damage1"),
        ("text_108aybq", "урон2", "damage2"),
        ("text_109slbn", "урон3", "damage3"),
    )
    for index in range(3):
        name = _field_value(fields, *names[index])
        if not name:
            continue
        attacks.append({
            "name": name,
            "attack_bonus": _signed_text(_field_value(fields, *bonuses[index])),
            "damage": _field_value(fields, *damages[index]),
        })
    if attacks:
        return attacks

    # Non-fillable and raster exports commonly place each attack in one row.
    for line in (text or "").splitlines():
        damage_match = re.search(
            r"(\d+\s*[кkдd]\s*\d+(?:\s*[+-]\s*\d+)?)\s*([а-яa-z]+)?",
            line, re.IGNORECASE,
        )
        if not damage_match:
            continue
        prefix = line[:damage_match.start()].strip(" •\t-—")
        bonus_matches = list(re.finditer(r"(?<!\w)[+-]?\d{1,2}(?!\w)", prefix))
        bonus = bonus_matches[-1].group(0) if bonus_matches else ""
        name = prefix[:bonus_matches[-1].start()].strip(" •\t-—") if bonus_matches else prefix
        if not name:
            continue
        attacks.append({
            "name": name,
            "attack_bonus": bonus,
            "damage": (damage_match.group(1) + " " + (damage_match.group(2) or "")).strip(),
        })
    if attacks:
        return attacks

    # Last fallback: pair words on the same baseline in the Aternia-style sheet.
    if pages:
        words = _page_words_to_dict(pages[0].get("words"))
        width = float(pages[0].get("width") or 595)
        rows = {}
        for word in words:
            y = (word["y0"] + word["y1"]) / 2
            if 365 <= y <= 440 and word["x0"] >= width * 0.36:
                row = round(y / 5) * 5
                rows.setdefault(row, []).append(word)
        for _, row_words in sorted(rows.items()):
            row_words.sort(key=lambda word: word["x0"])
            name = " ".join(
                word["text"] for word in row_words if width * 0.36 <= word["x0"] < width * 0.46
            ).strip()
            bonus = next(
                (word["text"] for word in row_words
                 if width * 0.47 <= word["x0"] < width * 0.54
                 and re.fullmatch(r"[+-]?\d{1,2}", word["text"])),
                "",
            )
            damage_words = [
                word["text"] for word in row_words if word["x0"] >= width * 0.53
            ]
            damage = " ".join(damage_words)
            if name and re.search(r"\d+\s*[кkдd]\s*\d+", damage, re.IGNORECASE):
                attacks.append({"name": name, "attack_bonus": bonus, "damage": damage})
    return attacks


def _extract_race_from_text(text):
    known = [
        "Гифф", "Грунг", "Человек", "Эльф", "Дварф", "Дварф",
        "Полурослик", "Гном", "Полуэльф", "Полуорк", "Тифлинг",
        "Драконорождённый", "Драконорожденный", "Орк", "Аасимар",
        "Генази", "Табакси", "Кенку", "Ящеролюд", "Гоблин",
    ]
    for race in known:
        match = re.search(rf"(?<![а-яё]){re.escape(race)}(?:\s*\([^()\n]+\))?", text or "", re.IGNORECASE)
        if match:
            return match.group(0).strip()
    return ""


def _extract_header_value(text, labels):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    wanted = {_normalise_key(label) for label in labels}
    other_headers = {
        "раса", "вид", "класс", "классиуровень", "подкласс", "уровень",
        "мировоззрение", "очкиопыта", "опыт", "имя", "имяперсонажа",
        "имяигрока", "номерdci", "предыстория", "background", "race",
        "class", "alignment", "experience",
    }
    for index, line in enumerate(lines):
        normalised = _normalise_key(line).rstrip(":")
        if normalised not in wanted:
            continue
        for following in lines[index + 1:index + 9]:
            following_key = _normalise_key(following).rstrip(":")
            if following_key in other_headers or not following_key:
                continue
            if re.fullmatch(r"[\W_]+", following):
                continue
            return following
    return ""


_BACKGROUND_NAMES = (
    "Гильдейский ремесленник", "Герой народа", "Беспризорник",
    "Благородный", "Чужеземец", "Аколит", "Аферист", "Артист",
    "Отшельник", "Мудрец", "Солдат", "Моряк", "Преступник",
    "Шарлатан", "Ремесленник", "Изобретатель", "Ученый", "Учёный",
    "Исследователь", "Придворный", "Странник", "Охотник",
)


def _extract_background_from_text(text, race=""):
    if race:
        race_pattern = re.compile(
            re.escape(race.split("(")[0].strip())
            + r"(?:\s*\([^()]*\))?\s+([^\n]+)",
            re.IGNORECASE,
        )
        for line in (text or "").splitlines():
            match = race_pattern.search(line)
            if match:
                tokens = match.group(1).strip().split()
                if tokens:
                    candidate = tokens[0].strip(",;:")
                    if (
                        not candidate.startswith("(")
                        and _normalise_key(candidate) not in {
                            "нейтральнодобрый", "истинно", "хаотично",
                            "законнодобрый", "нейтральный", "злой",
                        }
                        and not re.fullmatch(r"\d+", candidate)
                    ):
                        return candidate

    for background in sorted(_BACKGROUND_NAMES, key=len, reverse=True):
        if re.search(
            rf"(?<![а-яё]){re.escape(background)}(?![а-яё])",
            text or "", re.IGNORECASE,
        ):
            return background
    return ""


def _extract_character_header(fields, text, pages):
    class_raw = _field_value(
        fields, "text_2qgox_class", "class", "класс", "fill_49", "Класс и уровень",
    )
    subclass = _field_value(fields, "text_3bfkv_subclass", "subclass", "подкласс")
    level_raw = _field_value(fields, "text_4deth", "level", "уровень")
    if not class_raw:
        for line in (text or "").splitlines():
            candidate = line.strip()
            if re.search(r"(?:уровень\s*\d+|\)\s*\d{1,2}\s*$)", candidate, re.IGNORECASE):
                class_raw = candidate
                break
    if class_raw:
        match = re.match(r"(.+?)\s*\((.+?)\)\s*(\d{1,2})?\s*$", class_raw)
        if match:
            class_name = match.group(1).strip()
            inside = match.group(2).strip()
            subclass = subclass or (inside if not re.match(r"уровень\s*\d+", inside, re.I) else "")
            if not level_raw:
                inside_level = re.search(r"\d{1,2}", inside)
                level_raw = match.group(3) or (inside_level.group(0) if inside_level else "")
        else:
            class_name = class_raw
    else:
        class_name = ""

    if not class_name:
        match = re.search(r"(?im)^\s*([^\n()]{2,30})\s*\(\s*(?:уровень\s*)?(\d{1,2})\s*\)", text or "")
        if match:
            class_name = match.group(1).strip()
            level_raw = level_raw or match.group(2)

    level = _integer(level_raw, minimum=1, maximum=20)
    background = _field_value(fields, "text_2qgox", "background", "предыстория", "fill_1")
    race = _field_value(fields, "text_3bfkv", "race", "раса", "вид", "fill_2")
    if not race:
        race = _extract_race_from_text(text)
    if not background:
        background = _extract_header_value(text, ("предыстория", "background"))
    if not background:
        background = _extract_background_from_text(text, race)
    name = _field_value(fields, "text_1imkp", "имя персонажа", "charactername", "name")
    if not name and pages:
        words = _page_words_to_dict(pages[0].get("words"))
        page_height = float(pages[0].get("height") or 842)
        candidates = [
            word for word in words
            if word["y0"] < page_height * 0.15
            and word["x0"] < float(pages[0].get("width") or 595) * 0.36
            and len(_normalise_key(word["text"])) >= 4
            and _normalise_key(word["text"]) not in {
                "dungeons", "dragons", "раса", "предыстория", "мировоззрение",
                "имя", "персонажа", "персонаж", "уровень", "класс",
            }
        ]
        if candidates:
            name = min(candidates, key=lambda word: (word["y0"], word["x0"]))["text"]
    if not name:
        lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
        for candidate in lines[:8]:
            normalised = _normalise_key(candidate)
            if (
                len(candidate) >= 3
                and not re.search(r"(?i)dungeons|dragons|расы?|класс|предыстория|уровень|мировоззрение", candidate)
                and not re.search(r"\d", candidate)
                and normalised not in {"имяперсонажа", "имя", "персонаж"}
            ):
                tokens = re.findall(r"[А-ЯЁа-яё][А-ЯЁа-яё'-]{2,}", candidate)
                if tokens:
                    name = tokens[0]
                    break
    if not name:
        name = "Неизвестный персонаж"

    # OCR may return "Воин (Мастер боя) 7" while some official forms keep
    # class and subclass in separate fields.
    if class_name and not subclass:
        m = re.search(r"\(([^()\n]+)\)", class_raw or "")
        if m and not re.search(r"уровень", m.group(1), re.I):
            subclass = m.group(1).strip()
    return name, race, class_name, subclass, level, background


def _parse_ability_values(fields, pages):
    result = {}
    for key, aliases in _ABILITY_ALIASES.items():
        value = _field_value(fields, *aliases)
        number = _integer(value, minimum=1, maximum=30)
        if number is not None:
            result[key] = number
    if pages:
        for key, number in _spatial_ability_scores(pages[0]).items():
            result.setdefault(key, number)
    return result


def _parse_saving_throws(fields, pages):
    result = _extract_saves_from_fields(fields)
    if pages:
        _, spatial = _spatial_skills_and_saves(pages[0])
        for key, value in spatial.items():
            result.setdefault(key, value)
    return result


def _spatial_hp_pair(page):
    """Read split current/max HP widgets beside a 'Максимум хитов' label."""
    words = _page_words_to_dict(page.get("words"))
    maximum_label = next(
        (word for word in words if _normalise_key(word["text"]) == "максимум"),
        None,
    )
    hits_label = next(
        (
            word for word in words
            if _normalise_key(word["text"]) in {"хитов", "хиты", "хп"}
            and maximum_label is not None
            and abs(word["y0"] - maximum_label["y0"]) <= 8
            and -35 <= word["x0"] - maximum_label["x1"] <= 45
        ),
        None,
    )
    if maximum_label is None or hits_label is None:
        return None, None

    lx = (maximum_label["x0"] + hits_label["x1"]) / 2
    ly = (maximum_label["y0"] + maximum_label["y1"]) / 2
    current_candidates = []
    maximum_candidates = []
    for word in words:
        token = word["text"].replace(" ", "")
        cx = (word["x0"] + word["x1"]) / 2
        cy = (word["y0"] + word["y1"]) / 2
        if cx < hits_label["x1"] - 2 or abs(cx - lx) > 115:
            continue
        if re.fullmatch(r"\d{1,3}", token) and abs(cy - ly) <= 9:
            current_candidates.append((abs(cx - lx), int(token)))
        slash_match = re.fullmatch(r"/(\d{1,3})", token)
        if slash_match and 0 <= cy - ly <= 32:
            maximum_candidates.append((abs(cx - lx) + abs((cy - ly) - 16), int(slash_match.group(1))))
    current = min(current_candidates)[1] if current_candidates else None
    maximum = min(maximum_candidates)[1] if maximum_candidates else None
    return current, maximum


def _extract_raster_stat_row(text):
    """Read the ordered stat strip used by raster exports of modern sheets."""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    for index, line in enumerate(lines):
        normalised = _normalise_key(line)
        if not (
            ("кд" in normalised or "кз" in normalised)
            and ("максхит" in normalised or "максhp" in normalised or "максхп" in normalised)
            and ("инициатива" in normalised or "иниц" in normalised)
        ):
            continue
        candidates = []
        for offset in (-2, -1, 1, 2):
            pos = index + offset
            if not 0 <= pos < len(lines):
                continue
            values = re.findall(r"(?<!\d)[+-]?\s*\d{1,3}(?!\d)", lines[pos])
            if len(values) >= 2:
                numbers = []
                for item in values:
                    try:
                        numbers.append(int(item.replace(" ", "")))
                    except ValueError:
                        continue
                if len(numbers) >= 2:
                    candidates.append((abs(offset), numbers))
        if candidates:
            numbers = min(candidates, key=lambda item: item[0])[1]
            ac, maximum = numbers[0], numbers[1]
            if 1 <= ac <= 40 and 1 <= maximum <= 999:
                return ac, maximum
    return None, None


def _spatial_stat_strip(page):
    """Bind AC/max HP numbers to their labels by column (not by position)."""
    words = _page_words_to_dict(page.get("words"))
    if not words:
        return None, None

    def find_label(aliases):
        wanted = {_normalise_key(alias) for alias in aliases}
        candidates = [
            word for word in words
            if _normalise_key(word["text"]) in wanted
            or any(_normalise_key(word["text"]).startswith(alias) for alias in wanted if alias)
        ]
        return min(candidates, key=lambda word: (word["y0"], word["x0"])) if candidates else None

    def number_below(label):
        if label is None:
            return None
        lx = (label["x0"] + label["x1"]) / 2
        best = None
        for word in words:
            token = word["text"].replace(" ", "")
            if not re.fullmatch(r"[+-]?\d{1,3}", token):
                continue
            cx = (word["x0"] + word["x1"]) / 2
            cy = (word["y0"] + word["y1"]) / 2
            dy = cy - label["y1"]
            if not -5 <= dy <= 90:
                continue
            score = abs(cx - lx) + abs(dy - 25)
            if best is None or score < best[0]:
                best = (score, int(token))
        return best[1] if best else None

    ac = number_below(find_label(("кд", "кз", "armorclass", "ac")))
    maximum = number_below(find_label(("максhp", "максхп", "максхитов", "макс", "maxhp")))
    if ac is not None and not 1 <= ac <= 40:
        ac = None
    if maximum is not None and not 1 <= maximum <= 999:
        maximum = None
    return ac, maximum


def _extract_alignment_and_experience(fields, text):
    alignment = _field_value(
        fields, "text1", "мировоззрение", "alignment",
    )
    known_alignments = (
        "Истинно нейтральный", "Нейтрально-добрый", "Законно-добрый",
        "Хаотично-добрый", "Законно-нейтральный", "Хаотично-нейтральный",
        "Нейтрально-злой", "Законно-злой", "Хаотично-злой",
    )
    if not alignment:
        for value in sorted(known_alignments, key=len, reverse=True):
            if re.search(rf"(?<![а-яё]){re.escape(value)}(?![а-яё])", text or "", re.I):
                alignment = value
                break

    experience = _field_value(fields, "опыт", "очки опыта", "experience", "xp")
    if not experience:
        match = re.search(
            r"(?:очки\s+опыта|опыт|experience|xp)\s*[:=]?\s*(\d{1,7})",
            text or "", re.IGNORECASE,
        )
        if match:
            experience = match.group(1)
    if not experience and alignment:
        for line in (text or "").splitlines():
            if alignment.casefold() in line.casefold():
                match = re.search(r"(?<!\d)(\d{1,7})(?!\d)", line)
                if match:
                    experience = match.group(1)
                    break
    return alignment, experience


def parse_character(pdf_data):
    fields = pdf_data.get("fields") or {}
    text = pdf_data.get("text") or ""
    pages = pdf_data.get("pages") or []

    name, race, char_class, subclass, level, background = _extract_character_header(
        fields, text, pages,
    )
    abilities = _parse_ability_values(fields, pages)
    raster_ac, raster_max_hp = _extract_raster_stat_row(text)
    if pages:
        spatial_ac, spatial_max_hp = _spatial_stat_strip(pages[0])
        if spatial_ac is not None:
            raster_ac = spatial_ac
        if spatial_max_hp is not None:
            raster_max_hp = spatial_max_hp
    spatial_current_hp, spatial_max_hp = (
        _spatial_hp_pair(pages[0]) if pages else (None, None)
    )

    armor_class = _integer(
        _field_value(fields, "text_6agjh", "armorclass", "ac", "кз", "кд",
                     "класс защиты", "класс доспеха"),
        minimum=1, maximum=40,
    )
    if armor_class is None:
        armor_class = _near_label_number(
            pages[0], ("кд", "кз", "armorclass", "classarmor"),
            y_direction="above", x_tolerance=100,
        ) if pages else None
    if armor_class is None and raster_ac is not None:
        armor_class = raster_ac
    if armor_class is None:
        match = re.search(
            r"(?:(\d{1,2})\s*(?:кд|кз)\b|(?:кд|кз|класс\s+(?:защиты|доспеха))\s*[:=]?\s*(\d{1,2}))",
            text, re.IGNORECASE,
        )
        if match:
            armor_class = int(match.group(1) or match.group(2))

    # HP slash pairs are common, but flattened PDFs may also contain
    # fractions for spell slots or other resources before the HP field.
    # Keep the first pair only as a fallback; explicit HP labels and widgets
    # below take precedence.
    current_hp = spatial_current_hp
    max_hp = spatial_max_hp
    labelled_pair = re.search(
        r"(?:(\d{1,3})\s*/\s*(\d{1,3})\s*(?:тек\.?\s*)?(?:хп|хитов?)\b|"
        r"\b(?:хп|хиты|hit\s*points)\s*[:=]?\s*(\d{1,3})\s*/\s*(\d{1,3}))",
        text, re.IGNORECASE,
    )
    pairs = list(re.finditer(r"(?<!\d)(\d{1,3})\s*/\s*(\d{1,3})(?!\d)", text))
    pair = pairs[0] if pairs else None
    if pages and len(pairs) == 1:
        spatial_labels = {
            _normalise_key(word["text"])
            for word in _page_words_to_dict(pages[0].get("words"))
        }
        if {"максимум", "хитов"}.issubset(spatial_labels):
            # Some flattened exports split the HP label and its "0 /26"
            # value into separate PDF words, so the text stream has no
            # inline label. With exactly one slash pair it is unambiguous.
            current_hp = int(pair.group(1))
            max_hp = int(pair.group(2))

    current_widget = _field_value(
        fields, "currenthp", "текущий hp", "текущие хиты", "текущие hp",
        "хиты текущие",
    )
    max_widget = _field_value(
        fields, "text_9efgi", "maxhp", "max hit points", "maximum hit points",
        "макс,хп", "макс хп", "максимум хитов", "макс. хиты", "макс хитов",
    )
    if current_hp is None and current_widget:
        current_hp = _integer(current_widget, minimum=0, maximum=999)
    if current_hp is None:
        # Some flattened 2024 sheets expose the current HP as a standalone
        # value next to the explicit "Текущие хиты" label, not as an HP pair.
        current_match = re.search(
            r"(?:текущ(?:ие|их)\s+хиты|тек\.?\s*хп|current\s+hp)\s*[:=]?\s*(\d{1,3})",
            text, re.IGNORECASE,
        )
        if current_match:
            current_hp = int(current_match.group(1))
    if max_hp is None and max_widget:
        max_hp = _integer(max_widget, minimum=1, maximum=999)

    if max_hp is None and raster_max_hp is not None:
        max_hp = raster_max_hp
    if max_hp is None and pages:
        max_hp = _near_label_number(
            pages[0], ("макс", "maxhp", "maximum"),
            y_direction="above", y_tolerance=60, x_tolerance=110,
        )
    if max_hp is None:
        match = re.search(
            r"(?:(\d{1,3})\s*(?:макс\.?\s*(?:хп|хитов)|max\s*hp)|"
            r"(?:макс\.?\s*(?:хп|хитов)|max\s*hp)\s*[:=]?\s*(\d{1,3}))",
            text, re.IGNORECASE,
        )
        if match:
            max_hp = int(match.group(1) or match.group(2))

    # Old generated widget IDs in one common sheet: text_6agjh is AC,
    # text_9efgi is max HP. Keep this explicit mapping isolated.
    if max_hp is None:
        legacy_max = _integer(_field_value(fields, "text_9efgi"), minimum=1, maximum=999)
        if legacy_max is not None:
            max_hp = legacy_max

    # Prefer an explicitly labelled HP pair. A generic slash pair is
    # accepted only when its maximum agrees with the independently parsed
    # maximum HP (or when no other maximum was available).
    if labelled_pair:
        # A labelled HP pair is stronger evidence than a nearby standalone
        # number. Spatial PDF extraction can otherwise mistake AC (e.g. 15)
        # for the maximum HP when the actual widget is flattened as "0 /26".
        if labelled_pair.group(1) is not None:
            labelled_current = int(labelled_pair.group(1))
            labelled_maximum = int(labelled_pair.group(2))
        else:
            labelled_current = int(labelled_pair.group(3))
            labelled_maximum = int(labelled_pair.group(4))
        if current_hp is None:
            current_hp = labelled_current
        max_hp = labelled_maximum
    if current_hp is None and pair:
        pair_current, pair_max = int(pair.group(1)), int(pair.group(2))
        if max_hp is None or pair_max == max_hp:
            current_hp = pair_current
            if max_hp is None:
                max_hp = pair_max

    if current_hp is None:
        current_hp = max_hp
    if current_hp is None:
        hp_value = _field_value(fields, "hp", "хп", "хиты", "текущий hp")
        current_hp = _integer(hp_value, minimum=0, maximum=999)
    if max_hp is None and current_hp is not None:
        max_hp = current_hp

    initiative = _field_value(fields, "text_13wrft", "иниц", "инициатива", "initiative")
    initiative = _signed_text(initiative)
    if not initiative and pages:
        value = _near_label_number(pages[0], ("инициатива", "initiative"), x_tolerance=100)
        initiative = str(value) if value is not None else ""

    speed = _field_value(fields, "text_14lvnq", "скорость", "speed")
    if not speed and pages:
        value = _near_label_number(pages[0], ("скорость", "speed"), x_tolerance=100)
        speed = str(value) if value is not None else ""
    if not speed:
        match = re.search(r"(\d{1,3})\s*(?:фт|фут(?:ов|а)?|м(?:/с)?|ft|feet)\b", text, re.I)
        if match:
            speed = match.group(0)

    proficiency_bonus = _signed_text(_field_value(
        fields, "бм", "бонус мастерства", "proficiency bonus", "text_427aebp",
    ))
    if not proficiency_bonus and pages:
        value = _near_label_number(
            pages[0], ("мастерство", "бонус владения", "proficiency"),
            x_tolerance=100,
        )
        proficiency_bonus = str(value) if value is not None else ""

    passive_perception = _field_value(
        fields, "text_16wgea", "пас.восприятие", "пассивное восприятие", "passive perception",
    )
    if not passive_perception and pages:
        value = _near_label_number(
            pages[0], ("пасс", "пассивное", "passive"),
            y_direction="any", y_tolerance=25, x_tolerance=100,
        )
        passive_perception = str(value) if value is not None else ""
    if not passive_perception:
        match = re.search(r"(?:пассивн\w*\s+восприят\w*|пас\.?\s*восприятие)\s*[:=]?\s*(\d{1,2})", text, re.I)
        if match:
            passive_perception = match.group(1)

    hit_dice = _field_value(fields, "text_12kvai", "костихитов", "кость хитов", "hd1")
    if not hit_dice:
        match = re.search(r"(\d{1,2}\s*[кkкd]\s*\d{1,2})\s*(?:кости?\s*хитов)?", text, re.I)
        if match:
            hit_dice = match.group(1).replace(" ", "")

    skills = _extract_skills_from_fields(fields)
    if pages:
        spatial_skills, _ = _spatial_skills_and_saves(pages[0])
        for key, value in spatial_skills.items():
            skills.setdefault(key, value)
    for key, value in _extract_skills_from_text(text).items():
        skills.setdefault(key, value)

    saving_throws = _parse_saving_throws(fields, pages)
    for key, value in _extract_saves_from_text(text).items():
        saving_throws.setdefault(key, value)
    attacks = _extract_attacks(fields, text, pages)

    languages = _field_value(
        fields, "textarea_259fnwq", "языки1", "languages", "языки",
    )
    if not languages:
        match = re.search(r"(?im)^\s*языки\s*:\s*([^\n]+)", text)
        if match:
            languages = match.group(1).strip()

    equipment = _field_value(
        fields, "textarea_260nudr", "снаряжение", "экипировка", "inventory",
    )
    if not equipment:
        lines = (text or "").splitlines()
        for index, line in enumerate(lines):
            if _normalise_key(line) in {"снаряжение", "экипировка", "equipment"}:
                equipment = " ".join(x.strip() for x in lines[index + 1:index + 12] if x.strip())
                break

    features = _field_value(
        fields, "textarea_93szqe", "классовыеумения", "классовые черты",
        "features", "умения и особенности",
    )
    racial_traits = _field_value(
        fields, "textarea_91jawi", "расовые черты", "особенности вида", "racial traits",
    )
    feats = _field_value(fields, "textarea_92aaks", "черты", "feats")
    if not features:
        feature_section = re.search(
            r"(?is)(?:классовые умения|классовые черты|умения и особенности)\s*([\s\S]{0,2500})",
            text,
        )
        if feature_section:
            features = feature_section.group(1).strip()[:2500]

    details = {
        "skills": skills,
        "saving_throws": saving_throws,
        "attacks": attacks,
        "initiative": initiative,
        "speed": speed,
        "proficiency_bonus": proficiency_bonus,
        "passive_perception": passive_perception,
        "hit_dice": hit_dice,
        "languages": languages,
        "equipment": equipment,
        "features": features,
        "racial_traits": racial_traits,
        "feats": feats,
    }

    parser_warnings = []
    if not armor_class:
        parser_warnings.append("Класс защиты не распознан.")
    if not max_hp:
        parser_warnings.append("Максимум хитов не распознан.")
    if not skills:
        parser_warnings.append("Бонусы навыков не найдены; проверки могут потребовать ручного уточнения.")
    if pdf_data.get("ocr_unavailable") and not text.strip():
        parser_warnings.append(
            "PDF состоит из изображений, но OCR недоступен: установи Tesseract и русский языковой пакет. "
            "Linux Mint: sudo apt install tesseract-ocr tesseract-ocr-rus"
        )

    alignment, experience = _extract_alignment_and_experience(fields, text)

    return {
        "name": name,
        "class": char_class,
        "subclass": subclass,
        "background": background,
        "race": race,
        "level": str(level) if level is not None else "",
        "experience": experience,
        "alignment": alignment,
        "hp": str(current_hp) if current_hp is not None else "",
        "max_hp": str(max_hp) if max_hp is not None else "",
        "armor_class": str(armor_class) if armor_class is not None else "",
        "strength": str(abilities.get("strength", "")),
        "dexterity": str(abilities.get("dexterity", "")),
        "constitution": str(abilities.get("constitution", "")),
        "intelligence": str(abilities.get("intelligence", "")),
        "wisdom": str(abilities.get("wisdom", "")),
        "charisma": str(abilities.get("charisma", "")),
        "skills": skills,
        "saving_throws": saving_throws,
        "attacks": attacks,
        "initiative": initiative,
        "speed": speed,
        "proficiency_bonus": proficiency_bonus,
        "passive_perception": passive_perception,
        "hit_dice": hit_dice,
        "languages": languages,
        "equipment": equipment,
        "features": features,
        "racial_traits": racial_traits,
        "feats": feats,
        "parser_warnings": parser_warnings,
        "fields": fields,
        "raw_text": text,
        "pdf_hash": pdf_data["sha256"],
    }

def save_pending(vk_user_id, character):
    with connect() as db:
        db.execute(
            """INSERT OR REPLACE INTO pending_characters (vk_user_id, data)
               VALUES (?, ?)""",
            (vk_user_id, json.dumps(character, ensure_ascii=False))
        )


def get_pending(vk_user_id):
    with connect() as db:
        row = db.execute(
            "SELECT data FROM pending_characters WHERE vk_user_id = ?",
            (vk_user_id,)
        ).fetchone()
    return json.loads(row[0]) if row else None


def cancel_pending(vk_user_id):
    with connect() as db:
        db.execute(
            "DELETE FROM pending_characters WHERE vk_user_id = ?",
            (vk_user_id,)
        )


def save_character(vk_user_id, character):
    with connect() as db:
        duplicate = db.execute(
            """SELECT id FROM characters
               WHERE vk_user_id = ? AND pdf_hash = ? AND active = 1""",
            (vk_user_id, character["pdf_hash"])
        ).fetchone()

        if duplicate:
            return None, "Этот PDF уже импортирован."

        cursor = db.execute(
            """INSERT INTO characters (vk_user_id, name, data, pdf_hash)
               VALUES (?, ?, ?, ?)""",
            (
                vk_user_id,
                character["name"],
                json.dumps(character, ensure_ascii=False),
                character["pdf_hash"]
            )
        )
        return cursor.lastrowid, "Персонаж сохранён."


def list_characters(vk_user_id):
    with connect() as db:
        return db.execute(
            """SELECT id, name FROM characters
               WHERE vk_user_id = ? AND active = 1 ORDER BY id""",
            (vk_user_id,)
        ).fetchall()


def get_character(vk_user_id, character_id, peer_id=None):
    with connect() as db:
        row = db.execute(
            """SELECT id, name, data FROM characters
               WHERE id = ? AND vk_user_id = ? AND active = 1""",
            (character_id, vk_user_id)
        ).fetchone()
        campaign_id = _campaign_id_for_peer_db(db, peer_id)
        if row and campaign_id:
            data = json.loads(row[2])
            state = _get_campaign_character_state_db(
                db, campaign_id, vk_user_id, character_id, data
            )
            row = (row[0], row[1], json.dumps(
                _overlay_campaign_state(data, state), ensure_ascii=False
            ))
    return row


def request_delete(vk_user_id, character_id):
    if not get_character(vk_user_id, character_id):
        return False

    with connect() as db:
        db.execute(
            """INSERT OR REPLACE INTO pending_deletions
               (vk_user_id, character_id) VALUES (?, ?)""",
            (vk_user_id, character_id)
        )
    return True


def cancel_delete(vk_user_id):
    """Cancel the pending character archive request for one VK owner."""
    with connect() as db:
        db.execute(
            "DELETE FROM pending_deletions WHERE vk_user_id = ?",
            (vk_user_id,),
        )


def _archive_character_in_db(db, vk_user_id, character_id):
    character = db.execute(
        """SELECT id, name, data FROM characters
           WHERE id = ? AND vk_user_id = ? AND active = 1""",
        (character_id, vk_user_id),
    ).fetchone()
    if not character:
        return None

    db.execute(
        """INSERT INTO character_archive
           (character_id, vk_user_id, name, data)
           VALUES (?, ?, ?, ?)""",
        (character[0], vk_user_id, character[1], character[2]),
    )
    db.execute(
        "UPDATE characters SET active = 0 WHERE id = ? AND vk_user_id = ?",
        (character_id, vk_user_id),
    )

    # Do not leave an archived hero selected as the VK user's active character.
    tables = {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    if "active_characters" in tables:
        db.execute(
            "DELETE FROM active_characters WHERE vk_user_id = ? AND character_id = ?",
            (vk_user_id, character_id),
        )
    if "campaign_active_characters" in tables:
        db.execute(
            "DELETE FROM campaign_active_characters WHERE vk_user_id = ? AND character_id = ?",
            (vk_user_id, character_id),
        )
    db.execute(
        "DELETE FROM pending_deletions WHERE vk_user_id = ? AND character_id = ?",
        (vk_user_id, character_id),
    )
    return {"id": character[0], "vk_user_id": vk_user_id, "name": character[1]}


def archive_character_by_id(character_id):
    """Archive one active character from the local GM panel.

    This is a soft-delete: the original character row is retained with
    active=0 and a complete copy is added to character_archive.
    """
    with connect() as db:
        row = db.execute(
            "SELECT vk_user_id FROM characters WHERE id = ? AND active = 1",
            (character_id,),
        ).fetchone()
        if not row:
            return None
        return _archive_character_in_db(db, row[0], character_id)


def confirm_delete(vk_user_id):
    with connect() as db:
        row = db.execute(
            """SELECT character_id FROM pending_deletions
               WHERE vk_user_id = ?""",
            (vk_user_id,)
        ).fetchone()
        if not row:
            return None

        result = _archive_character_in_db(db, vk_user_id, row[0])
        if not result:
            db.execute(
                "DELETE FROM pending_deletions WHERE vk_user_id = ?",
                (vk_user_id,),
            )
            return None
        return result["name"]


def list_archived_characters(vk_user_id=None):
    """List soft-archived characters (optionally only one VK owner's)."""
    with connect() as db:
        if not _table_exists(db, "character_archive"):
            return []
        query = """
            SELECT c.id, c.vk_user_id, c.name, MAX(a.deleted_at)
            FROM characters c
            JOIN character_archive a ON a.character_id = c.id
            WHERE c.active = 0
        """
        params: list = []
        if vk_user_id is not None:
            query += " AND c.vk_user_id = ?"
            params.append(int(vk_user_id))
        query += " GROUP BY c.id ORDER BY c.name"
        rows = db.execute(query, params).fetchall()
    return [
        {"id": row[0], "vk_user_id": row[1], "name": row[2], "deleted_at": row[3]}
        for row in rows
    ]


def restore_archived_character(character_id, vk_user_id=None):
    """Return an archived character to the active list.

    The original character row was retained on archiving, and campaign
    runtime states (``campaign_character_states``) are never deleted, so
    restoring only flips ``active`` back and drops the archive copy. The
    hero is deliberately not auto-selected anywhere: pick it explicitly
    with ``/персонаж выбрать ID`` (in a campaign) or in the panel.
    """
    with connect() as db:
        query = "SELECT id, vk_user_id, name FROM characters WHERE id = ? AND active = 0"
        params: list = [int(character_id)]
        if vk_user_id is not None:
            query += " AND vk_user_id = ?"
            params.append(int(vk_user_id))
        row = db.execute(query, params).fetchone()
        if not row:
            return None
        db.execute(
            "UPDATE characters SET active = 1 WHERE id = ? AND vk_user_id = ?",
            (int(character_id), int(row[1])),
        )
        db.execute(
            "DELETE FROM character_archive WHERE character_id = ?",
            (int(character_id),),
        )
        if _table_exists(db, "pending_deletions"):
            db.execute(
                "DELETE FROM pending_deletions WHERE character_id = ?",
                (int(character_id),),
            )
        return {"id": row[0], "vk_user_id": row[1], "name": row[2]}


def init_active_characters():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS active_characters (
                vk_user_id INTEGER PRIMARY KEY,
                character_id INTEGER NOT NULL
            )
        """)
        _campaign_state_tables(db)


def select_character(vk_user_id, character_id, peer_id=None):
    character = get_character(vk_user_id, character_id)
    if not character:
        return False

    with connect() as db:
        _campaign_state_tables(db)
        campaign_id = _campaign_id_for_peer_db(db, peer_id)
        if campaign_id:
            db.execute(
                "DELETE FROM campaign_character_exclusions WHERE campaign_id = ? AND vk_user_id = ?",
                (campaign_id, int(vk_user_id)),
            )
            db.execute(
                """INSERT INTO campaign_active_characters
                   (campaign_id, vk_user_id, character_id)
                   VALUES (?, ?, ?)
                   ON CONFLICT(campaign_id, vk_user_id) DO UPDATE SET
                     character_id=excluded.character_id,
                     updated_at=CURRENT_TIMESTAMP""",
                (campaign_id, int(vk_user_id), int(character_id)),
            )
        else:
            db.execute("""
                INSERT OR REPLACE INTO active_characters
                (vk_user_id, character_id) VALUES (?, ?)
            """, (vk_user_id, character_id))
    return True


def get_active_character(vk_user_id, peer_id=None):
    with connect() as db:
        _campaign_state_tables(db)
        campaign_id = _campaign_id_for_peer_db(db, peer_id)
        row = None
        if campaign_id:
            excluded = db.execute(
                """SELECT 1 FROM campaign_character_exclusions
                   WHERE campaign_id = ? AND vk_user_id = ?""",
                (campaign_id, int(vk_user_id)),
            ).fetchone()
            if excluded:
                return None
            row = db.execute("""
                SELECT c.id, c.name, c.data
                FROM campaign_active_characters a
                JOIN characters c ON c.id = a.character_id
                WHERE a.campaign_id = ? AND a.vk_user_id = ? AND c.active = 1
            """, (campaign_id, vk_user_id)).fetchone()
        if row is None and not campaign_id:
            # Legacy fallback applies only outside a campaign. Inside one,
            # the hero must be chosen explicitly for that campaign
            # (select_character(..., peer_id=...)); a new campaign without
            # an explicit choice therefore has no active character instead
            # of silently inheriting the global selection.
            row = db.execute("""
                SELECT c.id, c.name, c.data
                FROM active_characters a
                JOIN characters c ON c.id = a.character_id
                WHERE a.vk_user_id = ? AND c.active = 1
            """, (vk_user_id,)).fetchone()
        if not row:
            return None
        data = json.loads(row[2])
        if campaign_id:
            state = _get_campaign_character_state_db(
                db, campaign_id, vk_user_id, row[0], data
            )
            data = _overlay_campaign_state(data, state)

    return {"id": row[0], "name": row[1], "data": data}



def _parse_hp_value(value):
    import re
    value = str(value or "").strip()
    match = re.search(r"(\d+)\s*(?:/|из)\s*(\d+)", value, re.I)
    if match:
        return int(match.group(1)), int(match.group(2))
    match = re.search(r"\d+", value)
    if match:
        number = int(match.group(0))
        return number, number
    return None, None


def _safe_positive_int(value):
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def initiative_bonus(data) -> int | None:
    """Single source for a sheet's initiative modifier across import paths.

    PDF imports store the signed top-level ``initiative``; older sheets may
    only carry the raw form widget. Dice20 import writes the computed
    bonus top-level. Returns ``None`` when no sheet value exists (combat
    then falls back to the DEX modifier, and the panel shows no bonus).
    """
    if not isinstance(data, dict):
        return None
    candidates = [data.get("initiative")]
    fields = data.get("fields") if isinstance(data.get("fields"), dict) else {}
    candidates.append(_field_value(fields, "text_13wrft", "иниц", "инициатива", "initiative"))
    for value in candidates:
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        match = re.search(r"[+-]?\d{1,2}", str(value))
        if match:
            number = int(match.group(0))
            if -20 <= number <= 20:
                return number
            return None
    return None


def audit_character_db(db_path=None) -> dict:
    """Read-only integrity/orphan audit for campaign.db (backup copies too).

    Reports the schema stamp and dangling references from runtime tables
    to ``characters``. Missing optional tables are skipped, not errors.
    """
    path = str(db_path or DB_PATH)
    report: dict = {"path": path, "schema_version": None, "orphans": {}, "ok": True}
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
        tables = {
            row[0] for row in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "schema_meta" in tables:
            row = db.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            report["schema_version"] = row[0] if row else None
        checks = {
            "campaign_character_states": "character_id",
            "character_wallets": "character_id",
            "character_inventory": "character_id",
            "trade_offers": "character_id",
            "trade_ledger": "character_id",
            "character_archive": "character_id",
        }
        for table, column in checks.items():
            if table not in tables or "characters" not in tables:
                continue
            columns = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            if column not in columns:
                continue
            count = db.execute(
                f"SELECT COUNT(*) FROM {table} t WHERE NOT EXISTS "
                f"(SELECT 1 FROM characters c WHERE c.id = t.{column})"
            ).fetchone()[0]
            report["orphans"][table] = int(count)
            if count:
                report["ok"] = False
    return report


def _has_legacy_swapped_hp_ac(data):
    """Detect records imported by the old swapped-widget mapping.

    For this D&D sheet, text_6agjh is AC and text_9efgi is maximum HP.
    Older imports stored text_6agjh as current HP.
    """
    fields = data.get("fields") or {}
    armor_widget = _safe_positive_int(fields.get("text_6agjh"))
    maximum_widget = _safe_positive_int(fields.get("text_9efgi"))
    imported_hp = _safe_positive_int(data.get("hp"))
    imported_max = _safe_positive_int(data.get("max_hp"))
    imported_ac = _safe_positive_int(data.get("armor_class"))
    return bool(
        armor_widget
        and maximum_widget
        and maximum_widget > armor_widget
        and imported_hp == armor_widget
        and imported_ac == armor_widget
        and imported_max == maximum_widget
    )


def get_game_state(character):
    data = character["data"]
    state = data.get("game_state")
    if not isinstance(state, dict):
        state = {}
        data["game_state"] = state

    current, parsed_maximum = _parse_hp_value(data.get("hp"))
    declared_maximum = _safe_positive_int(data.get("max_hp"))

    if _has_legacy_swapped_hp_ac(data):
        # The old parser mistook AC (19) for HP while retaining max HP (81).
        # If state still contains that imported duplicate, the character
        # starts at full HP; otherwise preserve actual damage.
        old_ac = _safe_positive_int(data.get("armor_class"))
        existing_current = _safe_positive_int(state.get("current_hp"))
        if existing_current is None or existing_current == old_ac:
            state["current_hp"] = declared_maximum
        else:
            state["current_hp"] = min(existing_current, declared_maximum)
        state["max_hp"] = declared_maximum
        data["hp"] = str(state["current_hp"])
    else:
        # max_hp from the PDF is authoritative; don't replace it with a
        # single current-HP value merely because the latter was parsed first.
        if "max_hp" not in state:
            initial_maximum = declared_maximum or parsed_maximum
            if initial_maximum is not None:
                state["max_hp"] = initial_maximum
        elif declared_maximum is not None:
            state_maximum = _safe_positive_int(state.get("max_hp"))
            if state_maximum is None or (
                parsed_maximum is not None
                and state_maximum == parsed_maximum
                and declared_maximum > state_maximum
            ):
                state["max_hp"] = declared_maximum

        if "current_hp" not in state:
            initial_current = current
            if initial_current is None:
                initial_current = state.get("max_hp")
            if initial_current is not None:
                state["current_hp"] = initial_current

    if not isinstance(state.get("extra_inventory"), list):
        state["extra_inventory"] = []
    return state

def _campaign_id_for_peer_db(db, peer_id):
    if peer_id is None:
        return None
    tables = {
        row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }
    if "realm_vk_campaigns" not in tables:
        return None
    row = db.execute(
        "SELECT campaign_id FROM realm_vk_campaigns WHERE peer_id = ?",
        (int(peer_id),),
    ).fetchone()
    return str(row[0]) if row else None


def has_campaign_binding(peer_id):
    if peer_id is None:
        return False
    with connect() as db:
        return _campaign_id_for_peer_db(db, peer_id) is not None


def _campaign_state_tables(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS campaign_character_states (
            campaign_id TEXT NOT NULL,
            vk_user_id INTEGER NOT NULL,
            character_id INTEGER NOT NULL,
            state_json TEXT NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (campaign_id, character_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS campaign_active_characters (
            campaign_id TEXT NOT NULL,
            vk_user_id INTEGER NOT NULL,
            character_id INTEGER NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (campaign_id, vk_user_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS campaign_character_exclusions (
            campaign_id TEXT NOT NULL,
            vk_user_id INTEGER NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (campaign_id, vk_user_id)
        )
    """)


def _table_exists(db, name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone() is not None


def _get_campaign_character_state_db(
    db, campaign_id, vk_user_id, character_id, character_data=None
):
    """Load or seed one character's mutable state inside the caller's transaction."""
    _campaign_state_tables(db)
    row = db.execute(
        """SELECT state_json FROM campaign_character_states
           WHERE campaign_id = ? AND character_id = ?""",
        (str(campaign_id), int(character_id)),
    ).fetchone()
    if row:
        try:
            state = json.loads(row[0])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"Состояние персонажа повреждено: campaign={campaign_id}, character={character_id}."
            ) from exc
        if not isinstance(state, dict):
            raise ValueError(
                f"Состояние персонажа имеет неверный формат: campaign={campaign_id}, character={character_id}."
            )
        return state

    if character_data is None:
        character_row = db.execute(
            """SELECT data FROM characters
               WHERE id = ? AND vk_user_id = ? AND active = 1""",
            (int(character_id), int(vk_user_id)),
        ).fetchone()
        if not character_row:
            raise ValueError("Персонаж не найден.")
        try:
            character_data = json.loads(character_row[0])
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("Карточка персонажа повреждена.") from exc

    source = json.loads(json.dumps(character_data, ensure_ascii=False))
    state = json.loads(json.dumps(
        source.get("game_state") if isinstance(source.get("game_state"), dict) else {},
        ensure_ascii=False,
    ))
    normalized = get_game_state({"data": source})
    state.update(normalized)
    for key in ("armor_class", "level", "experience"):
        if key not in state and source.get(key) not in (None, ""):
            state[key] = source[key]
    if "spells_known" not in state and isinstance(source.get("spells"), list):
        state["spells_known"] = list(source["spells"])

    # Import old global wallet/inventory once per campaign-character pair.
    # The legacy tables are deliberately left untouched as a recovery source.
    if _table_exists(db, "character_wallets"):
        wallet = db.execute(
            """SELECT balance_gp FROM character_wallets
               WHERE character_id = ? AND vk_user_id = ?""",
            (int(character_id), int(vk_user_id)),
        ).fetchone()
        if wallet:
            state["gold"] = int(wallet[0])
    if "purchased_inventory" not in state:
        if _table_exists(db, "character_inventory"):
            items = db.execute(
                """SELECT item_name, quantity FROM character_inventory
                   WHERE character_id = ? ORDER BY item_name""",
                (int(character_id),),
            ).fetchall()
            state["purchased_inventory"] = [
                {"name": str(item[0]), "quantity": int(item[1])} for item in items
            ]
        else:
            state["purchased_inventory"] = []

    # Legacy pending offers and ledger entries are assigned to the first
    # campaign that materializes this character state. Later campaigns receive
    # independent state and do not inherit campaign-specific transactions.
    if _table_exists(db, "trade_offers"):
        columns = {item[1] for item in db.execute("PRAGMA table_info(trade_offers)")}
        if "campaign_id" in columns:
            db.execute(
                """UPDATE trade_offers SET campaign_id = ?
                   WHERE campaign_id IS NULL AND vk_user_id = ? AND character_id = ?""",
                (str(campaign_id), int(vk_user_id), int(character_id)),
            )
    if _table_exists(db, "trade_ledger"):
        columns = {item[1] for item in db.execute("PRAGMA table_info(trade_ledger)")}
        if "campaign_id" in columns:
            db.execute(
                """UPDATE trade_ledger SET campaign_id = ?
                   WHERE campaign_id IS NULL AND vk_user_id = ? AND character_id = ?""",
                (str(campaign_id), int(vk_user_id), int(character_id)),
            )

    db.execute(
        """INSERT OR IGNORE INTO campaign_character_states
           (campaign_id, vk_user_id, character_id, state_json)
           VALUES (?, ?, ?, ?)""",
        (
            str(campaign_id), int(vk_user_id), int(character_id),
            json.dumps(state, ensure_ascii=False),
        ),
    )
    return state


def get_campaign_character_state(peer_id, vk_user_id, character_id):
    """Return a copy of the active campaign's mutable character state."""
    with connect() as db:
        campaign_id = _campaign_id_for_peer_db(db, peer_id)
        if not campaign_id:
            return None
        row = db.execute(
            """SELECT data FROM characters
               WHERE id = ? AND vk_user_id = ? AND active = 1""",
            (int(character_id), int(vk_user_id)),
        ).fetchone()
        if not row:
            return None
        data = json.loads(row[0])
        state = _get_campaign_character_state_db(
            db, campaign_id, vk_user_id, character_id, data
        )
        return json.loads(json.dumps(state, ensure_ascii=False))


def update_campaign_character_state(
    peer_id, vk_user_id, character_id, mutate, *, campaign_id_override=None
):
    """Atomically mutate campaign state, optionally pinning the owning session campaign.

    Combat persistence passes the campaign ID captured when its session was
    loaded, so a concurrent VK peer rebind cannot redirect writes elsewhere.
    """
    with connect() as db:
        db.execute("BEGIN IMMEDIATE")
        campaign_id = (
            str(campaign_id_override)
            if campaign_id_override is not None
            else _campaign_id_for_peer_db(db, peer_id)
        )
        if not campaign_id:
            return False, "Для этой беседы ещё не выбрана кампания."
        row = db.execute(
            """SELECT data FROM characters
               WHERE id = ? AND vk_user_id = ? AND active = 1""",
            (int(character_id), int(vk_user_id)),
        ).fetchone()
        if not row:
            return False, "Персонаж не найден."
        data = json.loads(row[0])
        state = _get_campaign_character_state_db(
            db, campaign_id, vk_user_id, character_id, data
        )
        mutate(state)
        db.execute(
            """INSERT INTO campaign_character_states
               (campaign_id, vk_user_id, character_id, state_json, updated_at)
               VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(campaign_id, character_id) DO UPDATE SET
                 vk_user_id=excluded.vk_user_id,
                 state_json=excluded.state_json,
                 updated_at=CURRENT_TIMESTAMP""",
            (
                campaign_id, int(vk_user_id), int(character_id),
                json.dumps(state, ensure_ascii=False),
            ),
        )
        return True, json.loads(json.dumps(state, ensure_ascii=False))


def _overlay_campaign_state(data, state):
    merged = json.loads(json.dumps(data, ensure_ascii=False))
    merged["game_state"] = json.loads(json.dumps(state, ensure_ascii=False))
    if state.get("armor_class") not in (None, ""):
        merged["armor_class"] = str(state["armor_class"])
    if state.get("level") not in (None, ""):
        merged["level"] = state["level"]
    if state.get("experience") not in (None, ""):
        merged["experience"] = state["experience"]
    if isinstance(state.get("spells_known"), list):
        merged["spells"] = list(state["spells_known"])
    return merged


def update_character_data(vk_user_id, character_id, mutate):
    import json
    with connect() as db:
        row = db.execute(
            "SELECT data FROM characters WHERE id = ? AND vk_user_id = ? AND active = 1",
            (character_id, vk_user_id),
        ).fetchone()
        if not row:
            return False, "Персонаж не найден."
        data = json.loads(row[0])
        mutate(data)
        db.execute(
            "UPDATE characters SET data = ? WHERE id = ? AND vk_user_id = ?",
            (json.dumps(data, ensure_ascii=False), character_id, vk_user_id),
        )
        return True, data



def set_armor_class(vk_user_id, character_id, value, peer_id=None):
    """Set a missing or incorrect AC on an already imported character."""
    try:
        armor_class = int(value)
    except (TypeError, ValueError):
        return False, "Класс защиты должен быть целым числом от 1 до 40."
    if not 1 <= armor_class <= 40:
        return False, "Класс защиты должен быть в диапазоне от 1 до 40."

    def mutate(data):
        data["armor_class"] = str(armor_class)
        fields = data.get("fields")
        if not isinstance(fields, dict):
            fields = {}
            data["fields"] = fields
        fields["text_6agjh"] = str(armor_class)

    if has_campaign_binding(peer_id):
        ok, result = update_campaign_character_state(
            peer_id, vk_user_id, character_id,
            lambda state: state.update({"armor_class": armor_class}),
        )
        if not ok:
            return False, result
    else:
        try:
            ok, result = update_character_data(vk_user_id, character_id, mutate)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
    return True, f"Класс защиты обновлён: {armor_class}."


def set_current_hp(vk_user_id, character_id, value, peer_id=None):
    def mutate(data):
        state = data.setdefault("game_state", {})
        if not isinstance(state, dict):
            raise ValueError("Сохранённое состояние персонажа повреждено.")
        _, parsed_maximum = _parse_hp_value(data.get("hp"))
        try:
            maximum = int(state.get("max_hp") or parsed_maximum or 0)
            new_value = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError("Не удалось определить числовые значения хитов.") from exc
        if maximum <= 0:
            raise ValueError("Максимум хитов не распознан. Укажи его: /персонаж хпмакс ЧИСЛО")
        if new_value < 0 or new_value > maximum:
            raise ValueError(f"Хиты должны быть от 0 до {maximum}.")
        state["max_hp"] = maximum
        state["current_hp"] = new_value
    if has_campaign_binding(peer_id):
        def update_state(state):
            try:
                maximum = int(state.get("max_hp") or 0)
                new_value = int(value)
            except (TypeError, ValueError) as exc:
                raise ValueError("Не удалось определить числовые значения хитов.") from exc
            if maximum <= 0:
                raise ValueError("Максимум хитов не распознан.")
            if not 0 <= new_value <= maximum:
                raise ValueError(f"Хиты должны быть от 0 до {maximum}.")
            state["current_hp"] = new_value
        try:
            ok, result = update_campaign_character_state(peer_id, vk_user_id, character_id, update_state)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
        return True, f"Хиты обновлены: {result['current_hp']}/{result['max_hp']}."
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Хиты обновлены: {result['game_state']['current_hp']}/{result['game_state']['max_hp']}."


def set_max_hp(vk_user_id, character_id, value, peer_id=None):
    def mutate(data):
        state = data.setdefault("game_state", {})
        if not isinstance(state, dict):
            raise ValueError("Сохранённое состояние персонажа повреждено.")
        try:
            maximum = int(value)
            current_from_pdf, _ = _parse_hp_value(data.get("hp"))
            current = int(state.get("current_hp") if state.get("current_hp") is not None else (current_from_pdf or maximum))
        except (TypeError, ValueError) as exc:
            raise ValueError("Не удалось определить числовые значения хитов.") from exc
        if maximum < 1:
            raise ValueError("Максимум хитов должен быть положительным числом.")
        state["max_hp"] = maximum
        state["current_hp"] = min(max(current, 0), maximum)
    if has_campaign_binding(peer_id):
        def update_state(state):
            try:
                maximum = int(value)
                current = int(state.get("current_hp") if state.get("current_hp") is not None else maximum)
            except (TypeError, ValueError) as exc:
                raise ValueError("Не удалось определить числовые значения хитов.") from exc
            if maximum < 1:
                raise ValueError("Максимум хитов должен быть положительным числом.")
            state["max_hp"] = maximum
            state["current_hp"] = min(max(current, 0), maximum)
        try:
            ok, result = update_campaign_character_state(peer_id, vk_user_id, character_id, update_state)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
        return True, f"Максимум хитов: {result['max_hp']}. Текущие: {result['current_hp']}."
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Максимум хитов: {result['game_state']['max_hp']}. Текущие: {result['game_state']['current_hp']}."


def _level_for_experience(experience) -> int:
    """Highest D&D level whose XP threshold (engine table) is reached."""
    try:
        xp = max(0, int(experience or 0))
    except (TypeError, ValueError):
        return 1
    try:
        from engine.character.progression import XP_THRESHOLDS

        thresholds = XP_THRESHOLDS
    except Exception:  # pragma: no cover - engine is a hard dependency
        thresholds = (
            0, 0, 300, 900, 2700, 6500, 14000, 23000, 34000, 48000, 64000,
            85000, 100000, 120000, 140000, 165000, 195000, 225000, 265000,
            305000, 355000,
        )
    level = 1
    for candidate in range(1, 21):
        if xp >= thresholds[candidate]:
            level = candidate
    return level


def _apply_level_up_hp(state, gained_levels, info):
    """Grow max/current HP like ``engine.level_up``: average die + CON mod.

    ``state`` is a campaign-state dict or a legacy ``game_state`` dict.
    Unknown maximum HP is left untouched instead of being invented.
    Returns the HP gained (0 when no maximum is known).
    """
    if gained_levels <= 0:
        return 0
    maximum = _safe_positive_int(state.get("max_hp"))
    if maximum is None:
        return 0
    per_level = max(1, int(info["hit_die_size"]) // 2 + 1 + int(info["con_mod"]))
    gained = per_level * gained_levels
    state["max_hp"] = maximum + gained
    current = _safe_int(state.get("current_hp"), maximum)
    state["current_hp"] = min(maximum + gained, max(0, current) + gained)
    return gained


def _apply_spell_slots_for_level(state, class_raw, new_level) -> bool:
    """Refresh sheet spell slots for ``new_level`` from the engine table.

    Only representations already present on the sheet are rewritten:
    list ``spell_slots``/``used_slots`` (PDF style; warlock pact slots keep
    their single-entry meaning) and dict ``spell_slots_max``/
    ``spell_slots_remaining`` (Dice20 style). Spent slots stay spent —
    growing a pool never refunds used slots. Unknown classes and
    non-casters are left untouched. Returns True when slots changed.
    """
    if not class_raw:
        return False
    try:
        from app.vk_combat import _CLASS_ALIASES
        from engine.character.enums import CharacterClass
        from engine.spells import get_spell_slots

        char_class = None
        wanted = str(class_raw).strip().casefold()
        for alias, candidate in _CLASS_ALIASES.items():
            if str(alias).casefold() == wanted:
                char_class = candidate
                break
        if char_class is None:
            return False
        table = get_spell_slots(char_class, int(new_level))
    except Exception:
        return False
    if not table:
        return False

    changed = False
    if isinstance(state.get("spell_slots"), list):
        slots = state["spell_slots"]
        used = state.get("used_slots") if isinstance(state.get("used_slots"), list) else None
        if char_class == CharacterClass.WARLOCK:
            # List form means pact slots: a single count, whatever its level.
            total = sum(table.values())
            spent = _safe_int(used[0], 0) if used else 0
            new_slots, new_used = [total], [min(max(spent, 0), total)]
        else:
            size = max(len(slots), max(table))
            new_slots, new_used = [], []
            for index in range(size):
                spell_level = index + 1
                old_max = _safe_int(slots[index], 0) if index < len(slots) else 0
                cap = table.get(spell_level, old_max)
                spent = _safe_int(used[index], 0) if used and index < len(used) else 0
                new_slots.append(cap)
                new_used.append(min(max(spent, 0), cap))
        if new_slots != slots:
            state["spell_slots"] = new_slots
            changed = True
        if used is not None and new_used != used:
            state["used_slots"] = new_used
            changed = True

    if isinstance(state.get("spell_slots_max"), dict) and isinstance(
        state.get("spell_slots_remaining"), dict
    ):
        old_max = state["spell_slots_max"]
        old_remaining = state["spell_slots_remaining"]
        keys = {str(k) for k in table} | {str(k) for k in old_max}
        new_max: dict[str, int] = {}
        new_remaining: dict[str, int] = {}
        for key in sorted(keys, key=lambda v: int(v) if v.isdigit() else 99):
            cap = table.get(int(key), _safe_int(old_max.get(key, old_max.get(int(key))), 0)) \
                if key.isdigit() else _safe_int(old_max.get(key), 0)
            spent = max(
                0,
                _safe_int(old_max.get(key, old_max.get(int(key)) if key.isdigit() else 0), 0)
                - _safe_int(old_remaining.get(key, old_remaining.get(int(key)) if key.isdigit() else 0), 0),
            )
            new_max[key] = cap
            new_remaining[key] = max(0, cap - spent)
        normalised = {str(k): _safe_int(v, 0) for k, v in old_max.items()}
        normalised_remaining = {
            str(k): _safe_int(v, 0) for k, v in old_remaining.items()
        }
        if new_max != normalised or new_remaining != normalised_remaining:
            state["spell_slots_max"] = new_max
            state["spell_slots_remaining"] = new_remaining
            changed = True
    return changed


def adjust_experience(vk_user_id, character_id, amount, peer_id=None):
    """Add or subtract campaign XP without changing the reusable character sheet."""
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        return False, "Опыт должен быть целым числом."
    outcome: dict[str, int] = {}
    # Hit die / CON / class come from the (effective) sheet; used to grow HP
    # and refresh spell slots (engine table) on a level-up. Multiclass
    # sheets keep their extra slots: only table-covered levels change.
    info = _rest_character_info(vk_user_id, character_id, peer_id=peer_id) or {
        "hit_die_size": 8,
        "con_mod": 0,
    }

    if has_campaign_binding(peer_id):
        def mutate(state):
            try:
                current = int(state.get("experience") or 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("Текущий опыт персонажа повреждён.") from exc
            updated = current + amount
            if updated < 0:
                raise ValueError("Опыт не может быть отрицательным.")
            state["experience"] = updated
            old_level = _safe_int(state.get("level"), 0) or _safe_int(info.get("level"), 1)
            new_level = _level_for_experience(updated)
            if new_level > old_level:
                gained_hp = _apply_level_up_hp(state, new_level - old_level, info)
                _apply_spell_slots_for_level(state, info.get("class"), new_level)
                state["level"] = new_level
                outcome["level_up"] = new_level
                outcome["from_level"] = old_level
                outcome["hp_gain"] = gained_hp
        try:
            ok, state = update_campaign_character_state(
                peer_id, vk_user_id, character_id, mutate
            )
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, state
        message = f"Опыт: {state['experience']}."
        if outcome.get("level_up"):
            message += f" Новый уровень: {outcome['level_up']}."
            if outcome.get("hp_gain"):
                message += f" Максимум хитов вырос на {outcome['hp_gain']}."
        # Stage 7: report automatic grants and register ASI choices.
        try:
            from app import levelup as _levelup

            _cls_raw, _sub_raw, _lvl = _levelup._character_class_and_level(
                vk_user_id, character_id, peer_id=peer_id
            )
            _grants = _levelup.format_grants(
                _cls_raw, _sub_raw,
                int(outcome.get("from_level") or 1), int(outcome["level_up"]),
            )
            if _grants:
                message += "\n" + _grants
            _created = _levelup.register_choices(
                vk_user_id, character_id,
                int(outcome.get("from_level") or 1), int(outcome["level_up"]),
                campaign_id="",
            )
            # Campaign path: level lives in the overlay, the sheet is shared
            # across campaigns — syncing sheet level/proficiency here would
            # leak this campaign's level into the others, so sheet recompute
            # only happens on the legacy (sheet-scoped) path below.
            if _created:
                _lvls = ", ".join(str(c["level"]) for c in _created)
                message += (
                    f"\n⬆ Улучшение характеристики за уровни {_lvls}: "
                    "выбери командой /уровень выбрать +2 СИЛ "
                    "(или +1 СИЛ ТЕЛ, или черта <название>)."
                )
        except Exception:
            pass

        return True, message

    def mutate_legacy(data):
        try:
            current = int(data.get("experience") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("Текущий опыт персонажа повреждён.") from exc
        updated = current + amount
        if updated < 0:
            raise ValueError("Опыт не может быть отрицательным.")
        data["experience"] = updated
        old_level = _safe_int(data.get("level"), 0) or _safe_int(info.get("level"), 1)
        new_level = _level_for_experience(updated)
        if new_level > old_level:
            state = get_game_state({"data": data})
            gained_hp = _apply_level_up_hp(state, new_level - old_level, info)
            _apply_spell_slots_for_level(state, info.get("class"), new_level)
            data["level"] = str(new_level)
            outcome["level_up"] = new_level
            outcome["from_level"] = old_level
            outcome["hp_gain"] = gained_hp
            if gained_hp:
                data["hp"] = str(state["current_hp"])
                data["max_hp"] = str(state["max_hp"])
    try:
        ok, data = update_character_data(vk_user_id, character_id, mutate_legacy)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, data
    message = f"Опыт: {data['experience']}."
    if outcome.get("level_up"):
        message += f" Новый уровень: {outcome['level_up']}."
        if outcome.get("hp_gain"):
            message += f" Максимум хитов вырос на {outcome['hp_gain']}."
    # Stage 7: report automatic grants and register ASI choices.
    try:
        from app import levelup as _levelup

        _cls_raw, _sub_raw, _lvl = _levelup._character_class_and_level(
            vk_user_id, character_id, peer_id=peer_id
        )
        _grants = _levelup.format_grants(
            _cls_raw, _sub_raw,
            int(outcome.get("from_level") or 1), int(outcome["level_up"]),
        )
        if _grants:
            message += "\n" + _grants
        _created = _levelup.register_choices(
            vk_user_id, character_id,
            int(outcome.get("from_level") or 1), int(outcome["level_up"]),
            campaign_id="",
        )
        _levelup.recompute_sheet_for_level(
            vk_user_id, character_id,
            int(outcome.get("from_level") or 1), int(outcome["level_up"]),
        )
        if _created:
            _lvls = ", ".join(str(c["level"]) for c in _created)
            message += (
                f"\n⬆ Улучшение характеристики за уровни {_lvls}: "
                "выбери командой /уровень выбрать +2 СИЛ "
                "(или +1 СИЛ ТЕЛ, или черта <название>)."
            )
    except Exception:
        pass

    return True, message


def set_character_level(vk_user_id, character_id, level, peer_id=None):
    """Explicitly set the campaign level (GM correction).

    ``adjust_experience`` applies the HP gain when XP crosses a threshold;
    this setter only rewrites the level itself, without touching HP/slots.
    """
    try:
        level = int(level)
    except (TypeError, ValueError):
        return False, "Уровень должен быть числом от 1 до 20."
    if not 1 <= level <= 20:
        return False, "Уровень должен быть от 1 до 20."
    if has_campaign_binding(peer_id):
        ok, state = update_campaign_character_state(
            peer_id, vk_user_id, character_id,
            lambda value: value.update({"level": level}),
        )
        return (True, f"Уровень: {level}.") if ok else (False, state)
    ok, data = update_character_data(
        vk_user_id, character_id,
        lambda value: value.update({"level": level}),
    )
    return (True, f"Уровень: {level}.") if ok else (False, data)


def change_gold(vk_user_id, character_id, amount, set_to=False, peer_id=None):
    def mutate(data):
        state = data.get("game_state")
        if not isinstance(state, dict):
            state = {}
            data["game_state"] = state
        if "gold" not in state and not set_to:
            raise ValueError("Баланс золота ещё не задан. Сначала: /персонаж золото установить ЧИСЛО")
        try:
            new_gold = int(amount) if set_to else int(state.get("gold", 0)) + int(amount)
        except (TypeError, ValueError) as exc:
            raise ValueError("Золото должно быть целым числом.") from exc
        if new_gold < 0:
            raise ValueError("Недостаточно золота.")
        state["gold"] = new_gold
    if has_campaign_binding(peer_id):
        def update_state(state):
            if "gold" not in state and not set_to:
                raise ValueError("Баланс золота ещё не задан.")
            try:
                new_gold = int(amount) if set_to else int(state.get("gold", 0)) + int(amount)
            except (TypeError, ValueError) as exc:
                raise ValueError("Золото должно быть целым числом.") from exc
            if new_gold < 0:
                raise ValueError("Недостаточно золота.")
            state["gold"] = new_gold
        try:
            ok, result = update_campaign_character_state(peer_id, vk_user_id, character_id, update_state)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
        return True, f"Золото: {result['gold']} зм."
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Золото: {result['game_state']['gold']} зм."


def change_inventory(vk_user_id, character_id, item, remove=False, peer_id=None):
    item = str(item).strip()
    if not item or len(item) > 120:
        return False, "Укажи название предмета (до 120 символов)."
    def mutate(data):
        state = data.get("game_state")
        if not isinstance(state, dict):
            state = {}
            data["game_state"] = state

        raw_items = state.get("extra_inventory")
        if not isinstance(raw_items, list):
            raw_items = []
        items = [
            str(value).strip()
            for value in raw_items
            if value is not None and str(value).strip()
        ]
        state["extra_inventory"] = items

        if remove:
            match = next((x for x in items if x.casefold() == item.casefold()), None)
            if match is None:
                raise ValueError("Такого предмета нет в дополнительном инвентаре.")
            items.remove(match)
        else:
            if any(x.casefold() == item.casefold() for x in items):
                raise ValueError("Этот предмет уже есть в дополнительном инвентаре.")
            items.append(item)
    if has_campaign_binding(peer_id):
        def update_state(state):
            raw_items = state.get("extra_inventory")
            if not isinstance(raw_items, list):
                raw_items = []
            items = [
                str(value).strip() for value in raw_items
                if value is not None and str(value).strip()
            ]
            if remove:
                match = next((x for x in items if x.casefold() == item.casefold()), None)
                if match is None:
                    raise ValueError("Такого предмета нет в дополнительном инвентаре.")
                items.remove(match)
            else:
                if any(x.casefold() == item.casefold() for x in items):
                    raise ValueError("Этот предмет уже есть в дополнительном инвентаре.")
                items.append(item)
            state["extra_inventory"] = items
        try:
            ok, result = update_campaign_character_state(peer_id, vk_user_id, character_id, update_state)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
        return True, "Предмет удалён." if remove else f"Добавлено: {item}."
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, "Предмет удалён." if remove else f"Добавлено: {item}."


def _safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _death_saves_state(state):
    raw = state.get("death_saves") if isinstance(state.get("death_saves"), dict) else {}
    return {
        "successes": max(0, _safe_int(raw.get("successes"), 0)),
        "failures": max(0, _safe_int(raw.get("failures"), 0)),
    }


def _restore_resources_for_rest(state, *, long_rest):
    resources = state.get("resources")
    items = []
    if isinstance(resources, list):
        items = [item for item in resources if isinstance(item, dict)]
    elif isinstance(resources, dict):
        items = [item for item in resources.values() if isinstance(item, dict)]
    for item in items:
        restore = str(item.get("restore_on") or "").casefold()
        if not long_rest and restore != "short":
            continue
        if item.get("max") is not None:
            try:
                item["current"] = int(item["max"])
            except (TypeError, ValueError):
                pass


def _reset_spell_slots_for_long_rest(state):
    if isinstance(state.get("spell_slots_max"), dict) and isinstance(state.get("spell_slots_remaining"), dict):
        state["spell_slots_remaining"] = dict(state["spell_slots_max"])
    if isinstance(state.get("used_slots"), list):
        state["used_slots"] = [0] * len(state["used_slots"])
    elif isinstance(state.get("spell_slots"), list):
        state["used_slots"] = [0] * len(state["spell_slots"])


def _rest_character_info(vk_user_id, character_id, peer_id=None):
    row = get_character(vk_user_id, character_id, peer_id=peer_id)
    if not row:
        return None
    raw = row[2]
    data = json.loads(raw) if isinstance(raw, str) else dict(raw)
    game_state = data.get("game_state") if isinstance(data.get("game_state"), dict) else {}
    level = _safe_int(data.get("level") or game_state.get("level") or 1, 1)
    level = min(max(level, 1), 20)
    con_raw = data.get("constitution")
    if con_raw in (None, ""):
        con_raw = _field_value(
            data.get("fields") or {}, *_ABILITY_ALIASES.get("constitution", ())
        )
    con_mod = (_safe_int(con_raw, 10) - 10) // 2
    hit_die_size = 8
    match = re.search(r"d\s*(\d+)", str(data.get("hit_dice") or ""), re.IGNORECASE)
    if match:
        hit_die_size = int(match.group(1))
    else:
        sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
        hit_die_size = _safe_int(sheet.get("hit_die_size"), 8) or 8
    hit_die_size = min(max(hit_die_size, 4), 20)
    class_raw = data.get("class") or _field_value(
        data.get("fields") or {}, "text_2qgox_class", "класс", "class"
    )
    return {
        "level": level,
        "con_mod": con_mod,
        "hit_die_size": hit_die_size,
        "class": class_raw or "",
    }


def long_rest(vk_user_id, character_id, peer_id=None):
    """Restore HP/spell slots/hit dice after a long rest (2024 rules)."""

    def mutate_state(state):
        maximum = _safe_positive_int(state.get("max_hp"))
        if maximum is None:
            raise ValueError("Максимум хитов не распознан.")
        state["current_hp"] = maximum
        state["temporary_hp"] = 0
        state.pop("temp_hp", None)
        state["death_saves"] = {"successes": 0, "failures": 0}
        exhaustion = _safe_int(state.get("exhaustion"), 0)
        if exhaustion > 0:
            state["exhaustion"] = exhaustion - 1
        if isinstance(state.get("hit_dice_used"), dict):
            state["hit_dice_used"] = {key: 0 for key in state["hit_dice_used"]}
        _reset_spell_slots_for_long_rest(state)
        _restore_resources_for_rest(state, long_rest=True)
        return state

    if has_campaign_binding(peer_id):
        try:
            ok, result = update_campaign_character_state(peer_id, vk_user_id, character_id, mutate_state)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
        return True, f"Длинный отдых: HP {result['current_hp']}/{result['max_hp']}, ячейки заклинаний и кости хитов восстановлены."

    def mutate_legacy(data):
        state = get_game_state({"data": data})
        mutate_state(state)
        data["hp"] = str(state["current_hp"])

    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate_legacy)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    state = result["game_state"]
    return True, f"Длинный отдых: HP {state['current_hp']}/{state['max_hp']}, ячейки заклинаний и кости хитов восстановлены."


def short_rest(vk_user_id, character_id, peer_id=None, dice_count=1):
    """Spend Hit Dice to heal during a short rest (2024 rules)."""
    try:
        dice_count = int(dice_count)
    except (TypeError, ValueError):
        return False, "Число костей хитов должно быть целым."
    if not 1 <= dice_count <= 20:
        return False, "Число костей хитов должно быть от 1 до 20."
    info = _rest_character_info(vk_user_id, character_id, peer_id=peer_id)
    if info is None:
        return False, "Персонаж не найден."
    outcome: dict[str, int] = {}

    def mutate_state(state):
        saves = _death_saves_state(state)
        if saves["failures"] >= 3:
            raise ValueError("Персонаж мёртв: короткий отдых не помогает.")
        maximum = _safe_positive_int(state.get("max_hp"))
        if maximum is None:
            raise ValueError("Максимум хитов не распознан.")
        used_map = state.get("hit_dice_used") if isinstance(state.get("hit_dice_used"), dict) else {}
        total_used = sum(max(0, _safe_int(value, 0)) for value in used_map.values())
        available = max(0, info["level"] - total_used)
        if available <= 0:
            raise ValueError("Нет доступных костей хитов. Нужен длинный отдых.")
        spend = min(dice_count, available)
        from engine.dice import roll as _roll

        healing = 0
        for _ in range(spend):
            healing += max(0, _roll(f"1d{info['hit_die_size']}").total + info["con_mod"])
        key = next(iter(used_map), "character")
        used_map[key] = _safe_int(used_map.get(key), 0) + spend
        state["hit_dice_used"] = used_map
        _restore_resources_for_rest(state, long_rest=False)
        old = _safe_int(state.get("current_hp"), 0)
        new_value = min(maximum, old + healing)
        state["current_hp"] = new_value
        if old == 0 and new_value > 0:
            state["death_saves"] = {"successes": 0, "failures": 0}
        outcome.update({"spent": spend, "healed": new_value - old, "current": new_value, "maximum": maximum})
        return state

    def success_text():
        return (
            f"Короткий отдых: потрачено костей хитов {outcome.get('spent', 0)}, "
            f"восстановлено HP +{outcome.get('healed', 0)} ({outcome.get('current')}/{outcome.get('maximum')})."
        )

    if has_campaign_binding(peer_id):
        try:
            ok, result = update_campaign_character_state(peer_id, vk_user_id, character_id, mutate_state)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
        return True, success_text()

    def mutate_legacy(data):
        state = get_game_state({"data": data})
        mutate_state(state)
        data["hp"] = str(state["current_hp"])

    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate_legacy)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, success_text()


def _remove_one_healing_potion(state):
    needle = "зелье лечения"
    extra = state.get("extra_inventory")
    if isinstance(extra, list):
        for index, item in enumerate(extra):
            if isinstance(item, str) and needle in item.casefold():
                del extra[index]
                state["extra_inventory"] = extra
                return True
    purchased = state.get("purchased_inventory")
    if isinstance(purchased, list):
        for index, item in enumerate(purchased):
            if isinstance(item, dict):
                if needle in str(item.get("name") or "").casefold():
                    quantity = _safe_int(item.get("quantity"), 1)
                    if quantity <= 1:
                        del purchased[index]
                    else:
                        item["quantity"] = quantity - 1
                    state["purchased_inventory"] = purchased
                    return True
            elif isinstance(item, str) and needle in item.casefold():
                del purchased[index]
                state["purchased_inventory"] = purchased
                return True
    return False


def use_healing_potion(vk_user_id, character_id, peer_id=None, heal_total=None):
    """Drink one regular healing potion (2d4+2) from the character inventory."""
    if heal_total is not None:
        try:
            heal_total = int(heal_total)
        except (TypeError, ValueError):
            return False, "Сумма лечения должна быть целым числом."
        if not 3 <= heal_total <= 10:
            return False, "Обычное зелье лечения восстанавливает от 3 до 10 HP."
    outcome: dict[str, int] = {}

    def mutate_state(state):
        saves = _death_saves_state(state)
        if saves["failures"] >= 3:
            raise ValueError("Персонаж мёртв: обычное зелье не поможет.")
        maximum = _safe_positive_int(state.get("max_hp"))
        if maximum is None:
            raise ValueError("Максимум хитов не распознан.")
        if not _remove_one_healing_potion(state):
            raise ValueError("Нет зелья лечения в инвентаре.")
        amount = heal_total
        if amount is None:
            from engine.dice import roll as _roll

            amount = _roll("2d4+2").total
        old = _safe_int(state.get("current_hp"), 0)
        new_value = min(maximum, old + int(amount))
        state["current_hp"] = new_value
        if old == 0 and new_value > 0:
            state["death_saves"] = {"successes": 0, "failures": 0}
        outcome.update({"old": old, "new": new_value, "maximum": maximum})
        return state

    def success_text():
        return (
            f"Выпито зелье лечения: +{outcome.get('new', 0) - outcome.get('old', 0)} HP "
            f"({outcome.get('old')}->{outcome.get('new')}/{outcome.get('maximum')})."
        )

    if has_campaign_binding(peer_id):
        try:
            ok, result = update_campaign_character_state(peer_id, vk_user_id, character_id, mutate_state)
        except ValueError as exc:
            return False, str(exc)
        if not ok:
            return False, result
        return True, success_text()

    def mutate_legacy(data):
        state = get_game_state({"data": data})
        mutate_state(state)
        data["hp"] = str(state["current_hp"])

    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate_legacy)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, success_text()


def format_game_state(character):
    state = get_game_state(character)
    if "current_hp" in state and "max_hp" in state:
        hp = f"{state['current_hp']}/{state['max_hp']}"
    else:
        hp = str(character["data"].get("hp") or "не распознаны")
    gold = f"{state['gold']} зм." if "gold" in state else "не задано"
    fields = character["data"].get("fields", {})
    # Dice20/PDF sheets store equipment in data["equipment"], not only in
    # the legacy PDF field; mirror format_character's lookup so the state
    # screen does not claim "не указано" for a fully equipped hero.
    equipment = (
        character["data"].get("equipment")
        or _field_value(fields, "textarea_260nudr", "снаряжение", "экипировка")
        or "не указано"
    )
    equipment_text = str(equipment).strip().replace("\n", "; ")
    if len(equipment_text) > 300:
        equipment_text = equipment_text[:297].rstrip() + "…"
    experience = state.get("experience")
    if experience in (None, ""):
        experience = character["data"].get("experience")
    extra = ", ".join(state.get("extra_inventory", [])) or "нет"
    lines = [
        f"📜 {character['name']}",
        f"❤️ Хиты: {hp}",
        f"💰 Золото: {gold}",
    ]
    if experience not in (None, ""):
        lines.append(f"⭐ Опыт: {experience}")
    lines.extend([
        f"🎒 Снаряжение из PDF: {equipment_text}",
        f"➕ Дополнительный инвентарь: {extra}",
    ])
    return "\n".join(lines)


def get_skill_bonus(character, skill_key):
    """Return a parsed skill bonus from any supported sheet style."""
    data = character.get("data", character) if isinstance(character, dict) else {}
    skills = data.get("skills") or {}
    fields = data.get("fields") or {}
    key = _normalise_key(skill_key)

    value = skills.get(skill_key)
    if value in (None, ""):
        for stored_key, stored_value in skills.items():
            if _normalise_key(stored_key) == key and stored_value not in (None, ""):
                value = stored_value
                break

    if value in (None, ""):
        legacy_field = _SKILL_LEGACY_FIELDS.get(skill_key)
        if legacy_field:
            value = _field_value(fields, legacy_field)

    if value in (None, ""):
        abbreviations = {
            "акробатика": ("акр",), "анализ": ("ана",),
            "атлетика": ("атл",), "восприятие": ("вос",),
            "выживание": ("выж",), "уход за животными": ("дрес",),
            "запугивание": ("зап",), "проницательность": ("инт",),
            "история": ("ист",), "медицина": ("леч",),
            "ловкость рук": ("лов",), "обман": ("обм",),
            "выступление": ("пред",), "природа": ("прир",),
            "религия": ("рел",), "скрытность": ("скр",),
            "магия": ("тай",), "убеждение": ("убж",),
        }
        aliases = abbreviations.get(skill_key, ())
        value = _field_value(fields, *(f"знч.{alias}" for alias in aliases))

    return _integer(value, minimum=-99, maximum=999)


def get_saving_throw_bonus(character, ability_key):
    """Return an explicitly recorded saving-throw bonus for one ability.

    The character sheet stores saving throws separately from skill bonuses.
    Never infer proficiency from class or guess a bonus when the sheet has
    no parsed value.
    """
    data = character.get("data", character) if isinstance(character, dict) else {}
    aliases = {
        "strength": {"strength", "str", "сил", "сила"},
        "dexterity": {"dexterity", "dex", "dexteritysave", "лов", "ловкость"},
        "constitution": {"constitution", "con", "тел", "телосложение"},
        "intelligence": {"intelligence", "int", "инт", "интеллект"},
        "wisdom": {"wisdom", "wis", "муд", "мдр", "мудрость"},
        "charisma": {"charisma", "cha", "хар", "харизма"},
    }
    wanted = aliases.get(str(ability_key or "").casefold())
    if not wanted:
        return None

    saves = data.get("saving_throws")
    if isinstance(saves, dict):
        for stored_key, raw_value in saves.items():
            if _normalise_key(stored_key) in wanted:
                return _integer(raw_value, minimum=-99, maximum=999)

    # Legacy PDF character cards may have the six save fields only inside
    # their original fillable-form field map.
    parsed = _extract_saves_from_fields(data.get("fields") or {})
    for stored_key, raw_value in parsed.items():
        if _normalise_key(stored_key) in wanted:
            return _integer(raw_value, minimum=-99, maximum=999)
    return None


def _clipped(text, limit):
    """Truncate at a sentence/word boundary with an ellipsis, never mid-word."""
    value = str(text or "")
    if len(value) <= limit:
        return value
    cut = value[:limit]
    boundary = max(cut.rfind(". "), cut.rfind("\n"), cut.rfind(" "))
    if boundary >= limit // 2:
        cut = cut[:boundary + 1].rstrip()
    return cut.rstrip() + "…"


def format_character(character, *, full=False):
    """Render the sheet. ``full=True`` (VK card display) keeps long feature
    blocks whole — the sender chunks them; the default capped rendering is
    for LLM prompt context, where it now clips cleanly at boundaries."""
    def _block(text, limit):
        return str(text or "") if full else _clipped(text, limit)
    data = character["data"]
    fields = data.get("fields") or {}
    game_state = get_game_state(character)
    max_hp = game_state.get("max_hp") or data.get("max_hp")
    current_hp = game_state.get("current_hp")
    armor_class = data.get("armor_class") or "не распознана"

    char_class = data.get("class") or _field_value(fields, "text_2qgox_class", "class", "класс") or "не распознан"
    subclass = data.get("subclass") or _field_value(fields, "text_3bfkv_subclass", "subclass", "подкласс")
    background = data.get("background") or "не указана"
    level = data.get("level") or "не указан"

    ability_labels = (
        ("СИЛ", "strength"), ("ЛОВ", "dexterity"), ("ТЕЛ", "constitution"),
        ("ИНТ", "intelligence"), ("МДР", "wisdom"), ("ХАР", "charisma"),
    )
    ability_text = " · ".join(
        f"{label} {data.get(key) or '?'}" for label, key in ability_labels
    )

    skills = data.get("skills") or {}
    skill_lines = []
    for key in sorted(skills):
        value = _signed_text(skills[key])
        if value:
            skill_lines.append(f"• {key.capitalize()}: {value}")
    if not skill_lines:
        for skill_key in _SKILL_LEGACY_FIELDS:
            bonus = get_skill_bonus(data, skill_key)
            if bonus is not None:
                skill_lines.append(f"• {skill_key.capitalize()}: {bonus:+d}")

    saves = data.get("saving_throws") or {}
    save_text = ", ".join(
        f"{key.upper()} {_signed_text(value)}"
        for key, value in saves.items() if _signed_text(value)
    )
    attacks = data.get("attacks") or []
    attack_lines = []
    for attack in attacks[:6]:
        name = str(attack.get("name") or "").strip()
        bonus = _signed_text(attack.get("attack_bonus"))
        damage = str(attack.get("damage") or "").strip()
        if name:
            attack_lines.append(
                f"• {name}" + (f" — атака {bonus}" if bonus else "")
                + (f", урон {damage}" if damage else "")
            )

    initiative = data.get("initiative") or _field_value(fields, "text_13wrft", "иниц", "инициатива")
    speed = data.get("speed") or _field_value(fields, "text_14lvnq", "скорость")
    proficiency = data.get("proficiency_bonus") or _field_value(fields, "бм", "бонус мастерства")
    passive = data.get("passive_perception") or _field_value(fields, "text_16wgea", "пас.восприятие")
    hit_dice = data.get("hit_dice") or _field_value(fields, "text_12kvai", "кости хитов", "hd1")
    languages = data.get("languages") or _field_value(fields, "textarea_259fnwq", "языки1", "языки") or "не указаны"
    equipment = data.get("equipment") or _field_value(fields, "textarea_260nudr", "снаряжение", "экипировка") or "не указано"

    features = data.get("features") or ""
    racial_traits = data.get("racial_traits") or ""
    feats = data.get("feats") or ""
    feature_blocks = []
    if feats:
        feature_blocks.append("Черты: " + _block(feats, 300))
    if racial_traits:
        feature_blocks.append("Расовые особенности: " + _block(racial_traits, 450))
    if features:
        feature_blocks.append("Умения: " + _block(features, 650))

    lines = [
        f"📜 ПЕРСОНАЖ: {character['name']} (ID {character['id']})",
        f"{data.get('race') or 'Раса не указана'} · {char_class}"
        + (f" ({subclass})" if subclass else "")
        + f" · ур. {level}",
        f"Предыстория: {background}",
        f"Мировоззрение: {data.get('alignment') or 'не указано'} · Опыт: {game_state.get('experience') or data.get('experience') or 'не указан'}",
        "",
        f"❤️ Хиты: {current_hp if current_hp is not None else (data.get('hp') or 'не указаны')}"
        + (f"/{max_hp}" if max_hp else ""),
        f"🛡 КД: {armor_class}",
        f"Инициатива: {initiative or '?'} · Скорость: {speed or '?'}",
        f"Бонус мастерства: {proficiency or '?'} · Пассивное восприятие: {passive or '?'}",
        f"Кости хитов: {hit_dice or '?'}",
        "",
        "ХАРАКТЕРИСТИКИ",
        ability_text,
    ]
    if save_text:
        lines.extend(["", "СПАСБРОСКИ", save_text])
    if skill_lines:
        lines.extend(["", "НАВЫКИ", *skill_lines[:18]])
    if attack_lines:
        lines.extend(["", "АТАКИ", *attack_lines])
    lines.extend(["", f"Языки: {_block(languages, 450)}", f"Снаряжение: {_block(equipment, 800)}"])
    if feature_blocks:
        lines.extend(["", *feature_blocks])
    # No hard slice here: the VK sender splits long texts into several
    # messages, so a rich sheet reaches the player whole instead of being
    # cut mid-sentence at an arbitrary character.
    return "\n".join(lines)
