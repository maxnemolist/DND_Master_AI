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
    r"сношения|интим\s+(?:связь|акт))\b",
    re.IGNORECASE,
)
# Self-harm the narrator must not dramatise as a successful fact.
_SELF_HARM_RE = re.compile(
    r"\b(?:нож\s+(?:себе|в\s+ногу|в\s+руку|в\s+грудь)|резать\s+себя|"
    r"вскрыть\s+вены|повеситься|отравиться|пулю\s+в\s+себя|выстрелить\s+в\s+себя)\b",
    re.IGNORECASE,
)


def assess_declaration(text: str) -> str | None:
    """Return a narrator-facing caution for an impossible declaration.

    ``None`` when the text is ordinary play. The returned string is meant
    to go into ``MechanicsOutcome.outcome_facts`` so the narrator resolves
    the statement as a claim/attempt rather than an established fact.
    """
    raw = str(text or "").strip()
    if not raw:
        return None

    reasons: list[str] = []
    if _SELF_DEATH_RE.search(raw):
        reasons.append("self-death")
    if _WORLD_ANNIHILATION_RE.search(raw):
        reasons.append("world-annihilation")
    if _SELF_TRANSFORM_RE.search(raw):
        reasons.append("self-transformation")
    if _DECLARED_EVENT_RE.search(raw):
        reasons.append("declared-event")
    if _MODERN_TECH_RE.search(raw):
        reasons.append("modern-technology")
    if _SEX_ACT_RE.search(raw):
        reasons.append("sexual-act")
    if _SELF_HARM_RE.search(raw):
        reasons.append("self-harm")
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
        "technology, commit sexual acts, or harm themselves by stating it. "
        "If it can be attempted at all, treat it as an attempt that may fail; "
        "otherwise treat it as a line the character says and let the world "
        "respond plausibly."
    )


def assess_declaration_kind(text: str) -> list[str]:
    """Return the list of violation kinds for ``text`` (empty if clean)."""
    raw = str(text or "").strip()
    kinds: list[str] = []
    if not raw:
        return kinds
    if _SELF_DEATH_RE.search(raw):
        kinds.append("self-death")
    if _WORLD_ANNIHILATION_RE.search(raw):
        kinds.append("world-annihilation")
    if _SELF_TRANSFORM_RE.search(raw):
        kinds.append("self-transformation")
    if _DECLARED_EVENT_RE.search(raw):
        kinds.append("declared-event")
    if _MODERN_TECH_RE.search(raw):
        kinds.append("modern-technology")
    if _SEX_ACT_RE.search(raw):
        kinds.append("sexual-act")
    if _SELF_HARM_RE.search(raw):
        kinds.append("self-harm")
    return kinds
