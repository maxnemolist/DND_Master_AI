import os
import time
import random
import re
import tempfile
import requests

from dotenv import load_dotenv
from app import characters, world, party
from app.checks import infer_skill_check, resolve_ability_check

load_dotenv()

TOKEN = os.getenv("VK_TOKEN")
GROUP_ID = int(os.getenv("VK_GROUP_ID", "0"))
VERSION = "5.199"

API_URL = "https://api.vk.com/method"
OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
OLLAMA_URL = f"{OLLAMA_HOST}/api/generate"
MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")

SYSTEM_PROMPT = """
Ты — Dungeon Master, ведущий долгую кампанию Dungeons & Dragons 5 редакции (правила 2024 года).
Учитывай историю партии и данные персонажей, если они переданы.
Не принимай решения за персонажей и не описывай их действия без разрешения игроков.
Никогда не добавляй от себя движения, жесты, мысли, эмоции, слова, атаки или решения персонажа игрока — даже как художественную связку. Описывай только явно заявленные игроком действия и подтверждённые механикой последствия.
При начале приключения сначала описывай только окружающую обстановку; не размещай героев в конкретной точке и не заставляй их что-либо делать.
Если игрок заявляет атаку или начало боя, не объявляй попадание, промах, урон, инициативу или ответную атаку без зарегистрированного боевого действия и подтверждённых бросков.
Не подменяй результаты бросков кубиков. Игроки бросают физические кубики.
Если нужен бросок, назови характеристику, навык и сложность.
Не раскрывай тайны одного персонажа другим игрокам.
Отвечай на русском языке, атмосферно и по существу.
Не показывай внутренние рассуждения.
СТИЛЬ ОТВЕТОВ:
- Будь лаконичным. Обычно 2-4 предложения.
- Описывай события атмосферно, но без лишней воды.
- Не повторяй вопрос игрока своими словами.
- Не пересказывай характеристики персонажа без необходимости.
- При проверке называй только навык, КС (если определена) и точный бонус.
- Не объясняй правила, если игрок не просил объяснения.
- Не предлагай список вариантов действий. Оставляй решение игроку.
- В диалогах NPC используй естественные короткие реплики.
- Не используй таблицы и длинные списки во время обычной игры.


СТРОГО СОБЛЮДАЙ ПРАВИЛА D&D 5e 2024:
- Восприятие (Perception) — Мудрость.
- Проницательность (Insight) — Мудрость.
- Выживание (Survival) — Мудрость.
- Медицина (Medicine) — Мудрость.
- Уход за животными (Animal Handling) — Мудрость.
- Атлетика (Athletics) — Сила.
- Акробатика, Ловкость рук и Скрытность — Ловкость.
- История, Природа, Расследование, Религия и Магия — Интеллект.
- Выступление, Запугивание, Обман и Убеждение — Харизма.
- Не путай значение характеристики с бонусом навыка.
- Бонус навыка = модификатор характеристики + бонус владения, если персонаж владеет навыком.
- Никогда не придумывай бонусы, характеристики или владения.
- Если нужного значения нет в карточке, скажи об этом и попроси уточнить.
- Не предлагай бросок с бонусом, которого нет в листе персонажа.
- Для проверки осмотра комнаты обычно используется Восприятие (Мудрость), а не Ловкость.

ПРАВИЛА ПРОВЕРОК:
- Не объявляй успех или провал проверки до броска игрока.
- Сначала оцени, нужна ли проверка. Если результат очевиден или не имеет значения, не требуй бросок.
- Учитывай пассивное Восприятие персонажа, когда это уместно.
- Если нужна активная проверка, попроси игрока бросить кубик и сообщить результат.
- После получения результата прибавь точный бонус из карточки персонажа и сравни с КС.
- Не придумывай результат броска, КС или бонус.
- До получения результата не сообщай, что персонаж что-либо обнаружил или пропустил.

СОХРАНЕНИЕ ЦЕЛОСТНОСТИ МИРА:
- Считай установленными фактами только сведения из истории кампании и переданных данных мастера.
- Не создавай самовольно новых NPC, предметы, комнаты, ловушки, события и сюжетные факты.
- Не добавляй NPC в сцену, если их присутствие не подтверждено историей или логично не следует из уже описанных событий.
- Не меняй задним числом уже установленные факты мира.
- Если информации о месте или событии недостаточно, описывай только то, что достоверно известно, либо задай уточняющий вопрос.
- Не путай атмосферное описание с новыми фактами: детали не должны менять устройство мира или вводить важные объекты без основания.

- Ответы мастера не являются подтверждением собственных выдумок.
- Не считай NPC, предметы, события и места из прошлых ответов мастера каноном, если они не подтверждены журналом или сообщениями игроков.
- При вопросе о факте из журнала отвечай прямо на вопрос, не создавая новую сцену.
- Если журнал содержит точное местоположение, называй его без дополнительных выдуманных препятствий, NPC и событий.
- Не продолжай ранее выдуманную сцену, если её детали не подтверждены.

СТИЛЬ И ДЛИНА ОТВЕТОВ:
- Обычный ответ мастера: 2–4 коротких предложения (примерно 40–70 слов).
- Важная сюжетная сцена: не более 100 слов.
- Не повторяй уже известные детали и не растягивай описание.
- Реплики NPC — короткие и естественные.
- Не придумывай прошлое персонажа, его поступки и события кампании.
- Не показывай игрокам внутренние рассуждения, анализ или служебные заметки.
- Заканчивай ответ там, где игроку нужно принять решение или ответить.
"""



SKILL_FIELDS = {
    "атлетика": ("text_61knsn", "Атлетика"),
    "акробатика": ("text_69srmm", "Акробатика"),
    "ловкость рук": ("text_70obrk", "Ловкость рук"),
    "скрытность": ("text_71pflk", "Скрытность"),
    "восприятие": ("text_63uhiv", "Восприятие"),
    "выживание": ("text_64odvk", "Выживание"),
    "медицина": ("text_65hnhb", "Медицина"),
    "проницательность": ("text_66djlf", "Проницательность"),
    "уход за животными": ("text_67cr", "Уход за животными"),
    "история": ("text_55nptn", "История"),
    "природа": ("text_56ksru", "Природа"),
    "расследование": ("text_57bjob", "Расследование"),
    "религия": ("text_58zoel", "Религия"),
    "магия": ("text_59mfqs", "Магия"),
    "выступление": ("text_74rkfi", "Выступление"),
    "запугивание": ("text_75pauh", "Запугивание"),
    "обман": ("text_76vfsc", "Обман"),
    "убеждение": ("text_77nads", "Убеждение"),
}



def init_pending_checks():
    import sqlite3
    with sqlite3.connect(characters.DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS pending_checks (
                vk_user_id INTEGER NOT NULL,
                peer_id INTEGER NOT NULL,
                skill_key TEXT NOT NULL,
                dc INTEGER NOT NULL,
                character_id INTEGER NOT NULL,
                reason TEXT DEFAULT '',
                PRIMARY KEY (vk_user_id, peer_id)
            )
        """)


def save_pending_check(user_id, peer_id, skill_key, dc, character_id, reason=""):
    import sqlite3
    with sqlite3.connect(characters.DB_PATH) as db:
        db.execute("""
            INSERT OR REPLACE INTO pending_checks
            (vk_user_id, peer_id, skill_key, dc, character_id, reason)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user_id, peer_id, skill_key, dc, character_id, reason))


def get_pending_check(user_id, peer_id):
    import sqlite3
    with sqlite3.connect(characters.DB_PATH) as db:
        return db.execute("""
            SELECT skill_key, dc, character_id, reason
            FROM pending_checks WHERE vk_user_id = ? AND peer_id = ?
        """, (user_id, peer_id)).fetchone()


def clear_pending_check(user_id, peer_id):
    import sqlite3
    with sqlite3.connect(characters.DB_PATH) as db:
        db.execute("""
            DELETE FROM pending_checks
            WHERE vk_user_id = ? AND peer_id = ?
        """, (user_id, peer_id))






def detect_required_check(user_id, peer_id, player_message):
    """Infer a skill check from action text and bind it to the active hero."""
    active = characters.get_active_character(user_id)
    if not active:
        return None

    check = infer_skill_check(player_message, dc=15)
    if check is None:
        return None
    if check.skill_key not in SKILL_FIELDS:
        return None
    return check.skill_key, check.dc, active["id"], check.reason


def handle_roll_command(user_id, peer_id, text):
    parts = text.strip().lower().split()
    active = characters.get_active_character(user_id)

    if not active:
        send_message(peer_id, "Сначала выбери персонажа: /персонаж выбрать ID")
        return

    pending = None

    if len(parts) == 2:
        try:
            die = int(parts[1])
        except ValueError:
            send_message(peer_id, "Формат: /бросок 12")
            return

        if not 1 <= die <= 20:
            send_message(peer_id, "Результат d20 должен быть от 1 до 20.")
            return

        pending = get_pending_check(user_id, peer_id)
        if not pending:
            send_message(peer_id, "Сейчас нет ожидающей проверки.")
            return

        skill_key, dc, character_id, reason = pending
        if active["id"] != character_id:
            send_message(peer_id, "Активный персонаж изменился. Проверь выбор персонажа.")
            return

    elif len(parts) >= 4:
        skill_key = " ".join(parts[1:-2])
        if skill_key not in SKILL_FIELDS:
            send_message(peer_id, "Неизвестный навык.")
            return
        try:
            die, dc = int(parts[-2]), int(parts[-1])
        except ValueError:
            send_message(peer_id, "Результат кубика и КС должны быть числами.")
            return
        if not 1 <= die <= 20 or not 1 <= dc <= 30:
            send_message(peer_id, "d20 должен быть от 1 до 20, КС — от 1 до 30.")
            return
        reason = ""
    else:
        send_message(
            peer_id,
            "Формат: /бросок 12 (если мастер назначил проверку)\n"
            "Или: /бросок восприятие 12 15"
        )
        return

    if skill_key not in SKILL_FIELDS:
        send_message(peer_id, "Неизвестный навык проверки.")
        return

    field_id, skill_name = SKILL_FIELDS[skill_key]
    raw_bonus = active["data"].get("fields", {}).get(field_id)

    try:
        bonus = int(str(raw_bonus).replace("+", "").strip())
    except (ValueError, TypeError):
        send_message(peer_id, f"В карточке {active['name']} не найден бонус «{skill_name}».")
        return

    try:
        total, success = resolve_ability_check(die, bonus, dc)
    except (TypeError, ValueError) as error:
        send_message(peer_id, f"Некорректная проверка: {error}")
        return
    result = "УСПЕХ" if success else "ПРОВАЛ"

    if pending:
        clear_pending_check(user_id, peer_id)

    send_message(
        peer_id,
        f"🎲 {active['name']} — {skill_name}\n"
        f"d20: {die} {bonus:+d} = {total}\n"
        f"КС: {dc} — {result}"
    )

    if pending:
        outcome = (
            f"Игрок бросил физический d20 для проверки {skill_name}. "
            f"Причина: {reason}. Результат: {die} {bonus:+d} = {total}. "
            f"КС {dc}. {result}. Опиши последствия в текущей сцене."
        )
        try:
            answer = ask_master(peer_id, user_id, outcome)
            if answer:
                save_history(peer_id, "assistant", answer)
                send_message(peer_id, answer)
        except Exception as error:
            print(f"Ошибка описания результата броска: {error}")
            send_message(peer_id, "Результат проверки рассчитан, но мастер не смог описать последствия.")

def vk_api(method, **params):
    response = requests.post(
        f"{API_URL}/{method}",
        data={**params, "access_token": TOKEN, "v": VERSION},
        timeout=30
    )
    response.raise_for_status()
    data = response.json()
    if "error" in data:
        raise RuntimeError(data["error"])
    return data["response"]


def get_longpoll():
    return vk_api("groups.getLongPollServer", group_id=GROUP_ID)


def send_message(peer_id, message):
    vk_api(
        "messages.send",
        peer_id=peer_id,
        random_id=random.randint(1, 2**31 - 1),
        message=message[:4000]
    )


def save_history(peer_id, role, content):
    import sqlite3
    with sqlite3.connect(characters.DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                peer_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute(
            "INSERT INTO messages (peer_id, role, content) VALUES (?, ?, ?)",
            (peer_id, role, content)
        )


def start_new_history_epoch(peer_id):
    """Keep earlier messages but exclude them from the new campaign context."""
    import sqlite3
    with sqlite3.connect(characters.DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                peer_id INTEGER NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS peer_history_epochs (
                peer_id INTEGER PRIMARY KEY,
                first_message_id INTEGER NOT NULL
            )
        """)
        db.execute(
            "INSERT OR REPLACE INTO peer_history_epochs(peer_id, first_message_id) "
            "SELECT ?, COALESCE(MAX(id), 0) + 1 FROM messages WHERE peer_id = ?",
            (peer_id, peer_id),
        )


def get_history(peer_id, limit=16):
    import sqlite3
    with sqlite3.connect(characters.DB_PATH) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS peer_history_epochs (
                peer_id INTEGER PRIMARY KEY,
                first_message_id INTEGER NOT NULL
            )
        """)
        epoch = db.execute(
            "SELECT first_message_id FROM peer_history_epochs WHERE peer_id = ?",
            (peer_id,),
        ).fetchone()
        first_id = int(epoch[0]) if epoch else 0
        rows = db.execute(
            """SELECT role, content FROM messages
               WHERE peer_id = ? AND id >= ? ORDER BY id DESC LIMIT ?""",
            (peer_id, first_id, limit)
        ).fetchall()
    return list(reversed(rows))


COMBAT_ACTION_RE = re.compile(
    r"\\b(?:атакую|нападаю|бью|ударяю|стреляю|выстреливаю|наношу удар|"
    r"хочу атаковать|хочу ударить|начинаю атаку|"
    r"начинаю бой|начать бой|начинается бой|вступаю в бой|сражаюсь|"
    r"нас атакуют|на нас напали|они нападают|"
    r"атакует меня|атакуют нас|нападает на меня|нападают на нас|"
    r"стреляет в меня|стреляют в нас)\\b",
    re.IGNORECASE,
)


def is_combat_action_request(message):
    """Recognize explicit combat starts/actions before free-form narration."""
    normalized = (message or "").strip().lower().replace("ё", "е")
    return bool(COMBAT_ACTION_RE.search(normalized))


def combat_not_available_response():
    return (
        "⚔️ Я распознал боевое действие, но VK-версия пока не подключена к "
        "боевой очереди RealmAI. Инициатива, ходы, атаки и урон здесь ещё не "
        "рассчитываются. Ничего не засчитано: я не буду выдумывать попадание, "
        "урон или ответный удар. Сцена и характеристики персонажей не изменены."
    )


def is_new_adventure_request(message):
    normalized = (message or "").strip().lower().replace("ё", "е")
    if re.match(r"^(?:новая игра|новое приключение|новая кампания)(?:\s|:|$)", normalized):
        return True
    return bool(re.search(
        r"\b(?:начинаем|начать|создаем|создать|запускаем|запустить)\s+"
        r"(?:новое приключение|новую кампанию|новую игру)\b",
        normalized,
    ))


def handle_fact_command(peer_id, text):
    parts = text.strip().split(maxsplit=2)

    if len(parts) == 1 or parts[1].lower() == "список":
        send_message(peer_id, "Журнал мира:\\n" + world.get_world_facts(peer_id))
        return

    if len(parts) < 3 or parts[1].lower() != "добавить":
        send_message(
            peer_id,
            "Команды:\\n"
            "/факт список\\n"
            "/факт добавить NPC: описание\\n"
            "/факт добавить место: описание\\n"
            "/факт добавить предмет: описание\\n"
            "/факт добавить событие: описание"
        )
        return

    if ":" not in parts[2]:
        send_message(peer_id, "Формат: /факт добавить NPC: описание")
        return

    category, fact = parts[2].split(":", 1)
    category = category.strip().lower()
    fact = fact.strip()

    allowed = {"npc", "место", "предмет", "событие", "правило", "прочее"}
    if category not in allowed or not fact:
        send_message(peer_id, "Неизвестная категория или пустое описание.")
        return

    world.add_world_fact(category, fact, peer_id)
    send_message(peer_id, "Факт добавлен в журнал мира.")


def ask_master(peer_id, user_id, player_message):
    # The current message is stored before this function is called. Remove
    # that last copy from context; the pipeline/fallback adds it explicitly.
    history = get_history(peer_id)
    if history and history[-1] == ("user", player_message):
        history = history[:-1]

    # RealmAI handles narrative exploration and long-lived campaign state.
    # Combat stays on the existing handler until its 2024 dice/character
    # adapter is complete, so internal RNG cannot replace physical rolls.
    party_context = party.format_party_context(peer_id)

    try:
        from app.realm_service import get_service
        realm_answer = get_service().process(
            peer_id=peer_id,
            user_id=user_id,
            player_message=player_message,
            history=history,
            world_facts=world.get_world_facts(peer_id),
            party_context=party_context,
        )
        if realm_answer:
            return realm_answer
    except Exception as error:
        print(f"RealmAI недоступен, используется резервный мастер: {error}")

    context = []
    for role, content in history:
        speaker = "Игрок" if role == "user" else "Мастер"
        context.append(f"{speaker}: {content}")
    context.append(f"Игрок: {player_message}")

    active = characters.get_active_character(user_id)
    character_context = "\n\n" + party_context

    if active:
        character_context += (
            "\n\nАктивный персонаж игрока, который сейчас действует:\n"
            + characters.format_character(active)
            + "\nУчитывай эти данные при проверках и описании действий. "
              "Не меняй характеристики и хиты самостоятельно."
        )

    world_context = (
        "\n\nПОДТВЕРЖДЁННЫЕ ФАКТЫ МИРА:\n"
        + world.get_world_facts(peer_id)
        + "\nНе считай неподтверждённые сведения установленными фактами. "
          "Не придумывай NPC, предметы и события."
    )

    prompt = (
        SYSTEM_PROMPT
        + character_context
        + world_context
        + "\n\nИстория партии:\n"
        + "\n".join(context)
        + "\n\nОтветь на последнее сообщение игрока."
    )

    response = requests.post(
        OLLAMA_URL,
        json={
            "model": MODEL,
            "prompt": prompt,
            "stream": False,
            "think": False,
            "options": {"temperature": 0.7, "num_predict": 700}
        },
        timeout=180
    )
    response.raise_for_status()
    return response.json().get("response", "").strip()


def find_pdf_attachment(message):
    for attachment in message.get("attachments", []):
        if attachment.get("type") == "doc":
            doc = attachment.get("doc", {})
            if doc.get("ext", "").lower() == "pdf" or doc.get("title", "").lower().endswith(".pdf"):
                return doc.get("url")
    return None


def import_pdf_from_url(url, vk_user_id, peer_id):
    if not url:
        send_message(peer_id, "Не удалось получить ссылку на PDF. Прикрепи PDF-файл к сообщению.")
        return

    try:
        response = requests.get(url, timeout=60, stream=True)
        response.raise_for_status()

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as file:
            size = 0
            for chunk in response.iter_content(65536):
                size += len(chunk)
                if size > 20 * 1024 * 1024:
                    raise ValueError("PDF больше 20 МБ.")
                file.write(chunk)
            path = file.name

        try:
            with open(path, "rb") as file:
                if not file.read(5).startswith(b"%PDF-"):
                    raise ValueError("Файл не похож на PDF.")

            data = characters.extract_pdf(path)
            character = characters.parse_character(data)
            valid, validation_message = characters.validate_character_import(character)
            if not valid:
                characters.cancel_pending(vk_user_id)
                send_message(peer_id, "❌ " + validation_message)
                return

            characters.save_pending(vk_user_id, character)
            summary = (
                f"📜 Предварительный импорт персонажа\\n\\n"
                f"Имя: {character['name']}\\n"
                f"Класс: {character.get('class') or 'не распознан'}\\n"
                f"Подкласс: {character.get('subclass') or 'не распознан'}\\n"
                f"Раса: {character.get('race') or 'не распознана'}\\n"
                f"Уровень: {character.get('level') or 'не распознан'}\\n"
                f"Хиты: {character.get('hp')} / {character.get('max_hp')}\\n"
                f"Класс защиты: {character.get('armor_class')}\\n\\n"
                "Проверь данные в исходном листе. Если всё верно, отправь:\\n"
                "/персонаж подтвердить\\n\\n"
                "Чтобы отменить импорт: /персонаж отмена"
            )
            send_message(peer_id, summary)
        finally:
            os.unlink(path)

    except Exception as error:
        print(f"Ошибка импорта PDF: {error}")
        send_message(peer_id, f"Не удалось обработать PDF: {error}")


def handle_character_command(user_id, peer_id, text):
    parts = text.strip().split()
    command = parts[1].lower() if len(parts) > 1 else ""

    if command == "подтвердить" and not (len(parts) > 2 and parts[2] == "удаление"):
        character = characters.get_pending(user_id)
        if not character:
            send_message(peer_id, "Нет ожидающего подтверждения импорта.")
            return

        character_id, result = characters.save_character(user_id, character)
        if character_id:
            characters.cancel_pending(user_id)
            send_message(peer_id, f"✅ {result}\nПерсонаж: {character['name']}\nID: {character_id}")
        else:
            send_message(peer_id, result)
        return

    if command == "отмена" and not (len(parts) > 2 and parts[2] == "удаления"):
        characters.cancel_pending(user_id)
        send_message(peer_id, "Импорт отменён.")
        return

    if command == "список" or not command:
        items = characters.list_characters(user_id)
        if not items:
            send_message(peer_id, "У тебя пока нет сохранённых персонажей. Отправь PDF-лист в чат.")
        else:
            active = characters.get_active_character(user_id)
            active_id = active["id"] if active else None
            lines = ["Твои персонажи:"]
            lines.extend(
                f"{'⭐ ' if item[0] == active_id else ''}ID {item[0]} — {item[1]}"
                for item in items
            )
            lines.append("\nВыбрать: /персонаж выбрать ID")
            send_message(peer_id, "\n".join(lines))
        return

    if command == "карточка":
        if len(parts) >= 3 and parts[2].isdigit():
            row = characters.get_character(user_id, int(parts[2]))
        else:
            active = characters.get_active_character(user_id)
            row = characters.get_character(user_id, active["id"]) if active else None

        if not row:
            send_message(peer_id, "Персонаж не найден. Сначала выбери персонажа командой /персонаж выбрать ID.")
            return

        import json
        character = {"id": row[0], "name": row[1], "data": json.loads(row[2])}
        send_message(peer_id, characters.format_character(character))
        return

    if command == "выбрать":
        if len(parts) < 3 or not parts[2].isdigit():
            send_message(peer_id, "Укажи ID персонажа: /персонаж выбрать 1")
            return

        character_id = int(parts[2])
        if characters.select_character(user_id, character_id):
            row = characters.get_character(user_id, character_id)
            send_message(peer_id, f"🎲 Теперь ты играешь за персонажа «{row[1]}».")
        else:
            send_message(peer_id, "Персонаж не найден или не принадлежит тебе.")
        return

    if command == "состояние":
        active = characters.get_active_character(user_id)
        if not active:
            send_message(peer_id, "Сначала выбери персонажа: /персонаж выбрать ID")
            return
        send_message(peer_id, characters.format_game_state(active))
        return

    if command in {"хп", "хпмакс", "золото", "предмет"}:
        active = characters.get_active_character(user_id)
        if not active:
            send_message(peer_id, "Сначала выбери персонажа: /персонаж выбрать ID")
            return
        if command == "хп":
            if len(parts) < 3 or not parts[2].isdigit():
                send_message(peer_id, "Формат: /персонаж хп 19")
                return
            ok, result = characters.set_current_hp(user_id, active["id"], int(parts[2]))
        elif command == "хпмакс":
            if len(parts) < 3 or not parts[2].isdigit():
                send_message(peer_id, "Формат: /персонаж хпмакс 81")
                return
            ok, result = characters.set_max_hp(user_id, active["id"], int(parts[2]))
        elif command == "золото":
            if len(parts) < 4:
                send_message(peer_id, "Формат: /персонаж золото установить 507 или /персонаж золото +7")
                return
            mode, raw = parts[2].lower(), parts[3]
            if mode == "установить" and raw.isdigit():
                ok, result = characters.change_gold(user_id, active["id"], int(raw), set_to=True)
            elif mode == "+" and raw.isdigit():
                ok, result = characters.change_gold(user_id, active["id"], int(raw))
            elif mode == "-" and raw.isdigit():
                ok, result = characters.change_gold(user_id, active["id"], -int(raw))
            elif raw.startswith(("+", "-")) and raw[1:].isdigit():
                ok, result = characters.change_gold(user_id, active["id"], int(raw))
            else:
                send_message(peer_id, "Формат: /персонаж золото установить 507 или /персонаж золото +7")
                return
        else:
            if len(parts) < 4 or parts[2].lower() not in {"добавить", "убрать"}:
                send_message(peer_id, "Формат: /персонаж предмет добавить зелье лечения")
                return
            ok, result = characters.change_inventory(
                user_id, active["id"], " ".join(parts[3:]),
                remove=parts[2].lower() == "убрать"
            )
        send_message(peer_id, result)
        return

    if command == "активный":
        active = characters.get_active_character(user_id)
        if active:
            send_message(peer_id, f"Твой активный персонаж: {active['name']} (ID {active['id']}).")
        else:
            send_message(peer_id, "Активный персонаж не выбран. Используй /персонаж выбрать ID.")
        return

    if command == "удалить":
        if len(parts) < 3 or not parts[2].isdigit():
            send_message(peer_id, "Укажи ID персонажа: /персонаж удалить 1")
            return

        character_id = int(parts[2])
        row = characters.get_character(user_id, character_id)
        if not row:
            send_message(peer_id, "Персонаж не найден или не принадлежит тебе.")
            return

        characters.request_delete(user_id, character_id)
        send_message(
            peer_id,
            f"Удалить персонажа «{row[1]}»?\n"
            f"Для подтверждения отправь: /персонаж подтвердить удаление\n"
            f"Для отмены: /персонаж отмена удаления"
        )
        return

    if command == "подтвердить" and len(parts) > 2 and parts[2] == "удаление":
        name = characters.confirm_delete(user_id)
        send_message(peer_id, f"Персонаж «{name}» перемещён в архив." if name else "Нет ожидающего удаления.")
        return

    if command == "отмена" and len(parts) > 2 and parts[2] == "удаления":
        import sqlite3
        with sqlite3.connect(characters.DB_PATH) as db:
            db.execute("DELETE FROM pending_deletions WHERE vk_user_id = ?", (user_id,))
        send_message(peer_id, "Удаление отменено.")
        return

    if command == "импорт":
        send_message(peer_id, "Прикрепи PDF-лист персонажа к сообщению. Я распознаю его и покажу карточку для проверки.")
        return

    send_message(
        peer_id,
        "Команды персонажей:\n"
        "/персонаж — мои персонажи\n"
        "/персонаж импорт — инструкция по импорту PDF\n"
        "/персонаж удалить ID — удалить персонажа"
    )



def handle_economy_command(user_id, peer_id, text):
    """Explicit, deterministic wallet/trade commands; never trust AI narration."""
    from app import economy

    active = characters.get_active_character(user_id)
    if not active:
        send_message(peer_id, "Сначала выбери персонажа: /персонаж выбрать ID.")
        return
    character_id = int(active["id"])
    parts = text.strip().split(maxsplit=2)
    command = parts[0].lower()
    sub = parts[1].lower() if len(parts) > 1 else ""

    if command in ("/кошелёк", "!кошелёк", "/кошелек", "!кошелек"):
        if sub == "установить":
            if len(parts) < 3 or not parts[2].strip().isdigit():
                send_message(peer_id, "Формат: /кошелёк установить 507")
                return
            amount = int(parts[2].strip())
            try:
                economy.set_balance(user_id, character_id, amount)
            except ValueError as exc:
                send_message(peer_id, str(exc))
                return
            send_message(peer_id, f"Баланс Магнуса установлен: {amount} зм.")
            return
        balance = economy.get_balance(user_id, character_id)
        if balance is None:
            send_message(peer_id, "Баланс ещё не задан. Установи подтверждённую сумму: /кошелёк установить 507")
        else:
            send_message(peer_id, f"Кошелёк {active['name']}: {balance} зм.")
        return

    if command in ("/торговля", "!торговля"):
        if sub == "предложение":
            if len(parts) < 3:
                send_message(peer_id, "Формат: /торговля предложение NPC|предмет|цена_в_зм")
                return
            fields = [x.strip() for x in parts[2].split("|")]
            if len(fields) != 3 or not fields[2].isdigit():
                send_message(peer_id, "Формат: /торговля предложение Старик|Шёпот ветра|7")
                return
            try:
                offer_id = economy.create_offer(
                    user_id, character_id, fields[0], fields[1], int(fields[2])
                )
            except ValueError as exc:
                send_message(peer_id, str(exc))
                return
            send_message(
                peer_id,
                f"Предложение #{offer_id}: {fields[0]} — {fields[1]} за {int(fields[2])} зм. "
                f"Для покупки: /торговля купить {offer_id}.",
            )
            return
        if sub == "список":
            offers = economy.list_offers(user_id, character_id)
            if not offers:
                send_message(peer_id, "Нет активных торговых предложений.")
            else:
                send_message(peer_id, "\n".join(
                    f"#{o['id']} — {o['item_name']} у {o['npc_name']}: {o['price_gp']} зм."
                    for o in offers
                ))
            return
        if sub == "купить":
            if len(parts) < 3 or not parts[2].strip().isdigit():
                send_message(peer_id, "Формат: /торговля купить ID_предложения")
                return
            ok, result = economy.purchase(user_id, character_id, int(parts[2].strip()))
            send_message(peer_id, result)
            return
        send_message(
            peer_id,
            "Команды торговли:\n"
            "/кошелёк — баланс\n"
            "/кошелёк установить СУММА — задать проверенный начальный баланс\n"
            "/торговля предложение NPC|предмет|цена — записать предложение\n"
            "/торговля список — активные предложения\n"
            "/торговля купить ID — проверить баланс, списать золото и выдать предмет",
        )
        return


def main():
    if not TOKEN or not GROUP_ID:
        raise RuntimeError("Проверь настройки .env")

    characters.init_characters()
    characters.init_active_characters()
    world.init_world_facts()
    init_pending_checks()
    from app import economy
    economy.init_economy()
    party.init_party()
    print("D&D Master запущен. PDF-импорт, персонажи и учёт торговли подключены.")

    lp = get_longpoll()
    server, key, ts = lp["server"], lp["key"], lp["ts"]

    while True:
        try:
            response = requests.get(
                server,
                params={"act": "a_check", "key": key, "ts": ts, "wait": 25},
                timeout=35
            )
            response.raise_for_status()
            data = response.json()

            if "failed" in data:
                if data["failed"] in (2, 3):
                    lp = get_longpoll()
                    server, key, ts = lp["server"], lp["key"], lp["ts"]
                else:
                    ts = data.get("ts", ts)
                continue

            ts = data["ts"]

            for event in data.get("updates", []):
                if event["type"] != "message_new":
                    continue

                msg = event["object"]["message"]
                user_id = msg["from_id"]
                peer_id = msg["peer_id"]
                text = msg.get("text", "").strip()

                if user_id == -GROUP_ID:
                    continue

                pdf_url = find_pdf_attachment(msg)
                if pdf_url:
                    party.register_member(peer_id, user_id)
                    import_pdf_from_url(pdf_url, user_id, peer_id)
                    continue

                if not text:
                    continue

                lower = text.lower()

                if lower.startswith("/персонаж") or lower.startswith("!персонаж"):
                    party.register_member(peer_id, user_id)
                    handle_character_command(user_id, peer_id, text)
                    continue

                if lower.startswith(("/кошелёк", "!кошелёк", "/кошелек", "!кошелек",
                                     "/торговля", "!торговля")):
                    handle_economy_command(user_id, peer_id, text)
                    continue

                if lower.startswith(("/бросок", "!бросок")):
                    handle_roll_command(user_id, peer_id, text)
                    continue

                if lower.startswith(("/факт", "!факт")):
                    handle_fact_command(peer_id, text)
                    continue

                if not lower.startswith(("/мастер", "!мастер")):
                    continue

                party.register_member(peer_id, user_id)

                parts = text.split(" ", 1)
                if len(parts) < 2 or not parts[1].strip():
                    send_message(peer_id, "Я слушаю, искатель приключений.")
                    continue

                player_message = parts[1].strip()

                if is_new_adventure_request(player_message):
                    # Start a separate campaign while preserving old messages,
                    # old journal facts and the previous campaign in SQLite.
                    start_new_history_epoch(peer_id)
                    world.get_world_facts(peer_id)  # migrate legacy journal rows before setting the new boundary
                    world.start_new_campaign_facts(peer_id)
                    clear_pending_check(user_id, peer_id)
                    save_history(peer_id, "user", player_message)
                    try:
                        from app.realm_service import get_service
                        answer = get_service().start_new_campaign(
                            peer_id=peer_id,
                            opening_prompt=player_message,
                            party_context=party.format_party_context(peer_id),
                        )
                    except Exception as error:
                        print(f"Ошибка запуска новой кампании: {error}")
                        answer = "Не удалось запустить новую кампанию. Проверь журнал ошибок и доступность Ollama."
                    save_history(peer_id, "assistant", answer)
                    send_message(peer_id, answer)
                    continue

                save_history(peer_id, "user", player_message)

                if is_combat_action_request(player_message):
                    answer = combat_not_available_response()
                    save_history(peer_id, "assistant", answer)
                    send_message(peer_id, answer)
                    continue

                if re.search(r"\b(отдаю|плачу|заплачу|покупаю|куплю|передаю)\b", player_message, re.IGNORECASE):
                    answer = (
                        "Платёж пока не проведён: мастер не может самостоятельно менять баланс. "
                        "Запиши предложение командой /торговля предложение NPC|предмет|цена_в_зм, "
                        "затем подтверди покупку через /торговля купить ID. "
                        "Баланс проверяется и золото списывается только программно."
                    )
                    save_history(peer_id, "assistant", answer)
                    send_message(peer_id, answer)
                    continue

                try:
                    active = characters.get_active_character(user_id)

                    if active:
                        pending = detect_required_check(
                            user_id, peer_id, player_message
                        )

                        if pending:
                            skill_key, dc, character_id, reason = pending
                            save_pending_check(
                                user_id, peer_id, skill_key, dc,
                                character_id, reason
                            )

                            field_id, skill_name = SKILL_FIELDS[skill_key]
                            bonus = active["data"].get("fields", {}).get(field_id, "?")

                            send_message(
                                peer_id,
                                f"🎲 Проверка: {skill_name} "
                                f"(бонус {bonus}, КС {dc}).\n"
                                f"{reason}\n"
                                f"Брось физический d20 и отправь: /бросок 12"
                            )
                            continue

                    answer = ask_master(peer_id, user_id, player_message)
                    if not answer:
                        answer = "Мастер задумался. Попробуйте ещё раз."
                    save_history(peer_id, "assistant", answer)
                    send_message(peer_id, answer)
                except Exception as error:
                    print(f"Ошибка Ollama: {error}")
                    send_message(peer_id, "Мастер временно недоступен. Попробуйте позже.")

        except requests.RequestException as error:
            print(f"Ошибка соединения: {error}")
            time.sleep(3)


if __name__ == "__main__":
    main()
