import os
import json
import sqlite3
import hashlib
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
    document = fitz.open(path)
    text_parts = []
    fields = {}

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


def _field_value(fields, *names):
    """Return the first non-empty PDF widget value from known field aliases."""
    for name in names:
        value = fields.get(name)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def _safe_int(value, minimum=0, maximum=999):
    import re
    match = re.search(r"-?\d+", str(value or ""))
    if not match:
        return None
    number = int(match.group(0))
    return number if minimum <= number <= maximum else None


def parse_character(pdf_data):
    """Parse the Russian D&D 2024 character sheet.

    The official sheet stores current HP, maximum HP and AC in three separate
    widgets. In particular, text_9efgi is MAXIMUM HP, while text_16wgea is AC.
    Keep the raw widget map for skills, saving throws and future migrations.
    """
    fields = pdf_data.get("fields") or {}
    text = pdf_data.get("text") or ""

    name = _field_value(fields, "text_1imkp", "character_name", "name")
    background = _field_value(fields, "text_2qgox", "background")
    race = _field_value(fields, "text_3bfkv", "race")
    level = _field_value(fields, "text_4deth", "level")
    current_hp = _field_value(fields, "text_6agjh", "current_hp", "hp")
    max_hp = _field_value(fields, "text_9efgi", "max_hp", "hp_max")
    # AC is text_16wgea on the supported 2024 sheet. Do not mistake max HP
    # (often 50–150) for AC.
    armor_class = _field_value(fields, "text_16wgea", "armor_class", "ac")
    char_class = _field_value(fields, "text_2qgox_class", "class", "char_class")
    subclass = _field_value(fields, "text_3bfkv_subclass", "subclass")

    # A few exports expose the values under semantic field names instead of
    # the original Russian sheet widget IDs.
    if not name:
        import re
        for pattern in (
            r"(?im)^\s*(?:имя персонажа|персонаж|character name)\s*[:：]\s*(.+?)\s*$",
            r"(?im)^\s*(?:имя|name)\s*[:：]\s*(.+?)\s*$",
        ):
            match = re.search(pattern, text)
            if match:
                name = match.group(1).strip()
                break

    return {
        "name": name or "Неизвестный персонаж",
        "class": char_class,
        "subclass": subclass,
        "background": background,
        "race": race,
        "level": level,
        "hp": current_hp,
        "max_hp": max_hp,
        "armor_class": armor_class,
        "speed": _field_value(fields, "text_14lvnq", "speed"),
        "size": _field_value(fields, "text_15cqja", "size"),
        "proficiency_bonus": _field_value(fields, "text_427aebp", "proficiency_bonus"),
        "strength": _field_value(fields, "text_23ewgq", "strength"),
        "dexterity": _field_value(fields, "text_26ccgh", "dexterity"),
        "constitution": _field_value(fields, "text_28owjh", "constitution"),
        "intelligence": _field_value(fields, "text_24rqar", "intelligence"),
        "wisdom": _field_value(fields, "text_25blbj", "wisdom"),
        "charisma": _field_value(fields, "text_27jhio", "charisma"),
        "fields": fields,
        "raw_text": text,
        "pdf_hash": pdf_data.get("sha256", ""),
    }


def validate_character_import(character):
    """Return user-readable import errors; an unknown placeholder is never saved."""
    errors = []
    if not character.get("name") or character.get("name") == "Неизвестный персонаж":
        errors.append("имя персонажа")
    if not character.get("class"):
        errors.append("класс персонажа")
    if _safe_int(character.get("level"), 1, 20) is None:
        errors.append("уровень (1–20)")
    current_hp = _safe_int(character.get("hp"), 0, 999)
    max_hp = _safe_int(character.get("max_hp"), 1, 999)
    if current_hp is None or max_hp is None or current_hp > max_hp:
        errors.append("текущие и максимальные хиты")
    if _safe_int(character.get("armor_class"), 5, 30) is None:
        errors.append("класс защиты (КЗ)")
    for ability in ("strength", "dexterity", "constitution",
                    "intelligence", "wisdom", "charisma"):
        if _safe_int(character.get(ability), 1, 30) is None:
            errors.append("характеристики")
            break
    if errors:
        return False, "Не удалось надёжно распознать: " + ", ".join(errors) + ". " + (
            "Ничего не сохранено. Пришли PDF-лист, заполненный в редактируемой форме, "
            "или проверь, что файл не является сканом."
        )
    return True, "Лист распознан."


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


def _maximum_hp_from_data(data):
    fields = data.get("fields") or {}
    _, legacy_maximum = _parse_hp_value(data.get("hp"))
    old_ac = _safe_int(data.get("armor_class"), 31, 999)
    return (
        _safe_int(data.get("max_hp"), 1, 999)
        or _safe_int(fields.get("text_9efgi"), 1, 999)
        or legacy_maximum
        or old_ac
    )


def get_game_state(character):
    data = character["data"]
    state = data.setdefault("game_state", {})
    current, _ = _parse_hp_value(data.get("hp"))
    maximum = _maximum_hp_from_data(data)

    # Old records may have maximum HP stored in armor_class by the previous
    # parser. The actual AC remains recoverable from text_16wgea.
    if "max_hp" not in state and maximum is not None:
        state["max_hp"] = maximum
    if "current_hp" not in state and current is not None:
        state["current_hp"] = current
    state.setdefault("extra_inventory", [])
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


def set_current_hp(vk_user_id, character_id, value):
    def mutate(data):
        state = data.setdefault("game_state", {})
        maximum = int(state.get("max_hp") or _maximum_hp_from_data(data) or 0)
        if maximum <= 0:
            raise ValueError("Максимум хитов не распознан. Укажи его: /персонаж хпмакс ЧИСЛО")
        new_value = int(value)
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
        maximum = int(value)
        if maximum < 1:
            raise ValueError("Максимум хитов должен быть положительным числом.")
        current, _ = _parse_hp_value(data.get("hp"))
        current = int(state.get("current_hp", current or maximum))
        state["max_hp"] = maximum
        state["current_hp"] = min(current, maximum)
    try:
        ok, result = update_character_data(vk_user_id, character_id, mutate)
    except ValueError as exc:
        return False, str(exc)
    if not ok:
        return False, result
    return True, f"Максимум хитов: {result['game_state']['max_hp']}. Текущие: {result['game_state']['current_hp']}."


def change_gold(vk_user_id, character_id, amount, set_to=False):
    def mutate(data):
        state = data.setdefault("game_state", {})
        if "gold" not in state and not set_to:
            raise ValueError("Баланс золота ещё не задан. Сначала: /персонаж золото установить ЧИСЛО")
        new_gold = int(amount) if set_to else int(state.get("gold", 0)) + int(amount)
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
        state = data.setdefault("game_state", {})
        items = state.setdefault("extra_inventory", [])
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
    game_state = get_game_state(character)

    def value(key, fallback="не указано"):
        return fields.get(key) or fallback

    current_hp = game_state.get("current_hp", data.get("hp") or "не указаны")
    max_hp = game_state.get("max_hp") or data.get("max_hp")
    armor_class = data.get("armor_class")
    try:
        if armor_class not in (None, "") and int(armor_class) > 30:
            # Older records confused max HP with AC. Recover actual AC from
            # the original PDF form field; keep max HP from its own field.
            armor_class = fields.get("text_16wgea") or ""
    except (TypeError, ValueError):
        pass
    if not armor_class:
        armor_class = fields.get("text_16wgea") or ""

    return (
        f"📜 ПЕРСОНАЖ: {character['name']}\\n"
        f"ID: {character['id']}\\n\\n"
        f"Раса: {data.get('race') or 'не указана'}\\n"
        f"Класс: {value('text_2qgox_class')}\\n"
        f"Подкласс: {value('text_3bfkv_subclass')}\\n"
        f"Предыстория: {data.get('background') or 'не указана'}\\n"
        f"Уровень: {data.get('level') or 'не указан'}\\n\\n"
        f"❤️ Хиты: {current_hp or 'не указаны'}"
        f"{('/' + str(max_hp)) if max_hp else ''}\\n"
        f"🛡 Класс защиты: {armor_class or 'не распознана — проверь PDF'}\\n\\n"
        f"СИЛ: {data.get('strength') or '?'}\\n"
        f"ЛОВ: {data.get('dexterity') or '?'}\\n"
        f"ТЕЛ: {data.get('constitution') or '?'}\\n"
        f"ИНТ: {data.get('intelligence') or '?'}\\n"
        f"МДР: {data.get('wisdom') or '?'}\\n"
        f"ХАР: {data.get('charisma') or '?'}\\n\\n"
        f"Языки: {fields.get('textarea_259fnwq', 'не указаны')}\\n"
        f"Снаряжение: {fields.get('textarea_260nudr', 'не указано')}\\n"
    )
