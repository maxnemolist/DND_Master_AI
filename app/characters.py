import os
import json
import sqlite3
import hashlib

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


def init_characters():
    with connect() as db:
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


def extract_pdf(path):
    text_parts = []
    fields = {}

    # Always close the PDF handle, including on malformed/encrypted PDFs.
    with fitz.open(path) as document:
        for page in document:
            text_parts.append(page.get_text())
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
        "sha256": digest.hexdigest()
    }


def _extract_armor_class(fields, text=""):
    """Read AC from common PDF field names or the visible PDF text.

    PDF form widgets often use generated field IDs, so relying on one fixed
    ID silently loses AC when a character sheet uses a different template.
    """
    import re

    def valid_number(value):
        match = re.search(r"(?<!\d)(\d{1,2})(?!\d)", str(value or ""))
        if not match:
            return ""
        number = int(match.group(1))
        return str(number) if 1 <= number <= 40 else ""

    aliases = {
        "text6agjh", "armorclass", "ac", "кз", "классзащиты",
        "classarmor", "armourclass", "defenseclass", "defenceclass",
    }
    for key, value in (fields or {}).items():
        normalized = re.sub(r"[^a-zа-я0-9]", "", str(key).casefold().replace("ё", "е"))
        if normalized in aliases or normalized.endswith("armorclass"):
            parsed = valid_number(value)
            if parsed:
                return parsed

    lines = [line.strip() for line in str(text or "").splitlines()]
    label = re.compile(
        r"^(?:класс\s+защиты|кз|armor\s*class|armou?r\s*class|ac)"
        r"\s*[:=–—-]?\s*(\d{1,2})?$",
        re.IGNORECASE,
    )
    for index, line in enumerate(lines):
        match = label.fullmatch(line)
        if not match:
            continue
        inline_value = match.group(1)
        if inline_value:
            parsed = valid_number(inline_value)
            if parsed:
                return parsed
        if index + 1 < len(lines):
            parsed = valid_number(lines[index + 1])
            if parsed and re.fullmatch(r"\d{1,2}", lines[index + 1]):
                return parsed
    return ""


def parse_character(pdf_data):
    fields = pdf_data["fields"]
    text = pdf_data["text"]

    name = fields.get("text_1imkp", "").strip()
    if not name:
        name = "Неизвестный персонаж"

    # This fillable D&D sheet's widget IDs are not semantic:
    # text_6agjh = Armor Class (КД), text_9efgi = Maximum HP.
    # Older importer versions swapped their meanings and read AC as HP.
    ac_widget = fields.get("text_6agjh", "").strip()
    max_hp_widget = fields.get("text_9efgi", "").strip()

    def bounded_widget_number(value, minimum, maximum):
        import re
        match = re.fullmatch(r"\\s*(\\d{1,3})\\s*", str(value or ""))
        if not match:
            return ""
        number = int(match.group(1))
        return str(number) if minimum <= number <= maximum else ""

    armor_class = bounded_widget_number(ac_widget, 1, 40)
    if not armor_class:
        armor_class = _extract_armor_class(fields, text)

    max_hp = bounded_widget_number(max_hp_widget, 1, 999)
    # This sheet leaves "current HP" empty until play; assume a fresh import
    # starts at full HP, while preserving max HP as its own value.
    hp_value = max_hp or fields.get("text_6agjh", "").strip()

    return {
        "name": name,
        "background": fields.get("text_2qgox", ""),
        "race": fields.get("text_3bfkv", ""),
        "level": fields.get("text_4deth", ""),
        "hp": hp_value,
        "max_hp": max_hp,
        "armor_class": armor_class,
        "strength": fields.get("text_23ewgq", ""),
        "dexterity": fields.get("text_26ccgh", ""),
        "constitution": fields.get("text_28owjh", ""),
        "intelligence": fields.get("text_24rqar", ""),
        "wisdom": fields.get("text_25blbj", ""),
        "charisma": fields.get("text_27jhio", ""),
        "fields": fields,
        "raw_text": text,
        "pdf_hash": pdf_data["sha256"]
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


def get_character(vk_user_id, character_id):
    with connect() as db:
        row = db.execute(
            """SELECT id, name, data FROM characters
               WHERE id = ? AND vk_user_id = ? AND active = 1""",
            (character_id, vk_user_id)
        ).fetchone()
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


def confirm_delete(vk_user_id):
    with connect() as db:
        row = db.execute(
            """SELECT character_id FROM pending_deletions
               WHERE vk_user_id = ?""",
            (vk_user_id,)
        ).fetchone()

        if not row:
            return None

        character_id = row[0]
        character = db.execute(
            """SELECT id, name, data FROM characters
               WHERE id = ? AND vk_user_id = ? AND active = 1""",
            (character_id, vk_user_id)
        ).fetchone()

        if not character:
            db.execute(
                "DELETE FROM pending_deletions WHERE vk_user_id = ?",
                (vk_user_id,)
            )
            return None

        db.execute(
            """INSERT INTO character_archive
               (character_id, vk_user_id, name, data)
               VALUES (?, ?, ?, ?)""",
            (character[0], vk_user_id, character[1], character[2])
        )
        db.execute(
            "UPDATE characters SET active = 0 WHERE id = ?",
            (character_id,)
        )
        db.execute(
            "DELETE FROM pending_deletions WHERE vk_user_id = ?",
            (vk_user_id,)
        )
        return character[1]


def init_active_characters():
    with connect() as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS active_characters (
                vk_user_id INTEGER PRIMARY KEY,
                character_id INTEGER NOT NULL
            )
        """)


def select_character(vk_user_id, character_id):
    character = get_character(vk_user_id, character_id)
    if not character:
        return False

    with connect() as db:
        db.execute("""
            INSERT OR REPLACE INTO active_characters
            (vk_user_id, character_id) VALUES (?, ?)
        """, (vk_user_id, character_id))

    return True


def get_active_character(vk_user_id):
    with connect() as db:
        row = db.execute("""
            SELECT c.id, c.name, c.data
            FROM active_characters a
            JOIN characters c ON c.id = a.character_id
            WHERE a.vk_user_id = ? AND c.active = 1
        """, (vk_user_id,)).fetchone()

    if not row:
        return None

    return {
        "id": row[0],
        "name": row[1],
        "data": json.loads(row[2])
    }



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



def set_armor_class(vk_user_id, character_id, value):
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
        fields["text_9efgi"] = str(armor_class)

    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Класс защиты обновлён: {armor_class}."


def set_current_hp(vk_user_id, character_id, value):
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
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Хиты обновлены: {result['game_state']['current_hp']}/{result['game_state']['max_hp']}."


def set_max_hp(vk_user_id, character_id, value):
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
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Максимум хитов: {result['game_state']['max_hp']}. Текущие: {result['game_state']['current_hp']}."


def change_gold(vk_user_id, character_id, amount, set_to=False):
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
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Золото: {result['game_state']['gold']} зм."


def change_inventory(vk_user_id, character_id, item, remove=False):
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
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, "Предмет удалён." if remove else f"Добавлено: {item}."


def format_game_state(character):
    state = get_game_state(character)
    if "current_hp" in state and "max_hp" in state:
        hp = f"{state['current_hp']}/{state['max_hp']}"
    else:
        hp = str(character["data"].get("hp") or "не распознаны")
    gold = f"{state['gold']} зм." if "gold" in state else "не задано"
    fields = character["data"].get("fields", {})
    original = fields.get("textarea_260nudr", "не указано")
    extra = ", ".join(state.get("extra_inventory", [])) or "нет"
    return (
        f"📜 {character['name']}\\n"
        f"❤️ Хиты: {hp}\\n"
        f"💰 Золото: {gold}\\n"
        f"🎒 Снаряжение из PDF: {original}\\n"
        f"➕ Дополнительный инвентарь: {extra}"
    )


def format_character(character):
    data = character["data"]
    fields = data.get("fields", {})

    def value(key, fallback="не указано"):
        return fields.get(key) or fallback

    # Read through game state so legacy swapped AC/HP imports are repaired
    # consistently in the character card as well as in combat.
    game_state = get_game_state(character)
    max_hp = game_state.get("max_hp") or data.get("max_hp")
    current_hp = game_state.get("current_hp")
    armor_class = data.get("armor_class")

    return (
        f"📜 ПЕРСОНАЖ: {character['name']}\n"
        f"ID: {character['id']}\n\n"
        f"Раса: {data.get('race') or 'не указана'}\n"
        f"Класс: {value('text_2qgox_class')}\n"
        f"Подкласс: {value('text_3bfkv_subclass')}\n"
        f"Предыстория: {data.get('background') or 'не указана'}\n"
        f"Уровень: {data.get('level') or 'не указан'}\n\n"
        f"❤️ Хиты: {current_hp if current_hp is not None else (data.get('hp') or 'не указаны')}"
        f"{('/' + str(max_hp)) if max_hp else ''}\n"
        f"🛡 Класс защиты: {armor_class or 'не распознана — проверь PDF'}\n\n"
        f"СИЛ: {data.get('strength') or '?'}\n"
        f"ЛОВ: {data.get('dexterity') or '?'}\n"
        f"ТЕЛ: {data.get('constitution') or '?'}\n"
        f"ИНТ: {data.get('intelligence') or '?'}\n"
        f"МДР: {data.get('wisdom') or '?'}\n"
        f"ХАР: {data.get('charisma') or '?'}\n\n"
        f"Языки: {fields.get('textarea_259fnwq', 'не указаны')}\n"
        f"Снаряжение: {fields.get('textarea_260nudr', 'не указано')}\n"
    )
