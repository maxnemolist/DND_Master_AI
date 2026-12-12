"""Структурированные цели заданий и их автоматический учёт.

За столом мастер сам ведёт учёт: «волков убито три из пяти», «амулет уже
у вас». В VK-боте задание раньше было одной строкой, а игрок сам
объявлял «/квест выполнить 3» и получал награду — учёта не было вовсе.

Этот модуль добавляет к каждому заданию набор измеримых целей и
продвигает их по фактам игры, а не по словам игрока:

* ``defeat``  — победить противника (конец боя, по именам павших);
* ``collect`` — получить предмет (подъём в сцене, покупка);
* ``arrive``  — добраться до места (смена локации);
* ``talk``    — поговорить с NPC (реплика NPC в диалоге).

Цели выводятся детерминированно из русского текста задания (его пишет
модель, но разбирает только код), поэтому новых обращений к модели нет.
Если из текста ничего не вывелось, целей не создаётся и задание
сохраняет прежнее поведение с ручным подтверждением.
"""
from __future__ import annotations

import difflib
import re
import sqlite3

OBJECTIVE_KINDS = ("defeat", "collect", "arrive", "talk")

KIND_LABELS = {
    "defeat": "победить",
    "collect": "получить",
    "arrive": "добраться",
    "talk": "поговорить",
}

MAX_OBJECTIVES_PER_QUEST = 3
MAX_TARGET_CHARS = 60

# Разбор русского текста задания: группа 1 — счётчик (необязательно),
# группа 2 — цель. Порядок важен: «поговорить с» должно сработать раньше
# общего «найти».
_WORD_NUMBERS = {
    "один": 1, "одного": 1, "одну": 1, "два": 2, "двух": 2, "две": 2,
    "три": 3, "трех": 3, "трёх": 3, "четыре": 4, "четырех": 4,
    "пять": 5, "пяти": 5, "шесть": 6, "шести": 6, "семь": 7, "семи": 7,
    "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9, "десять": 10, "десяти": 10,
}
_COUNT = r"(?:(\d{1,2}|" + "|".join(_WORD_NUMBERS) + r")\s+)?"

_DERIVE_RULES: tuple[tuple[str, str], ...] = (
    (
        "talk",
        r"\b(?:поговор\w+|переговор\w+|побесед\w+|расспрос\w+|спрос\w+|узна\w+|"
        r"сообщ\w+|передай|передать|доложи|доложить)\s+(?:с|со|у|об|о|про)?\s*" + _COUNT + r"(.+)",
    ),
    (
        "defeat",
        r"\b(?:убей|убить|убива\w+|уничтож\w+|перебей|перебить|победи|победить|"
        r"истреб\w+|зачист\w+|прикончи|прикончить|разберись\s+с|разобраться\s+с|"
        r"разгроми|разгромить)\s+" + _COUNT + r"(.+)",
    ),
    (
        "arrive",
        r"\b(?:доберись\s+до|добраться\s+до|дойди\s+до|дойти\s+до|добежи\s+до|"
        r"отправляйся\s+(?:в|во|на|к)|отправиться\s+(?:в|во|на|к)|"
        r"приди\s+(?:в|во|на|к)|прийти\s+(?:в|во|на|к)|посети|посетить|"
        r"сходи\s+(?:в|во|на|к)|вернись\s+(?:в|во|на|к)|вернуться\s+(?:в|во|на|к))\s*"
        + _COUNT + r"(.+)",
    ),
    (
        "collect",
        r"\b(?:принеси|принести|добудь|добыть|достань|достать|собери|собрать|"
        r"раздобудь|раздобыть|отыщи|отыскать|найди|найти|верни|вернуть|"
        r"забери|забрать|получи|получить|отнеси|отнести|доставь|доставить|"
        r"вручи|вручить)\s+" + _COUNT + r"(.+)",
    ),
)

_COMPILED_RULES = tuple(
    (kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in _DERIVE_RULES
)

# Служебные слова: они не помогают опознать цель и портят сравнение.
_STOP_WORDS = frozenset({
    "его", "ее", "её", "их", "them", "это", "этот", "эту", "этого", "там",
    "сюда", "туда", "обратно", "назад", "затем", "потом", "чтобы", "когда",
    "если", "который", "которая", "которое", "которые", "про", "для", "над",
    "под", "при", "без", "возле", "около", "после", "перед", "через",
    "мне", "нам", "тебе", "вам", "себе", "всех", "всем",
})

# Текст задания часто содержит несколько поручений через «и» / «,».
_CLAUSE_SPLIT = re.compile(r"\s*(?:,|;|\.|\bи\b|\bа\s+затем\b|\bпотом\b|\bзатем\b)\s*")

_WORD_RE = re.compile(r"[a-zа-я][a-zа-я-]*", re.IGNORECASE)


def _db_path() -> str:
    from app.characters import DB_PATH

    return str(DB_PATH)


def init_quest_objectives(db_path: str | None = None) -> None:
    path = db_path or _db_path()
    with sqlite3.connect(path) as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS campaign_quest_objectives (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                quest_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                target TEXT NOT NULL,
                required INTEGER NOT NULL DEFAULT 1 CHECK(required > 0),
                progress INTEGER NOT NULL DEFAULT 0 CHECK(progress >= 0),
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(quest_id, kind, target)
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS ix_quest_objectives_quest "
            "ON campaign_quest_objectives(quest_id)"
        )


# ---------------------------------------------------------------------------
# Сопоставление целей с событиями мира
# ---------------------------------------------------------------------------


def normalize_target(value: str) -> str:
    """Привести цель к сравнимому виду (регистр, ё, пунктуация)."""
    text = str(value or "").casefold().replace("ё", "е")
    text = re.sub(r"[«»\"'()\[\]]+", " ", text)
    return re.sub(r"\s+", " ", text).strip(" .,:;!?-")


def significant_words(value: str) -> list[str]:
    """Значимые слова цели (без предлогов и служебных слов)."""
    words = []
    for word in _WORD_RE.findall(normalize_target(value)):
        if len(word) < 3 or word in _STOP_WORDS:
            continue
        words.append(word)
    return words


def _common_prefix(first: str, second: str) -> int:
    common = 0
    for left, right in zip(first, second):
        if left != right:
            break
        common += 1
    return common


def _word_matches(first: str, second: str) -> bool:
    """Совпадение двух русских слов по общему корню.

    Падеж и число меняют окончание, но не корень: «волк»/«волков» и
    «амулет»/«амулета» — одно и то же слово, а «волк»/«волшебник» — нет.
    Беглая гласная в корне («замок»/«замка») оставляет всего три общих
    буквы, поэтому для таких пар дополнительно требуется высокое общее
    сходство — иначе «замка» совпало бы с «замарашкой».
    """
    if first == second:
        return True
    shorter, longer = sorted((first, second), key=len)
    common = _common_prefix(shorter, longer)
    if len(shorter) < 4:
        # Трёхбуквенный корень принимаем только как полный префикс
        # почти такого же слова («кот»/«кота»), иначе «вол» совпал бы
        # с «волковом».
        return common == len(shorter) and len(longer) - len(shorter) <= 2
    if common >= 4 and common >= len(shorter) - 3:
        return True
    if common >= 3:
        return difflib.SequenceMatcher(None, shorter, longer).ratio() >= 0.75
    return False


def target_matches(objective_target: str, event_target: str) -> bool:
    """Относится ли событие мира к этой цели задания."""
    objective_words = significant_words(objective_target)
    event_words = significant_words(event_target)
    if not objective_words or not event_words:
        return False
    return any(
        _word_matches(left, right)
        for left in objective_words
        for right in event_words
    )


# ---------------------------------------------------------------------------
# Вывод целей из текста задания
# ---------------------------------------------------------------------------


def _parse_count(raw: str | None) -> int:
    if not raw:
        return 1
    text = str(raw).strip().casefold().replace("ё", "е")
    if text.isdigit():
        return max(1, min(99, int(text)))
    return _WORD_NUMBERS.get(text, 1)


def _clean_derived_target(raw: str) -> str:
    """Обрезать хвост цели до смысловой группы («волков в лесу» → «волков»)."""
    text = normalize_target(raw)
    # Отрезаем поясняющие предложные группы: цель — то, что до предлога.
    text = re.split(
        r"\s+(?:в|во|на|из|изо|у|к|ко|с|со|от|до|для|про|об|о|при|за|под|над)\s+",
        text,
        maxsplit=1,
    )[0]
    words = [
        word for word in _WORD_RE.findall(text)
        if word not in _STOP_WORDS
    ]
    return " ".join(words[:4])[:MAX_TARGET_CHARS].strip()


def derive_objectives(text: str) -> list[tuple[str, str, int]]:
    """Вывести ``(kind, target, required)`` из текста задания.

    Разбор только детерминированный: модель формулирует задание, но
    превращает его в измеримые цели исключительно код.
    """
    source = str(text or "").strip()
    if not source:
        return []
    derived: list[tuple[str, str, int]] = []
    seen: set[tuple[str, str]] = set()
    for clause in _CLAUSE_SPLIT.split(source):
        clause = clause.strip()
        if len(clause) < 4:
            continue
        for kind, pattern in _COMPILED_RULES:
            match = pattern.search(clause)
            if match is None:
                continue
            target = _clean_derived_target(match.group(2) or "")
            if not target or len(target) < 3:
                break
            key = (kind, target)
            if key in seen:
                break
            seen.add(key)
            derived.append((kind, target, _parse_count(match.group(1))))
            break
        if len(derived) >= MAX_OBJECTIVES_PER_QUEST:
            break
    return derived


# ---------------------------------------------------------------------------
# Хранение
# ---------------------------------------------------------------------------


def add_objective(
    quest_id: int,
    kind: str,
    target: str,
    required: int = 1,
    db_path: str | None = None,
) -> int:
    if kind not in OBJECTIVE_KINDS:
        raise ValueError(f"Неизвестный тип цели: {kind}.")
    cleaned = normalize_target(target)[:MAX_TARGET_CHARS]
    if not cleaned:
        raise ValueError("У цели задания должно быть описание.")
    path = db_path or _db_path()
    init_quest_objectives(path)
    with sqlite3.connect(path) as db:
        db.execute(
            """INSERT OR IGNORE INTO campaign_quest_objectives
                   (quest_id, kind, target, required)
               VALUES (?, ?, ?, ?)""",
            (int(quest_id), kind, cleaned, max(1, min(99, int(required)))),
        )
        row = db.execute(
            "SELECT id FROM campaign_quest_objectives "
            "WHERE quest_id=? AND kind=? AND target=?",
            (int(quest_id), kind, cleaned),
        ).fetchone()
    return int(row[0])


def _row_to_objective(row) -> dict:
    required = max(1, int(row[4]))
    progress = max(0, int(row[5]))
    return {
        "id": int(row[0]),
        "quest_id": int(row[1]),
        "kind": str(row[2]),
        "target": str(row[3]),
        "required": required,
        "progress": min(progress, required),
        "done": progress >= required,
    }


_OBJECTIVE_COLUMNS = "id, quest_id, kind, target, required, progress"


def list_objectives(quest_id: int, db_path: str | None = None) -> list[dict]:
    path = db_path or _db_path()
    init_quest_objectives(path)
    with sqlite3.connect(path) as db:
        rows = db.execute(
            f"SELECT {_OBJECTIVE_COLUMNS} FROM campaign_quest_objectives "
            "WHERE quest_id=? ORDER BY id",
            (int(quest_id),),
        ).fetchall()
    return [_row_to_objective(row) for row in rows]


def ensure_objectives_for_quest(quest: dict, db_path: str | None = None) -> list[dict]:
    """Создать цели задания из его текста (идемпотентно)."""
    quest_id = int(quest["id"])
    existing = list_objectives(quest_id, db_path=db_path)
    if existing:
        return existing
    source = " ".join(
        part for part in (quest.get("objective"), quest.get("title")) if part
    )
    for kind, target, required in derive_objectives(source):
        add_objective(quest_id, kind, target, required, db_path=db_path)
    return list_objectives(quest_id, db_path=db_path)


def objectives_complete(quest_id: int, db_path: str | None = None) -> bool | None:
    """``True``/``False`` для задания с целями, ``None`` — целей нет."""
    objectives = list_objectives(quest_id, db_path=db_path)
    if not objectives:
        return None
    return all(objective["done"] for objective in objectives)


def format_objectives(objectives: list[dict]) -> list[str]:
    """Строки прогресса для `/квест`."""
    lines = []
    for objective in objectives:
        mark = "✅" if objective["done"] else "⬜"
        counter = (
            f" ({objective['progress']}/{objective['required']})"
            if objective["required"] > 1 else ""
        )
        label = KIND_LABELS.get(objective["kind"], objective["kind"])
        lines.append(f"  {mark} {label}: {objective['target']}{counter}")
    return lines


# ---------------------------------------------------------------------------
# Продвижение по фактам игры
# ---------------------------------------------------------------------------


def record_progress(
    campaign_id: str,
    kind: str,
    target: str,
    amount: int = 1,
    db_path: str | None = None,
) -> list[dict]:
    """Продвинуть подходящие цели активных заданий кампании.

    Возвращает список изменённых целей; у каждой — название задания и
    флаг ``quest_complete`` (все цели этого задания закрыты). Награду
    модуль не выдаёт: её по-прежнему подтверждает игрок командой
    ``/квест выполнить`` — но теперь только при закрытых целях.
    """
    if kind not in OBJECTIVE_KINDS:
        raise ValueError(f"Неизвестный тип цели: {kind}.")
    event_target = normalize_target(target)
    if not event_target or not str(campaign_id or "").strip():
        return []
    step = max(1, int(amount))

    from app.campaign_memory import list_quests

    path = db_path or _db_path()
    init_quest_objectives(path)
    updates: list[dict] = []
    for quest in list_quests(str(campaign_id), status="active", db_path=path):
        objectives = ensure_objectives_for_quest(quest, db_path=path)
        changed = False
        for objective in objectives:
            if objective["kind"] != kind or objective["done"]:
                continue
            if not target_matches(objective["target"], event_target):
                continue
            new_progress = min(objective["required"], objective["progress"] + step)
            if new_progress == objective["progress"]:
                continue
            with sqlite3.connect(path) as db:
                db.execute(
                    "UPDATE campaign_quest_objectives "
                    "SET progress=?, updated_at=CURRENT_TIMESTAMP WHERE id=?",
                    (new_progress, objective["id"]),
                )
            objective["progress"] = new_progress
            objective["done"] = new_progress >= objective["required"]
            changed = True
            updates.append({
                "quest_id": int(quest["id"]),
                "quest_title": str(quest["title"]),
                "kind": kind,
                "target": objective["target"],
                "progress": new_progress,
                "required": objective["required"],
                "done": objective["done"],
                "quest_complete": False,
            })
        if changed:
            complete = all(item["done"] for item in objectives)
            for update in updates:
                if update["quest_id"] == int(quest["id"]):
                    update["quest_complete"] = complete
    return updates


def format_progress_notes(updates: list[dict]) -> str:
    """Короткая сводка для чата о продвижении заданий."""
    if not updates:
        return ""
    lines = []
    for update in updates:
        counter = (
            f" {update['progress']}/{update['required']}"
            if update["required"] > 1 else ""
        )
        mark = "✅" if update["done"] else "▫️"
        lines.append(
            f"{mark} «{update['quest_title']}» — "
            f"{KIND_LABELS.get(update['kind'], update['kind'])}: "
            f"{update['target']}{counter}"
        )
    # Готовое задание называем вместе с его номером: подсказка с буквальным
    # «ID» заставляла игрока лезть в /квест за номером.
    done_quests: dict[int, str] = {}
    for update in updates:
        if update["quest_complete"]:
            done_quests[int(update["quest_id"])] = update["quest_title"]
    for quest_id in sorted(done_quests):
        lines.append(
            f"🧭 Все цели задания «{done_quests[quest_id]}» выполнены — "
            f"отчитайся: /квест выполнить {quest_id}."
        )
    return "🧭 Задания:\n" + "\n".join(lines)


def record_and_format(
    peer_id: int,
    kind: str,
    target: str,
    amount: int = 1,
    db_path: str | None = None,
) -> str:
    """Удобная обёртка для обработчиков VK: учёт + текст для чата.

    Никогда не бросает исключений: учёт заданий не должен ломать ход.
    """
    try:
        from app.campaign_memory import current_campaign_id

        campaign_id = current_campaign_id(int(peer_id), db_path=db_path)
        if not campaign_id:
            return ""
        return format_progress_notes(
            record_progress(campaign_id, kind, target, amount, db_path=db_path)
        )
    except Exception:  # noqa: BLE001 — учёт целей не критичен для хода
        return ""
