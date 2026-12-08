"""Deterministic Russian skill-check inference for the VK D&D bot.

This module only detects actions that commonly require an ability/skill check.
It never rolls dice and never decides success: the VK handler asks the player
for a physical d20 and resolves the result from the selected character sheet.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from engine.skill_check import (
    DC_TIERS,
    EASY_DC,
    HARD_DC,
    MODERATE_DC,
    STANDARD_DC,
    VERY_EASY_DC,
    VERY_HARD_DC,
)


@dataclass(frozen=True)
class SkillCheck:
    skill_key: str
    dc: int
    reason: str


# Order matters: specific searches and qualified checks must be matched before
# broad sensory or physical verbs.
_RULES = (
    (
        "расследование",
        (
            r"\b(?:обыскива\w*|ищ\w*|отыскива\w*|проверя\w*|исследу\w*|изуча\w*|осматрива\w*)"
            r".{0,55}\b(?:тайник\w*|потай\w*|ловуш\w*|улики\w*|механизм\w*|"
            r"секретн\w*|скрыт\w*|фальшив\w*|подделк\w*)\b",
            r"\b(?:ищ\w*|проверя\w*|обнаружива\w*)\b.{0,30}\b(?:ловуш\w*|тайник\w*|улики\w*)\b",
            r"\b(?:изучаю|расшифровываю|разбираю)\b.{0,35}\b(?:письмен\w*|надпис\w*|чертеж\w*|схем\w*|механизм\w*)\b",
        ),
        "Методичный поиск скрытых деталей, ловушек или улик",
    ),
    (
        "ловкость рук",
        (
            r"\b(?:краду|ворую|вытаскиваю|вынимаю|подменяю|срезаю|прячу|перекладываю)\b"
            r".{0,35}\b(?:карман\w*|кошел[её]к\w*|сумк\w*|предмет\w*|вещ\w*)\b",
            r"\b(?:карманн\w*|ловк\w* рук|незаметно забираю|незаметно кладу)\w*\b",
            r"\b(?:снимаю|достаю|кладу)\b.{0,25}\b(?:незаметно|исподтишка|тихо)\b",
            r"\b(?:вскрыва\w*|взламыва\w*|взлома\w*)\b.{0,30}\b(?:зам\w*|отмычк\w*)\b",
            r"\bотмычк\w*\b.{0,25}\b(?:зам\w*|двер\w*)\b",
            r"\b(?:подбира\w*|подобрать)\s+(?:ключ|отмычк\w*)\b",
        ),
        "Попытка незаметно манипулировать предметами",
    ),
    (
        "скрытность",
        (
            r"\b(?:крадусь|красться|прячусь|скрываюсь|подкрадываюсь|пробираюсь|"
            r"маскируюсь|таюсь|затаиваюсь)\b",
            r"\b(?:двигаюсь|иду|передвигаюсь|подхожу|прохожу)\b.{0,30}\b"
            r"(?:бесшумно|незаметно|тихо|крадучись|скрытно)\b",
            r"\b(?:стараюсь|пытаюсь)\b.{0,25}\b(?:остаться|быть)\b.{0,18}\b"
            r"(?:незамеченн\w*|незаметн\w*|тих\w*)\b",
        ),
        "Попытка остаться незамеченным",
    ),
    (
        "акробатика",
        (
            r"\b(?:балансирую|удержива\w* равновесие|делаю кувырок|кувыркаюсь|"
            r"прохожу по канату|прохожу по узкому карнизу|делаю сальто|"
            r"переворачиваюсь в воздухе|смягчаю падение)\b",
            r"\b(?:акробатическ\w*|сложн\w* трюк\w*|узк\w* опор\w*)\b",
        ),
        "Проверка ловкости, равновесия или акробатического манёвра",
    ),
    (
        "атлетика",
        (
            r"\b(?:перепрыгиваю|взбираюсь|карабкаюсь|перелезаю|поднимаю тяжесть|"
            r"толкаю|выталкиваю|ломаю дверь|выбиваю дверь|вырываю дверь|"
            r"взламываю дверь силой|выбиваю дверь силой|сношу дверь|"
            r"плыву против течения|удерживаю ворота|удерживаю створку)\b",
            r"\b(?:пытаюсь|стараюсь)\b.{0,25}\b(?:взломать силой|сдвинуть|поднять|"
            r"удержать|перетащить|перепрыгнуть|взобраться)\b",
        ),
        "Проверка физической силы или выносливости",
    ),
    (
        "восприятие",
        (
            r"\b(?:осматрива\w*|оглядыва\w*|вглядыва\w*|прислушива\w*|"
            r"всматрива\w*|ищу глазами|смотрю вокруг|смотрю\s*,?\s*что\s+там|"
            r"смотрю по сторонам|внимательно смотрю|замечаю детали|"
            r"осмотр\w* помещени\w*|осмотр\w* окрестност\w*|"
            r"проверяю обстановку|пытаюсь что-нибудь заметить)\b",
            r"\b(?:слушаю|вслушиваюсь|различаю звук|пытаюсь расслышать)\b",
            r"\b(?:заметить|увидеть|услышать)\b.{0,35}\b(?:издалека|в темноте|"
            r"за дверью|в толпе|сквозь туман)\b",
        ),
        "Внимательное восприятие окружающей обстановки",
    ),
    (
        "выживание",
        (
            r"\b(?:ищу|отыскиваю|выслеживаю|читаю|изучаю)\b.{0,35}\b"
            r"(?:след\w*|отпечат\w*|коле\w*|след\w* ног|след\w* копыт)\b",
            r"\b(?:ориентируюсь|прокладываю маршрут|нахожу дорогу|"
            r"определяю направление|ищу безопасный путь|развожу кост[её]р|"
            r"добываю припасы|охочусь)\b",
        ),
        "Поиск следов и ориентирование на местности",
    ),
    (
        "медицина",
        (
            r"\b(?:оказываю первую помощь|перевязываю|стабилизирую|"
            r"диагностирую ранение|лечу рану|проверяю пульс|"
            r"осматриваю рану|определяю тяжесть ранени\w*)\b",
        ),
        "Медицинская помощь или оценка состояния раненого",
    ),
    (
        "проницательность",
        (
            r"\b(?:пытаюсь понять|читаю по лицу|проверяю искренность|"
            r"чувствую ложь|определяю обман|понимаю его намерени\w*|"
            r"оцениваю намерени\w*|пытаюсь понять,? вр[её]т ли)\b",
        ),
        "Оценка намерений и искренности собеседника",
    ),
    (
        "уход за животными",
        (
            r"\b(?:успокаиваю|укрощаю|приручаю|дрессирую|"
            r"пытаюсь оседлать|усмиряю)\b.{0,30}\b"
            r"(?:животн\w*|лошад\w*|кон[яеёмь]|звер\w*|пса|собак\w*|"
            r"волк\w*|скакун\w*)\b",
        ),
        "Взаимодействие с животным",
    ),
    (
        "история",
        (
            r"\b(?:вспоминаю|пытаюсь вспомнить|узнаю|определяю)\b.{0,35}\b"
            r"(?:историческ\w*|древн\w*|герб\w*|династи\w*|событи\w*|"
            r"легенд\w*|истори\w*)\b",
            r"\b(?:знания об истории|исторические знания)\b",
        ),
        "Проверка исторических знаний",
    ),
    (
        "природа",
        (
            r"\b(?:определяю|распознаю|пытаюсь определить)\b.{0,35}\b"
            r"(?:растени\w*|гриб\w*|вид животн\w*|ядовит\w*|лекарственн\w*|"
            r"погод\w*|природн\w*)\b",
            r"\b(?:знания о природе|понимаю поведение звер\w*)\b",
        ),
        "Проверка знаний о природе",
    ),
    (
        "религия",
        (
            r"\b(?:вспоминаю|узнаю|распознаю|пытаюсь определить)\b.{0,35}\b"
            r"(?:религиоз\w*|божеств\w*|культ\w*|обряд\w*|священн\w*|"
            r"символ\w* божеств\w*)\b",
            r"\b(?:знания о культе|понимаю религиозный обряд)\b",
        ),
        "Проверка религиозных знаний",
    ),
    (
        "магия",
        (
            r"\b(?:распознаю|определяю|изучаю|анализирую|пытаюсь понять)\b.{0,35}\b"
            r"(?:заклинани\w*|магическ\w*|магическ\w* символ\w*|рун\w*|"
            r"чар\w*|магическ\w* эффект\w*|аур\w*|волшебств\w*)\b",
            r"\b(?:знания об аркан\w*|магическ\w* аномали\w*)\b",
        ),
        "Проверка знаний о магии или распознавание магического эффекта",
    ),
    (
        "выступление",
        (
            r"\b(?:выступаю перед толпой|играю на инструменте|исполняю песню|"
            r"танцую для публики|пытаюсь развлечь публику|по[её]ю перед|"
            r"читаю стихи перед публикой)\b",
        ),
        "Публичное выступление",
    ),
    (
        "запугивание",
        (
            r"\b(?:запугиваю|угрожаю|давлю угрозами|пытаюсь напугать|"
            r"угрожаю расправой|демонстрирую силу|пытаюсь запугать|стараюсь запугать)\b",
        ),
        "Попытка запугать собеседника",
    ),
    (
        "обман",
        (
            r"\b(?:лгу|вру|обманываю|блефую|выдаю себя за|притворяюсь|"
            r"скрываю правду|ввожу в заблуждение|подделываю историю)\b",
        ),
        "Попытка ввести собеседника в заблуждение",
    ),
    (
        "убеждение",
        (
            r"\b(?:пытаюсь убедить|убеждаю|уговариваю|прошу согласиться|"
            r"пытаюсь договориться|умоляю|убеждаю его|убеждаю её|"
            r"торгуюсь|прошу пропустить|пытаюсь склонить)\b",
            r"\b(?:соблазн\w*|флирт\w*|очаровыв\w*|заигрыва\w*|кокетнича\w*)\b",
        ),
        "Попытка убедить или склонить собеседника",
    ),
)

_COMPILED = tuple(
    (
        skill,
        tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns),
        reason,
    )
    for skill, patterns, reason in _RULES
)

# Direct requests such as "кидаю на восприятие" must not be sent to the
# narrator as ordinary flavour text. The player has explicitly requested
# a named skill check, so the VK adapter can queue a physical/digital d20.
_DIRECT_CHECK_INTENT = re.compile(
    r"\b(?:кида\w*|броса\w*|бросить|бросок|кин\w*|"
    r"проверя\w*|провер\w*|прохожу)\b",
    re.IGNORECASE,
)
_DIRECT_SKILL_NAMES = {
    "атлетика": r"\bатлетик\w*\b",
    "акробатика": r"\bакробатик\w*\b",
    "ловкость рук": r"\bловкост\w*\s+рук\w*\b",
    "скрытность": r"\bскрытност\w*\b",
    "восприятие": r"\bвосприяти\w*\b",
    "выживание": r"\bвыживани\w*\b",
    "медицина": r"\bмедицин\w*\b",
    "проницательность": r"\bпроницательност\w*\b",
    "уход за животными": r"\bуход\s+за\s+животн\w*\b",
    "история": r"\bистори\w*\b",
    "природа": r"\bприрод\w*\b",
    "расследование": r"\bрасследовани\w*\b",
    "религия": r"\bрелиги\w*\b",
    "магия": r"\bмаги\w*\b",
    "выступление": r"\bвыступлени\w*\b",
    "запугивание": r"\bзапугивани\w*\b",
    "обман": r"\bобман\w*\b",
    "убеждение": r"\bубеждени\w*\b",
}

_NEGATED_ACTION = re.compile(
    r"\bне\s+(?:(?:буду|стану|хочу|собираюсь)\s+)?"
    r"(?:пытаюсь\s+(?:убедить|уговорить|обмануть|напугать|запугать|соблазнить|флиртовать)|стараюсь\s+запугать|кида\w*\s+на|броса\w*\s+на|"
    r"(?:пытаюсь\s+)?(?:осматрива\w*|оглядыва\w*|вглядыва\w*|прислушива\w*|"
    r"ищ\w*|отыскива\w*|выслежива\w*|обыскива\w*|проверя\w*|"
    r"исследу\w*|изуча\w*|крад\w*|пряч\w*|скрыва\w*|взлам\w*|вскрыв\w*|отмычк\w*|соблазн\w*|флирт\w*|"
    r"убежда\w*|уговарива\w*|угрожаю|обманыва\w*|лгу|вру))"
    r"\b",
)


# Difficulty wording -> tier of the canonical scale
# (engine.skill_check.DC_TIERS = 5/8/10/12/15/18). Checked from the
# hardest tier down, so "очень сложно" (18) beats the plain "сложно"
# (15) it contains as a substring, and trivial wording ("проще
# простого", 5) beats the "просто" easy marker (8) inside it.
_VERY_HARD_MARKERS = (
    "почти невозможно",
    "практически невозможно",
    "смертельно опасн",
    "очень сложн",
    "очень трудн",
    "очень опасн",
    "сложнейш",
    "героическ",
    "экстремальн",
    "нереальн",
)
_HARD_MARKERS = (
    "сложн",
    "трудн",
    "тяжел",
    "опасн",
    "рискованн",
)
_TRIVIAL_MARKERS = (
    "проще простого",
    "совсем просто",
    "очень просто",
    "без труда",
    "пустяк",
    "тривиальн",
)
_EASY_MARKERS = ("легко", "просто", "незаметн")
# Routine-but-not-automatic: careful/ordinary execution of a normal task.
_STANDARD_MARKERS = (
    "внимательн",
    "обычн",
    "привычн",
    "спокойн",
    "не спеша",
    "неспеш",
    "размеренн",
    "осторожн",
    "аккуратн",
)
_GUARD_MARKERS = ("стражник", "стражника", "караул", "часовые", "часового", "стража")
_CONTESTED_SKILLS = ("скрытность", "обман", "ловкость рук")
# Forcing a door is the door-bypass check (world.interactions
# DOOR_BYPASS_DC = 15); the VK tier must agree with the pipeline DC.
_FORCE_DOOR_MARKERS = ("выбива", "выбит", "лома", "слома", "снош", "взлам")


def tier_dc_for_text(text: str, skill_key: str | None = None) -> int:
    """Difficulty tier (5/8/10/12/15/18) inferred from the action wording.

    The returned DC always comes from the canonical scale
    (:data:`engine.skill_check.DC_TIERS`); only an explicit ``dc``
    passed to :func:`infer_skill_check` by the caller overrides it.

    - 18 (very hard): explicit extreme wording ("очень сложно",
      "почти невозможно"), a contested act against a guard
      (sneaking/lying/pickpocketing past a стражник), an iron door
      forced by Athletics, or a hard-marked lockpick ("сложный замок").
    - 15 (hard): plain hard wording ("сложно", "опасно"), lockpicking
      a lock and forcing a door (both match ``DOOR_BYPASS_DC``).
    - 5 (trivial) / 8 (easy): "проще простого" / "легко" wording.
    - 10 (standard): routine careful execution ("внимательно",
      "обычно", "осторожно").
    - 12 (moderate): everything else — the ordinary adventuring
      check, *not* a flat 15.
    """
    normalized = re.sub(r"\s+", " ", str(text or "").lower().replace("ё", "е"))
    has_hard_marker = any(marker in normalized for marker in _HARD_MARKERS)
    if any(marker in normalized for marker in _VERY_HARD_MARKERS):
        return VERY_HARD_DC
    if skill_key in _CONTESTED_SKILLS and any(
        marker in normalized for marker in _GUARD_MARKERS
    ):
        return VERY_HARD_DC
    if skill_key == "атлетика" and "железн" in normalized and "двер" in normalized:
        return VERY_HARD_DC
    is_lockpick = "отмычк" in normalized or (
        "замок" in normalized
        and any(marker in normalized for marker in ("вскрыв", "взлам"))
    )
    if is_lockpick:
        return VERY_HARD_DC if has_hard_marker else HARD_DC
    is_force_door = "двер" in normalized and any(
        marker in normalized for marker in _FORCE_DOOR_MARKERS
    )
    if is_force_door:
        return HARD_DC
    if has_hard_marker:
        return HARD_DC
    if any(marker in normalized for marker in _TRIVIAL_MARKERS):
        return VERY_EASY_DC
    if any(marker in normalized for marker in _EASY_MARKERS):
        return EASY_DC
    if any(marker in normalized for marker in _STANDARD_MARKERS):
        return STANDARD_DC
    return MODERATE_DC


def infer_skill_check(text: str, dc: int | None = None) -> SkillCheck | None:
    """Return a likely physical skill check, or None for ordinary actions.

    This is deliberately deterministic: a model cannot silently turn a
    meaningful skill action into an automatic success. Negated actions and
    routine actions do not request dice.

    ``dc=None`` (default) tiers the difficulty from the wording
    (see :func:`tier_dc_for_text`); an explicit ``dc`` always wins.
    """
    if not isinstance(text, str) or not text.strip():
        return None

    normalized = re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip()
    if _NEGATED_ACTION.search(normalized):
        return None

    def _dc_for(skill_key: str) -> int:
        return int(dc) if dc is not None else tier_dc_for_text(normalized, skill_key)

    if _DIRECT_CHECK_INTENT.search(normalized):
        for skill, pattern in _DIRECT_SKILL_NAMES.items():
            if re.search(pattern, normalized, re.IGNORECASE):
                return SkillCheck(
                    skill,
                    _dc_for(skill),
                    f"Проверка {skill} по прямому запросу игрока",
                )

    for skill, patterns, reason in _COMPILED:
        if any(pattern.search(normalized) for pattern in patterns):
            return SkillCheck(skill, _dc_for(skill), reason)
    return None
