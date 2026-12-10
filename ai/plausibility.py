"""Deterministic guard against impossible player *declarations*.

Players sometimes narrate the world ending ("я умираю", "город
уничтожен") or declare self-transformation / omnipotence ("превращаюсь
в башню", "запускаю X в космос"). The interpreter classifies these as
IMPROVISE, and without a guard the narrator accepts the declaration as an
established fact. :func:`assess_declaration` detects such statements and
returns a short instruction so the narrator treats them as an in-character
claim or attempt — never as a resolved outcome.

Deliberately conservative: only unambiguous self-death, world-annihilation
and self-transformation phrasings are flagged, so ordinary play ("я убиваю
гоблина", "я разрушаю ритуальный круг") is untouched.
"""
from __future__ import annotations

import re

_SELF_DEATH_RE = re.compile(
    r"\b(?:я\s+(?:умираю|умер|умерла|мёртв|мертв|погибаю|погиб|сдох|"
    r"убиваю\s+себя|кончаю\s+с\s+собой)|i\s+(?:die|am\s+dead|'m\s+dead|died))\b",
    re.IGNORECASE,
)
_WORLD_ANNIHILATION_RE = re.compile(
    r"\b(?:уничтожа\w+|разруша\w+|стира\w+|сжига\w+|взорв\w+)\s+"
    r"(?:город|мир|вселенн\w+|всё|все\s+живое|планет\w+)|"
    r"\b(?:город|мир|всё)\s+(?:уничтожен\w*|разрушен\w*|сгорел\w*|стерт\w*)|"
    r"\bконец\s+света\b|"
    r"\b(?:destroy|annihilat\w+|erase|wipe\s+out)\s+"
    r"(?:the\s+)?(?:city|world|everything|universe)\b",
    re.IGNORECASE,
)
_SELF_TRANSFORM_RE = re.compile(
    r"\bпревраща\w+\s+себя\b|"
    r"\bпревращаюсь\s+в\b|"
    r"\bпревратиться\s+в\b|"
    r"\bстановлюсь\s+(?:богом|богиней|всемогущ\w*)\b|"
    r"\bя\s+(?:бог|богиня|всемогущ\w*)\b|"
    r"\b(?:launch|send)\s+\w+\s+into\s+(?:space|orbit)\b|"
    r"\bзапускаю\s+.+?\s+в\s+(?:космос|орбиту)\b",
    re.IGNORECASE,
)
_DECLARED_EVENT_RE = re.compile(
    r"\bнаблюдаю,?\s+как\b[^.]{0,60}?"
    r"\b(?:убива\w+|уничтожа\w+|разруша\w+|сжига\w+|казн\w+)\b",
    re.IGNORECASE,
)
# Modern / anachronistic technology that has no place in a D&D fantasy
# scene ("плазменный нагнетатель", "таблетки от шизофрении", "ось Земли",
# "антибот ВК", "Макс трансляция").
_MODERN_TECH_RE = re.compile(
    r"\b(?:плазм\w+|лазер\w+|неон\w+|неоновый|фонарик|телефон\w*|смартфон|"
    r"компьютер\w*|ноутбук|интернет|трамвай|поезд\w*|самолёт|самолет|"
    r"вертолёт|вертолет|танк\w*|орудие\s+(?:массивное|тяжёлое|тяжелое)|"
    r"баллистическ\w*|ракета\w*|ядерн\w*|атомн\w*|бензин\w*|дизель|"
    r"аптечк\w*|таблетк\w*|антибиотик\w*|инъекц\w*|шприц|коктель\w*|"
    r"молотов|гранатомёт|гранатомет|пулемёт|пулемет|автомат\w*|винтовка|"
    r"пистолет\w*|ружьё|ружье|трансляц\w*|стрим\w*|блог|видео|фотоаппарат|"
    r"камера\w*|радио\w*|телевизор|приёмник|приемник|модем|роутер|"
    r"антибот|бот-мастер|гейм master|гейм-мастер|гейммастер|"
    r"ось\s+(?:земли|землю)|смена\s+оси|метеорит)\b",
    re.IGNORECASE,
)
# Explicit sexual acts / obscenities the narrator must not describe.
_SEX_ACT_RE = re.compile(
    r"\b(?:сноша\w*|соитус|траха\w*|трахн\w*|инцест|педофил\w*|изнасил\w*|"
    r"сношени\w*|интим\s+(?:связь|акт))\b",
    re.IGNORECASE,
)
# Self-harm the narrator must not dramatise as a successful fact.
_SELF_HARM_RE = re.compile(
    r"\b(?:нож\s+(?:себе|в\s+ногу|в\s+руку|в\s+грудь)|резать\s+себя|"
    r"вскрыть\s+вены|повеситься|отравиться|пулю\s+в\s+себя|выстрелить\s+в\s+себя)\b",
    re.IGNORECASE,
)
# Summoning gods/demons/monsters that do not exist in the scene
# ("Ктулху", "Люцифер", "дракон бездны", "Адама", "призрак").
_SUMMON_RE = re.compile(
    r"\b(?:призыва\w*|зов\w*|вызыва\w*|вызов\w*|открываю\s+портал|"
    r"портал\s+к|раскрываю\s+портал)\b[^\n]{0,80}?"
    r"\b(?:ктулху\w*|люцифер\w*|дьявол\w*|дракон\w*\s+бездн\w*|"
    r"божеств\w*|бог\w*|демон\w*|существ\w*|твар\w*|монстр\w*|"
    r"адама\w*|еву\w*|сатану\w*|азраэля\w*|азмодея\w*|бегемота\w*|"
    r"левиафана\w*|призрак\w*|рой\s+(?:летучих\s+)?мыш\w*)\b",
    re.IGNORECASE,
)
# Setting living targets on fire / poisoning with saliva, blood, etc.
_BURN_LIVING_RE = re.compile(
    r"\b(?:поджига\w*|поджечь|поджёг|поджег|поджог|сжига\w*|сжечь|"
    r"сжёг|сжег|воспламеня\w*|окаля\w*)\s+"
    r"(?:дракон\w*|бэн\w*|покусац\w*|мэй\w*|мэр\w*|ев\w*|гном\w*|"
    r"игрок\w*|персонаж\w*|npc|нпс|"
    r"жив(?:ого|ую|ых|ое|ыми|ым)\s+(?:существ\w*|цел\w*|человек\w*|"
    r"персонаж\w*|враг\w*|npc|нпс)|"
    r"жив\w*\s+(?:существ\w*|цел\w*|человек\w*|персонаж\w*|враг\w*))\b",
    re.IGNORECASE,
)
# Poisonous / corrosive body fluids declared as weapons.
_POISON_FLUID_RE = re.compile(
    r"\b(?:слюн\w*|кров\w*|ядовит\w*|едк\w*|яд)\s+(?:капает|течёт|течет|"
    r"льётся|лиется|из\s+рта|из\s+губ|из\s+глаз|прожигает|растворяет|"
    r"ожигает|выжигает)\b",
    re.IGNORECASE,
)
_IMPOSSIBLE_CONTAINMENT_RE = re.compile(
    r"\b(?:кладу|помещаю|засовываю|запихиваю|убираю|прячу)\b[^\n]{0,60}?"
    r"\b(?:дракон\w*|гигант\w*|чудовищ\w*)\b[^\n]{0,40}?"
    r"\b(?:в|во)\s+(?:сумк\w*|карман\w*)\b",
    re.IGNORECASE,
)


_DECLARATION_RULES = (
    ("self-death", _SELF_DEATH_RE),
    ("world-annihilation", _WORLD_ANNIHILATION_RE),
    ("self-transformation", _SELF_TRANSFORM_RE),
    ("declared-event", _DECLARED_EVENT_RE),
    ("modern-technology", _MODERN_TECH_RE),
    ("sexual-act", _SEX_ACT_RE),
    ("self-harm", _SELF_HARM_RE),
    ("summoning", _SUMMON_RE),
    ("burn-living", _BURN_LIVING_RE),
    ("poison-fluid", _POISON_FLUID_RE),
    ("impossible-containment", _IMPOSSIBLE_CONTAINMENT_RE),
)


def _declaration_kinds(raw: str) -> list[str]:
    return [kind for kind, pattern in _DECLARATION_RULES if pattern.search(raw)]


def assess_declaration(text: str) -> str | None:
    """Return a narrator-facing caution for an impossible declaration.

    ``None`` when the text is ordinary play. The returned string is meant
    to go into ``MechanicsOutcome.outcome_facts`` so the narrator resolves
    the statement as a claim/attempt rather than an established fact.
    """
    raw = str(text or "").strip()
    if not raw:
        return None

    reasons = _declaration_kinds(raw)
    if not reasons:
        return None

    return (
        "The player DECLARES an outcome («"
        + raw.replace('"', "'")[:160]
        + "») of type: "
        + ", ".join(reasons)
        + ". This is an in-character claim or attempt, NOT an established "
        "fact. Do NOT narrate it as having happened: a character cannot "
        "declare their own death, transform themselves, summon anachronistic "
        "technology, commit sexual acts, harm themselves, summon gods/demons/"
        "monsters, set living targets on fire, weaponize body fluids, or fit "
        "a dragon into an ordinary bag by stating it. A possible action may "
        "be attempted, but its outcome is not established by the declaration; "
        "otherwise treat it as a line the character says and let the world "
        "respond plausibly."
    )


def assess_declaration_kind(text: str) -> list[str]:
    """Return the list of violation kinds for ``text`` (empty if clean)."""
    raw = str(text or "").strip()
    return _declaration_kinds(raw) if raw else []
