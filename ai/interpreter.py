"""Interpreter — converts player free text to structured InterpretedAction."""

import json
import logging
import os
import re
from pathlib import Path

from ai.client import LLMParseError, OllamaClient
from ai.language import language_instruction
from ai.models import InterpretedAction
from ai.prompt_safety import PLAYER_DATA_INSTRUCTION, delimited_player_block
from ai.scene_context import SceneContext
from engine.validators import ActionType

logger = logging.getLogger(__name__)

_SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "system_interpreter.txt").read_text()

_ACTION_TYPES_BY_KEY: dict[str, ActionType] = {
    at.value.lower(): at for at in ActionType
}

_MAX_PENDING_INTENTS = 3
_RUSSIAN_MOVE_INTENT_RE = re.compile(
    r"\b(?:иду|идем|идём|пойду|направляюсь|направляемся|двигаюсь|двигаемся|"
    r"перехожу|переходим|вхожу|входим|выхожу|выходим|спускаюсь|поднимаюсь|"
    r"возвращаюсь|следую|покидаю|вылезаю|выбираюсь|выбираю\s+(?:путь|дорогу|выход))\b",
    re.IGNORECASE,
)

# Person references that cannot be "picked up" as objects.
_LOOKS_PERSON_RE = re.compile(
    r"\b(?:человек|человека|человеку|парень|девушка|мужчина|женщина|"
    r"человеком|человеке|парня|девушке|мужчину|женщину|"
    r"того\s+кто|этого\s+кто|которого\s+зажигает|которая\s+зажигает|"
    r"кто\s+зажигает|кто\s+светит|кто\s+играет|кто\s+поёт|кто\s+поет)\b",
    re.IGNORECASE,
)


def _parse_pending_intents(raw: object) -> list[str]:
    """Ne garde que les entrées string non vides, tronque à _MAX_PENDING_INTENTS."""
    if not isinstance(raw, list):
        return []
    cleaned = [item for item in raw if isinstance(item, str) and item.strip()]
    return cleaned[:_MAX_PENDING_INTENTS]


def _lookup_action_type(raw: object) -> ActionType | None:
    """Case-insensitive ActionType lookup tolerating underscores.

    The 4b model regularly emits ``"attack"`` or ``"Cast_Spell"`` instead of
    the canonical enum values — a casing slip must not cost the player a turn.
    """
    if not isinstance(raw, str):
        return None
    return _ACTION_TYPES_BY_KEY.get(raw.strip().lower().replace("_", " "))


class Interpreter:
    """Interprets player free text as a structured game action.

    Uses the configured chat model for fast, deterministic JSON classification.
    Never decides game mechanics — only classifies player intent.
    """

    MODEL = os.getenv("REALM_INTERPRETER_MODEL") or os.getenv("OLLAMA_MODEL") or OllamaClient.DEFAULT_MODEL

    NUM_PREDICT = 4096
    """Budget for reasoning plus one structured action JSON. Reasoning
    models (stealth/*) burn the whole 2048 budget on thinking and come
    back empty (done=length), forcing slow retries; 4096 lets the JSON
    itself through on the first call in most live turns."""

    def __init__(self, client: OllamaClient) -> None:
        self._client = client

    def interpret(
        self,
        player_text: str,
        actor_name: str,
        scene_context: SceneContext,
        language: str = "ru",
    ) -> InterpretedAction:
        """Classify player text as a structured action.

        Args:
            player_text: The raw player input.
            actor_name: Name of the acting character.
            scene_context: What the actor currently perceives.
            language: ISO 639-1 language code (used for instructions only;
                the JSON output is language-agnostic).

        Returns:
            InterpretedAction with action_type, targets, and confidence.

        Raises:
            LLMParseError: When the model output cannot be turned into a
                valid action (non-JSON, non-dict payload, unknown
                action_type, unbuildable fields). Raising is deliberate —
                :func:`bot.llm_retry.retry_llm_call` only retries raised
                exceptions, and a silent fallback used to convert a 4b
                hiccup into a DEFEND that consumed the player's turn (H11).
                Le filet de sécurité vit en aval : après épuisement des
                retries, bot.pipeline.interpret.call_interpreter forge un
                IMPROVISE basse confidence soumis à confirmation du joueur.
            OllamaUnavailableError: When the Ollama server is unreachable.
        """
        # Deterministic Russian move declarations never reach the model:
        # a clear movement verb + exactly one visible exit is unambiguous,
        # and skipping the LLM avoids the empty-reasoning failures that
        # used to turn simple "я иду к старосте" moves into generic
        # "I did not understand" fallbacks.
        # Explicit meetings/invitations naming a visible NPC are TALK
        # turns even when the sentence also mentions walking somewhere
        # («мы встретились с Эддой и пошли на обход») — classifying
        # them MOVE dropped the dialogue entirely in playtests.
        meeting_target = _recover_meeting_talk(player_text, scene_context)
        if meeting_target is not None:
            logger.info(
                "INTERPRET deterministic meeting talk %r → %r (no model call)",
                player_text[:100], meeting_target,
            )
            return InterpretedAction(
                action_type=ActionType.TALK,
                actor_name=actor_name,
                target_name=meeting_target,
                raw_input=player_text,
                confidence=0.9,
            )

        recovered_move = _recover_declared_russian_move(player_text, scene_context)
        if recovered_move is not None:
            logger.info(
                "INTERPRET deterministic move %r → %r (no model call)",
                player_text[:100], recovered_move,
            )
            return InterpretedAction(
                action_type=ActionType.MOVE,
                actor_name=actor_name,
                target_name=recovered_move,
                raw_input=player_text,
                confidence=0.9,
            )

        # Narrative recall questions («расскажи, как мы встретились с
        # Гномом») are addressed to the narrator, not to an NPC: classify
        # them as QUESTION deterministically so the 4B model cannot
        # derail them into an unparseable payload (live failure
        # 2026-12-08: {"action": null} ×3 retries → "не понял намерение").
        if _is_recall_question(player_text):
            logger.info(
                "INTERPRET deterministic recall question %r (no model call)",
                player_text[:100],
            )
            return InterpretedAction(
                action_type=ActionType.QUESTION,
                actor_name=actor_name,
                talk_topic=player_text,
                raw_input=player_text,
                confidence=0.9,
            )

        user_content = self._build_user_message(
            player_text, actor_name, scene_context,
        )
        messages = [
            {
                "role": "system",
                "content": (
                    language_instruction(language)
                    + _SYSTEM_PROMPT
                    + "\n\n"
                    + PLAYER_DATA_INSTRUCTION
                ),
            },
            {"role": "user", "content": user_content},
        ]

        logger.info("INTERPRET player=%s input=%r", actor_name, player_text[:100])

        data = self._client.chat_json(
            self.MODEL, messages, temperature=0.3, num_predict=self.NUM_PREDICT,
        )
        if not isinstance(data, dict):
            raise LLMParseError(
                f"interpreter payload is {type(data).__name__}, expected JSON object",
                raw_response=str(data),
                model=self.MODEL,
                messages=messages,
            )

        raw_action = data.get("action_type")
        if raw_action is None:
            # The 4B model sometimes emits the key as just "action".
            raw_action = data.get("action")
        action_type = _lookup_action_type(raw_action)
        if action_type is None:
            raise LLMParseError(
                f"unknown action_type {raw_action!r}",
                raw_response=json.dumps(data, ensure_ascii=False),
                model=self.MODEL,
                messages=messages,
            )

        try:
            action = InterpretedAction(
                action_type=action_type,
                actor_name=actor_name,
                target_name=data.get("target_name"),
                weapon_name=data.get("weapon_name"),
                spell_name=data.get("spell_name"),
                item_name=data.get("item_name"),
                talk_topic=data.get("talk_topic"),
                search_detail=data.get("search_detail"),
                improvise_description=data.get("improvise_description"),
                pending_intents=_parse_pending_intents(data.get("pending_intents")),
                raw_input=player_text,
                confidence=float(data.get("confidence", 1.0)),
                is_lethal_intent=bool(data.get("is_lethal_intent", False)),
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise LLMParseError(
                f"cannot build InterpretedAction: {exc}",
                raw_response=json.dumps(data, ensure_ascii=False),
                model=self.MODEL,
                messages=messages,
            ) from exc

        # Russian movement declarations are common in the VK frontend. A
        # small local classifier is more reliable than asking the 4B model
        # to distinguish a declared move from a question or improvisation.
        # It only overrides the model when a clear movement verb AND exactly
        # one visible exit match are present; vague "I appear in a new room"
        # statements remain questions and never teleport the character.
        if action.action_type != ActionType.MOVE:
            recovered = _recover_declared_russian_move(player_text, scene_context)
            if recovered is not None:
                logger.info(
                    "INTERPRET Russian move intent recovered raw=%r → %r (model_action=%s)",
                    player_text, recovered, action.action_type.value,
                )
                action = action.model_copy(update={
                    "action_type": ActionType.MOVE,
                    "target_name": recovered,
                    "confidence": max(action.confidence, 0.9),
                })

        # Safety net — the 4B model sometimes classifies Move correctly but
        # drops the target_name. Recover by matching the raw input against
        # the visible exits. Falling through with target_name=None would
        # trigger an in-character refusal and leave the player stuck.
        if action.action_type == ActionType.MOVE and not action.target_name:
            recovered = _recover_move_target(player_text, scene_context)
            if recovered is not None:
                logger.info(
                    "INTERPRET move target recovered raw=%r → %r",
                    player_text, recovered,
                )
                action = action.model_copy(update={"target_name": recovered})

        # Safety net — a person cannot be "picked up" like an object. If the
        # model classified PICK UP but the target/raw text refers to a
        # person («беру того, кто зажигает окно», «беру человека»), reclassify
        # as IMPROVISE so the entity resolver does not dead-end with
        # «Не удалось однозначно определить предмет».
        if (
            action.action_type == ActionType.PICKUP
            and action.target_name
            and _LOOKS_PERSON_RE.search(str(action.target_name))
        ):
            logger.info(
                "INTERPRET pickup-of-person reclassified raw=%r → IMPROVISE",
                player_text,
            )
            action = action.model_copy(update={
                "action_type": ActionType.IMPROVISE,
                "improvise_description": player_text,
                "confidence": max(action.confidence, 0.85),
            })
            action.target_name = None

        # Also guard the raw input itself (target_name may be None when the
        # model emitted PICK_UP without resolving a target).
        if (
            action.action_type == ActionType.PICKUP
            and not action.target_name
            and _LOOKS_PERSON_RE.search(player_text)
        ):
            logger.info(
                "INTERPRET pickup-of-person(raw) reclassified raw=%r → IMPROVISE",
                player_text,
            )
            action = action.model_copy(update={
                "action_type": ActionType.IMPROVISE,
                "improvise_description": player_text,
                "confidence": max(action.confidence, 0.85),
                "target_name": None,
            })

        logger.info(
            "INTERPRET result action=%s target=%s confidence=%.2f",
            action.action_type.value, action.target_name, action.confidence,
        )
        return action

    def disambiguate_entity(
        self,
        raw_reference: str,
        candidates: list[tuple[str, list[str]]],
        language: str = "ru",
    ) -> str | None:
        """Ask the 4B model which candidate the player meant.

        Used by the entity resolver as a last-resort fallback when the
        deterministic Python matcher returns nothing. Never raises — returns
        ``None`` on any failure (LLM error, no JSON, no valid pick).

        Args:
            raw_reference: The raw player wording (e.g. "le villageois").
            candidates: List of ``(canonical_name, aliases)`` tuples.
            language: ISO 639-1 language code for the prompt.

        Returns:
            One of the canonical names from ``candidates``, or ``None``.
        """
        if not raw_reference or not candidates:
            return None

        names = {name for name, _ in candidates}
        if language == "fr":
            sys_msg = (
                "Tu aides à désambiguïser une référence libre du joueur "
                "vers une entité existante. Réponds UNIQUEMENT en JSON."
            )
            cand_lines = "\n".join(
                f'- "{name}" (alias: {", ".join(aliases) if aliases else "aucun"})'
                for name, aliases in candidates
            )
            user_msg = (
                f'Le joueur a fait référence à "{raw_reference}". '
                f"Voici les entités disponibles dans la scène :\n"
                f"{cand_lines}\n\n"
                f'À laquelle de ces entités fait référence "{raw_reference}" ? '
                f"Retourne UNIQUEMENT le nom EXACT d'une de ces entités, "
                f'ou null si aucune ne correspond.\n\n'
                'Réponse JSON: {"match": "..." ou null}'
            )
        else:
            sys_msg = (
                "Help disambiguate a player's free-text reference to an "
                "in-scene entity. Reply ONLY in JSON."
            )
            cand_lines = "\n".join(
                f'- "{name}" (aliases: {", ".join(aliases) if aliases else "none"})'
                for name, aliases in candidates
            )
            user_msg = (
                f'The player referred to "{raw_reference}". '
                f"Available entities in the scene:\n{cand_lines}\n\n"
                f'Which of these does "{raw_reference}" refer to? '
                f"Return the EXACT name of one of these entities, "
                f'or null if none match.\n\n'
                'JSON response: {"match": "..." or null}'
            )

        messages = [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": user_msg},
        ]
        try:
            data = self._client.chat_json(
                self.MODEL, messages, temperature=0.1, num_predict=64,
            )
        except Exception:  # noqa: BLE001 — must never break gameplay
            logger.warning("disambiguate_entity: LLM call failed", exc_info=True)
            return None

        match = data.get("match") if isinstance(data, dict) else None
        if not isinstance(match, str):
            return None
        if match in names:
            logger.info(
                "DISAMBIGUATE raw=%r → %r", raw_reference, match,
            )
            return match
        # Loose match: tolerate trivial wrapping like quoting/case.
        for name in names:
            if name.lower() == match.lower():
                return name
        return None

    def _build_user_message(
        self,
        player_text: str,
        actor_name: str,
        scene_context: SceneContext,
    ) -> str:
        """Build the user message for the LLM prompt."""
        lines: list[str] = ["## Scene context"]
        lines.append(f"Location: {scene_context.location_name or '(unknown)'}")
        if scene_context.location_description:
            lines.append(f"Description: {scene_context.location_description}")
        lines.append(
            "In combat: " + ("yes" if scene_context.in_combat else "no"),
        )
        if scene_context.in_combat and scene_context.combat_summary:
            lines.append(f"Combat: {scene_context.combat_summary}")
        if scene_context.enemies_visible:
            lines.append(
                "Enemies visible: " + ", ".join(scene_context.enemies_visible),
            )
        if scene_context.visible_npcs:
            lines.append("NPCs present: " + ", ".join(scene_context.visible_npcs))
        if scene_context.visible_exits:
            lines.append("Exits: " + ", ".join(scene_context.visible_exits))
        if scene_context.visible_objects:
            lines.append("Objects: " + ", ".join(scene_context.visible_objects))
        if scene_context.visible_interactables:
            lines.append(
                "Interactive objects and current state: "
                + "; ".join(scene_context.visible_interactables)
            )
        if scene_context.blocked_exits:
            lines.append(
                "Blocked exits (must be opened/unlocked before moving): "
                + "; ".join(scene_context.blocked_exits)
            )

        if scene_context.recent_history:
            lines.append("")
            lines.append("## Recent conversation history (continuity only)")
            lines.append(
                "These are already-played messages, NOT a description of the current room. "
                "Use them only to understand pronouns and references such as 'that', 'again' "
                "or 'did I succeed?'. The current location, visible NPCs, exits, objects and "
                "combat fields above are authoritative. Never treat a past NPC, item, room, "
                "enemy or combat event as currently present unless it is listed in the scene above."
            )
            lines.append(scene_context.recent_history[-6000:])

        lines.append("")
        lines.append("## Actor")
        lines.append(f"Character name: {actor_name}")
        lines.append("")
        lines.append("## Player input")
        lines.append(delimited_player_block(player_text))

        return "\n".join(lines)


_RU_WORD_ENDINGS = (
    "ого", "его", "ому", "ему", "ыми", "ими", "ым", "ом", "ах", "ях", "ам", "ям",
    "ую", "юю", "ец", "ок", "а", "я", "у", "ю", "е", "и", "о", "й", "ь",
)


def _ru_word_stem(word: str) -> str:
    """Crude Russian stem: strip one common case ending (len >= 3 kept)."""
    cleaned = word.casefold().strip(".,!?…:;«»\"'")
    for suffix in _RU_WORD_ENDINGS:
        if len(cleaned) > len(suffix) + 2 and cleaned.endswith(suffix):
            return cleaned[: -len(suffix)]
    return cleaned


def _ru_phrase_exit_matches(phrase: str, exits: list[str]) -> list[str]:
    """Match a destination phrase against exits by Russian word stems.

    "я иду к старосте" → exit "Староста"; "иду к травнице Эдде" → "Травница".
    The generic matcher compares whole phrases, which fails on Russian
    case inflections (старосте ≠ староста), so match word-by-word stems.

    Scoring instead of any-hit: exact stem equality scores 2, a prefix
    (inflection) match 1, a high fuzzy match 0.5. Only exits tied at
    the best score are returned, so «старый замок» prefers «Старый
    замок» (2 stems) over «Лес Старых Корней» (1 fuzzy stem) instead
    of being declared ambiguous and left to the LLM.
    """
    import difflib

    phrase_stems = {_ru_word_stem(w) for w in (phrase or "").split() if len(w.strip()) > 1}
    filler = {"туда", "обратно", "домой", "деревню", "город", "село", "место"}
    phrase_stems -= filler
    if not phrase_stems:
        return []
    scored: list[tuple[float, str]] = []
    for exit_name in exits:
        exit_stems = {_ru_word_stem(w) for w in exit_name.split() if len(w.strip()) > 1}
        score = 0.0
        for stem in phrase_stems:
            best = 0.0
            for exit_stem in exit_stems:
                if stem == exit_stem:
                    best = max(best, 2.0)
                elif len(stem) >= 3 and len(exit_stem) >= 3 and (
                    exit_stem.startswith(stem) or stem.startswith(exit_stem)
                ):
                    best = max(best, 1.0)
                elif (
                    len(stem) >= 4 and len(exit_stem) >= 4
                    and difflib.SequenceMatcher(None, stem, exit_stem).ratio() >= 0.85
                ):
                    best = max(best, 0.5)
            score += best
        if score > 0:
            scored.append((score, exit_name))
    if not scored:
        return []
    best_score = max(score for score, _name in scored)
    return [name for score, name in scored if score == best_score]


_RU_MOVE_PHRASE_RE = re.compile(
    r"\b(?:иду|идем|идём|пойду|направляюсь|направляемся|двигаюсь|двигаемся|"
    r"перехожу|переходим|возвращаюсь|возвращаемся|следую|иду\s+обратно|идем\s+обратно)\b"
    r"\s*(?:обратно\s+)?(?:к|в|на|во|ко)?\s*(.+)$",
    re.IGNORECASE,
)


_MEETING_NAME_RE = re.compile(
    r"\b(?:мы\s+)?(?:встретил\w*|встречаем\w*|встретимся|встретим\w*|"
    r"иду\s+на\s+встречу|иду\s+встречать|давай\s+встретимся|"
    r"приш\w+\s+на\s+встречу|на\s+встрече)\s+с\s+"
    r"([а-яёa-z][а-яёa-z\- ]{0,30}?)(?=\s+(?:у|на|в|и|потом|чтобы|после)\b|[.!?,;]|$)",
    re.IGNORECASE,
)
_INVITE_NAME_RE = re.compile(
    r"\bприглашаю\s+([а-яёa-z][а-яёa-z\- ]{0,30}?)\s+"
    r"(?:на\s+свидание|на\s+прогулку|на\s+обход|купаться|искупаться|"
    r"танцевать|поужинать|прогуляться)",
    re.IGNORECASE,
)


def _recover_meeting_talk(
    player_text: str, scene_context: SceneContext,
) -> str | None:
    """Canonical visible NPC for an explicit meeting/invitation line.

    «Мы встретились с Эддой у стены», «иду на встречу с капитаном»,
    «приглашаю Эдду на свидание» are TALK turns, not movement: without
    this the interpreter often classified them MOVE (losing the
    dialogue) or low-confidence IMPROVISE («не понял намерение»).
    """
    text = (player_text or "").strip()
    visible = list(getattr(scene_context, "visible_npcs", []) or [])
    if not text or not visible:
        return None
    lowered = text.casefold().replace("ё", "е")
    captured: str | None = None
    match = _MEETING_NAME_RE.search(lowered) or _INVITE_NAME_RE.search(lowered)
    if match:
        captured = match.group(1).strip()
    elif re.search(r"\bдавай\s+встретимся\b", lowered) and len(visible) == 1:
        return visible[0]
    elif re.search(r"\bна\s+встреч\w*\b", lowered):
        # «Эдда, я пришёл на встречу» — the name precedes the meeting verb.
        text_words = re.findall(r"[a-zа-яё]+", lowered)
        for npc_name in visible:
            name_stems = {
                _ru_word_stem(w) for w in npc_name.split() if len(w.strip()) > 1
            }
            text_stems = {_ru_word_stem(w) for w in text_words if len(w.strip()) > 1}
            if _meeting_stems_match(text_stems, name_stems):
                return npc_name
        return None
    if not captured:
        return None
    captured_stems = {
        _ru_word_stem(w) for w in captured.split() if len(w.strip()) > 1
    }
    for npc_name in visible:
        name_stems = {
            _ru_word_stem(w) for w in npc_name.split() if len(w.strip()) > 1
        }
        if _meeting_stems_match(captured_stems, name_stems):
            return npc_name
        folded = npc_name.casefold().replace("ё", "е")
        if folded in captured or captured in folded:
            return npc_name
    return None


def _meeting_stems_match(captured_stems: set[str], name_stems: set[str]) -> bool:
    """Stem equality or a ≥3-char prefix (Эддой/Эдда → эддо/эдд)."""
    for captured_stem in captured_stems:
        for name_stem in name_stems:
            if captured_stem == name_stem:
                return True
            if len(captured_stem) >= 3 and len(name_stem) >= 3 and (
                captured_stem.startswith(name_stem)
                or name_stem.startswith(captured_stem)
            ):
                return True
    return False


def _is_recall_question(player_text: str) -> bool:
    """True for narrator-addressed recall questions about past events.

    «Расскажи, как мы встретились с Гномом», «помнишь, как мы выбрались
    из шахты?» — QUESTION (answered from campaign memory in the scene
    context), not an action. Questions explicitly addressed to an NPC
    («я спрашиваю у Эдды, что случилось…») stay Talk and are excluded.
    Questions about the immediate surroundings («где я нахожусь») are
    handled by the VK orientation shortcut before the pipeline.
    """
    text = (player_text or "").strip()
    if not text:
        return False
    lowered = text.casefold().replace("ё", "е")
    if re.search(r"\b(?:спрашиваю|говорю|обращаюсь|спроси)\b.{0,40}\b(?:у|к)\b", lowered):
        return False
    if re.match(r"(?:расскажи|вспомни|помнишь|напомни)\b", lowered):
        return bool(re.search(r"\b(?:как|что|кто|когда|где|мы|ты|он|она)\b", lowered))
    return bool(
        re.search(
            r"\bкак мы\b.{0,40}\b(?:встрет|познаком|оказал|выбрал|спасал|убежал|побежал|пришли|добрал)",
            lowered,
        )
    )


def _recover_declared_russian_move(
    player_text: str, scene_context: SceneContext,
) -> str | None:
    """Return a unique visible destination for an explicit Russian move.

    This deliberately does not infer movement from a location question or
    from vague wording such as "I find myself in a new room".
    """
    text = (player_text or "").strip()
    exits = list(getattr(scene_context, "visible_exits", []) or [])
    if not text or not exits or not _RUSSIAN_MOVE_INTENT_RE.search(text):
        return None

    phrase_match = _RU_MOVE_PHRASE_RE.search(text)
    if phrase_match is not None:
        phrase_matches = _ru_phrase_exit_matches(phrase_match.group(1), exits)
        if len(phrase_matches) == 1:
            return phrase_matches[0]

    from ai.entity_resolver import _match_candidates_v2

    matches = _match_candidates_v2(text, exits)
    if len(matches) == 1:
        return matches[0]
    # A bare "I climb out / get out" can safely use the sole visible exit;
    # with multiple exits we require the player to name the intended route.
    if not matches and len(exits) == 1 and re.search(
        r"\b(?:вылезаю|выбираюсь|выхожу|покидаю)\b", text, re.IGNORECASE,
    ):
        return exits[0]
    return None


def _recover_move_target(
    player_text: str, scene_context: SceneContext,
) -> str | None:
    """Recover a Move destination when the LLM returned action=Move but
    target_name=None.

    Matches the raw player text against ``scene_context.visible_exits`` with
    the same alias-aware matcher used by the entity resolver, so this works
    even if the player said "dehors" while the canonical exit is
    "L'extérieur des remparts…". Returns the canonical exit name on a
    unique match, otherwise returns the raw player text so the downstream
    resolver can produce its normal ambiguity / unknown flow.
    """
    if not scene_context.visible_exits:
        return None

    # Lazy import to avoid a circular dependency with entity_resolver.
    from ai.entity_resolver import _match_candidates_v2

    text = (player_text or "").strip()
    if not text:
        return None

    matches = _match_candidates_v2(text, list(scene_context.visible_exits))
    if len(matches) == 1:
        return matches[0]
    # Multi-match or no match — let the downstream resolver handle it with
    # a proper disambiguation or unknown-entity flow. We only return the
    # raw text so MOVE gets a chance at the entity resolver instead of
    # short-circuiting as an unknown entity with an empty target.
    return text
