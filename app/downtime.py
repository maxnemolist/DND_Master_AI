"""Downtime between adventures (Stage 10): party base and training.

- Party base: one named home base per campaign (set/view in VK).
- Training: a character starts learning a skill proficiency; the GM (or
  the player, at the table's discretion) completes it with
  ``/обучение завершить <навык>`` once downtime has passed in fiction,
  which grants the proficiency on the sheet.

Storage is a small table in campaign.db next to faction clocks.
"""
from __future__ import annotations

import json
import sqlite3
from typing import Any

from app import characters


def _db_path() -> str:
    return str(characters.DB_PATH)


def connect() -> sqlite3.Connection:
    db = sqlite3.connect(_db_path(), timeout=10)
    db.row_factory = sqlite3.Row
    return db


def init_downtime() -> None:
    with connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS party_bases (
                campaign_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        db.execute(
            """CREATE TABLE IF NOT EXISTS training_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                campaign_id TEXT NOT NULL,
                vk_user_id INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                skill TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'training',
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                completed_at DATETIME
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_training_campaign_character "
            "ON training_records(campaign_id, character_id, id)"
        )


def _journal(peer_id: int | None, text: str) -> None:
    if not peer_id:
        return
    try:
        from app.campaign_memory import add_journal_entry

        add_journal_entry(int(peer_id), "слух", text)
    except Exception:
        pass


# --- party base -------------------------------------------------------------

def set_base(campaign_id: str, name: str, note: str = "") -> dict[str, Any]:
    cleaned = str(name or "").strip()[:120]
    if not cleaned:
        raise ValueError("Укажи название базы партии.")
    init_downtime()
    with connect() as db:
        db.execute(
            """INSERT INTO party_bases (campaign_id, name, note, updated_at)
               VALUES (?, ?, ?, CURRENT_TIMESTAMP)
               ON CONFLICT(campaign_id) DO UPDATE SET
                   name=excluded.name, note=excluded.note,
                   updated_at=CURRENT_TIMESTAMP""",
            (str(campaign_id), cleaned, str(note or "")[:500]),
        )
        db.commit()
    return {"campaign_id": str(campaign_id), "name": cleaned, "note": str(note or "")[:500]}


def get_base(campaign_id: str) -> dict[str, Any] | None:
    init_downtime()
    with connect() as db:
        row = db.execute(
            "SELECT campaign_id, name, note, updated_at FROM party_bases WHERE campaign_id=?",
            (str(campaign_id),),
        ).fetchone()
    if row is None:
        return None
    return {
        "campaign_id": str(row["campaign_id"]), "name": str(row["name"]),
        "note": str(row["note"] or ""), "updated_at": str(row["updated_at"] or ""),
    }


def format_base(campaign_id: str) -> str:
    base = get_base(campaign_id)
    if base is None:
        return "У партии пока нет базы. Задать: /база <название> [| заметка]."
    text = f"🏠 База партии: {base['name']}"
    if base["note"]:
        text += f"\n{base['note']}"
    return text


# --- training ---------------------------------------------------------------

def _skill_ru(skill_name: str) -> str:
    from app.character_builder import SKILL_BY_RU, SKILL_NAME_RU

    cleaned = str(skill_name or "").strip()
    skill = SKILL_BY_RU.get(cleaned.casefold())
    if skill is None:
        # Accept English enum values/names too.
        from engine.character.enums import Skill as _Skill

        try:
            skill = _Skill(cleaned)
        except ValueError:
            try:
                skill = _Skill[cleaned.upper()]
            except KeyError as exc:
                raise ValueError(
                    f"Навык «{skill_name}» не найден. Примеры: Восприятие, Атлетика, Скрытность."
                ) from exc
    return SKILL_NAME_RU[skill]


def _sheet_data(vk_user_id: int, character_id: int) -> dict[str, Any] | None:
    row = characters.get_character(vk_user_id, character_id)
    if not row:
        return None
    try:
        return json.loads(row[2])
    except (TypeError, ValueError):
        return None


def _skill_is_proficient(data: dict[str, Any], skill_ru: str) -> bool:
    sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
    for row in sheet.get("skills") or []:
        if isinstance(row, dict) and row.get("name") == skill_ru:
            return bool(row.get("proficient"))
    proficiencies = sheet.get("skill_proficiencies") or data.get("skill_proficiencies") or []
    return skill_ru in proficiencies


def start_training(
    campaign_id: str, vk_user_id: int, character_id: int, skill_name: str,
    *, peer_id: int | None = None,
) -> tuple[bool, str]:
    try:
        skill_ru = _skill_ru(skill_name)
    except ValueError as exc:
        return False, str(exc)
    data = _sheet_data(int(vk_user_id), int(character_id))
    if data is None:
        return False, "Персонаж не найден."
    if _skill_is_proficient(data, skill_ru):
        return False, f"Персонаж уже владеет навыком «{skill_ru}»."
    init_downtime()
    with connect() as db:
        active = db.execute(
            """SELECT id FROM training_records
               WHERE campaign_id=? AND character_id=? AND skill=? AND status='training'""",
            (str(campaign_id), int(character_id), skill_ru),
        ).fetchone()
        if active is not None:
            return False, f"Обучение навыку «{skill_ru}» уже идёт."
        db.execute(
            """INSERT INTO training_records (campaign_id, vk_user_id, character_id, skill)
               VALUES (?, ?, ?, ?)""",
            (str(campaign_id), int(vk_user_id), int(character_id), skill_ru),
        )
        db.commit()
    _journal(peer_id, f"Начато обучение навыку «{skill_ru}» (персонаж {character_id}).")
    return True, f"📚 Начато обучение: «{skill_ru}». Завершить после периода простоя: /обучение завершить {skill_ru}"


def _grant_skill_proficiency(vk_user_id: int, character_id: int, skill_ru: str) -> bool:
    def mutate(data: dict[str, Any]) -> None:
        sheet = data.get("dice20_sheet") if isinstance(data.get("dice20_sheet"), dict) else {}
        rows = sheet.get("skills") if isinstance(sheet.get("skills"), list) else []
        for row in rows:
            if isinstance(row, dict) and row.get("name") == skill_ru:
                row["proficient"] = True
        proficiencies = sheet.get("skill_proficiencies")
        if isinstance(proficiencies, list) and skill_ru not in proficiencies:
            proficiencies.append(skill_ru)
            sheet["skill_proficiencies"] = proficiencies
        data["dice20_sheet"] = sheet
        try:
            from app import levelup as _levelup

            level_now = int(data.get("level") or 1)
        except (TypeError, ValueError):
            return
        try:
            scores = {}
            for code in _levelup.ABILITY_CODES:
                word = _levelup._ABILITY_WORD[code]
                raw = data.get(word) or (sheet.get("ability_scores") or {}).get(word, 10)
                scores[code] = int(raw)
            _levelup.recompute_derived(data, scores, scores, old_level=level_now, new_level=level_now)
        except Exception:
            pass

    ok, _result = characters.update_character_data(int(vk_user_id), int(character_id), mutate)
    return bool(ok)


def complete_training(
    campaign_id: str, vk_user_id: int, character_id: int, skill_name: str,
    *, peer_id: int | None = None,
) -> tuple[bool, str]:
    try:
        skill_ru = _skill_ru(skill_name)
    except ValueError as exc:
        return False, str(exc)
    init_downtime()
    with connect() as db:
        row = db.execute(
            """SELECT id FROM training_records
               WHERE campaign_id=? AND character_id=? AND skill=? AND status='training'
               ORDER BY id DESC LIMIT 1""",
            (str(campaign_id), int(character_id), skill_ru),
        ).fetchone()
        if row is None:
            return False, f"Нет активного обучения навыку «{skill_ru}». Начать: /обучение {skill_ru}"
        if not _grant_skill_proficiency(int(vk_user_id), int(character_id), skill_ru):
            return False, "Не удалось записать владение в лист персонажа."
        db.execute(
            """UPDATE training_records
               SET status='completed', completed_at=CURRENT_TIMESTAMP WHERE id=?""",
            (int(row["id"]),),
        )
        db.commit()
    _journal(peer_id, f"Завершено обучение навыку «{skill_ru}» (персонаж {character_id}): владение в листе.")
    return True, f"🎓 Обучение завершено: персонаж теперь владеет навыком «{skill_ru}»."


def list_training(campaign_id: str, character_id: int | None = None) -> list[dict[str, Any]]:
    init_downtime()
    with connect() as db:
        if character_id is None:
            rows = db.execute(
                """SELECT * FROM training_records WHERE campaign_id=?
                   ORDER BY status, id""",
                (str(campaign_id),),
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT * FROM training_records WHERE campaign_id=? AND character_id=?
                   ORDER BY status, id""",
                (str(campaign_id), int(character_id)),
            ).fetchall()
    return [
        {
            "id": int(r["id"]), "character_id": int(r["character_id"]),
            "skill": str(r["skill"]), "status": str(r["status"]),
        }
        for r in rows
    ]


def format_training(campaign_id: str, character_id: int | None = None) -> str:
    rows = list_training(campaign_id, character_id)
    if not rows:
        return "Обучения нет. Начать: /обучение <навык> (после /персонаж выбрать ID)."
    lines = ["📚 Обучение:"]
    for row in rows:
        state = "идёт" if row["status"] == "training" else "завершено"
        lines.append(f"• персонаж {row['character_id']}: «{row['skill']}» — {state}")
    return "\n".join(lines)
