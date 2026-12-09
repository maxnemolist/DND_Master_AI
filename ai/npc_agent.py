"""NPC Agent — generates in-character dialogue and disposition signals."""

import logging
import os
import re
from pathlib import Path

from ai.client import OllamaClient
from ai.language import LANGUAGE_NAMES, language_instruction
from ai.models import NPCResponse
from ai.prompt_safety import (
    PLAYER_DATA_INSTRUCTION,
    delimited_player_block,
    sanitize_player_text,
)
from world.npc import NPC

logger = logging.getLogger(__name__)

# The player is explicitly asking the NPC for work/a task. Keep in sync
# with the quest markers used by the VK journal classifier.
_HELP_SEEKING_RE = re.compile(
    r"чем (?:я )?могу помочь|как (?:я )?могу помочь|что случилось|"
    r"что произошло|есть (?:ли )?работа|нужна (?:ли )?помощь|помоги|"
    r"how can i help|what happened|is there (?:any )?(?:work|a task|something)"
    r"|can you help|i can help|i.?ll help|i will help",
    re.IGNORECASE,
)
_TASK_MARKER_RE = re.compile(
    r"\b(?:нужн\w*|надо|сходи\w*|принес\w*|принеси|найди\w*|найдите|спаси\w*|"
    r"убей\w*|разберись\w*|помоги\w*|помощь нужна|задание|квест|"
    r"quest|must|need to|find|bring|save|kill)\b",
    re.IGNORECASE,
)

# Direct follow-up questions about a known topic («где искать корни?»).
# Unlike help-seeking, these need a concrete answer, not a new task.
_CONCRETE_QUESTION_RE = re.compile(
    r"\b(?:где|куда|кто|когда|почему|зачем|откуда)\b|"
    r"что (?:за|это|там)|\bкак (?:найти|пройти|добраться|попасть|сделать)\b|"
    r"что делать|что нужно|where|when|who|why|how (?:do i|can i|to)",
    re.IGNORECASE,
)

_SYSTEM_PROMPT = (Path(__file__).parent / "prompts" / "system_npc_agent.txt").read_text()


class NPCAgent:
    """Generates NPC dialogue and disposition signals.

    The NPC object is never mutated by this module.
    The caller is responsible for applying disposition_change to the NPC.
    """

    MODEL = os.getenv("REALM_NPC_MODEL") or os.getenv("OLLAMA_MODEL") or OllamaClient.DEFAULT_MODEL

    NUM_PREDICT = 512
    """Generation cap — 1-3 sentences of dialogue plus reveal list (M7)."""

    def __init__(self, client: OllamaClient) -> None:
        self._client = client

    def respond(
        self,
        npc: NPC,
        player_input: str,
        context_prompt: str,
        language: str = "ru",
    ) -> NPCResponse:
        """Generate an in-character response from an NPC.

        Args:
            npc: The NPC to speak as (read-only — never mutated).
            player_input: What the player said to this NPC.
            context_prompt: Assembled context from ContextAssembler.
            language: ISO 639-1 language code for narrative output.

        Returns:
            NPCResponse with dialogue, disposition_change signal, and revealed info.
            The caller must apply disposition_change to the NPC object.
        """
        user_content = self._build_user_message(npc, player_input, context_prompt)
        # Recency reminder: the NPC line is shown to the player verbatim, so a
        # drift into English is directly visible in chat (playtest 2026-12-09).
        user_content += (
            "\n\n[ЯЗЫК ОТВЕТА: "
            + LANGUAGE_NAMES.get(language, "Russian")
            + " — реплика только на этом языке.]"
        )
        # The NPC sheet — secrets included — lives in the SYSTEM message,
        # never in the same message as player-controlled text (M6).
        system_prompt = (
            language_instruction(language)
            + _SYSTEM_PROMPT
            + "\n\n"
            + PLAYER_DATA_INSTRUCTION
            + "\n\n## Your Character\n"
            + self._build_npc_sheet(npc)
        )
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ]

        data = self._client.chat_json(
            self.MODEL, messages, temperature=0.7, num_predict=self.NUM_PREDICT,
        )
        response = self._parse_response(data)

        # Help-seeking players must leave with a concrete task, not just
        # atmosphere. One corrective retry when the first answer carries
        # no task marker anywhere (small local models often drift into
        # mood-setting even with the instruction in context).
        if _HELP_SEEKING_RE.search(player_input or "") and not self._has_task(response):
            logger.info(
                "NPC %s gave no concrete task to a help-seeking player; retrying once",
                npc.name,
            )
            retry_messages = [
                {
                    "role": "system",
                    "content": system_prompt
                    + "\n\nIMPORTANT RETRY: your previous answer contained no concrete "
                    "task. Answer again in character, but now name ONE concrete "
                    "actionable task (who needs what, where to look/act) in your "
                    "dialogue and put that exact task sentence as the FIRST "
                    "revealed_info item.",
                },
                messages[1],
            ]
            retry_data = self._client.chat_json(
                self.MODEL, retry_messages, temperature=0.7,
                num_predict=self.NUM_PREDICT,
            )
            retry_response = self._parse_response(retry_data)
            if self._has_task(retry_response):
                response = retry_response
        elif self._is_concrete_question(player_input) and self._misses_question(response, player_input):
            # Playtest finding: a direct follow-up («где искать корни?»)
            # got pure atmosphere back, stranding the player. Retry once
            # with an explicit instruction to answer the actual question.
            logger.info(
                "NPC %s did not answer a concrete question %r; retrying once",
                npc.name, player_input[:80],
            )
            retry_messages = [
                {
                    "role": "system",
                    "content": system_prompt
                    + "\n\nIMPORTANT RETRY: your previous answer did not address "
                    "the player's question. Answer again in character and "
                    "concretely: name the specific place, person, object or "
                    "direction asked about (from your Knowledge and this "
                    "location), or honestly say in character that you do "
                    "not know and point to who/what does. Do not substitute "
                    "atmosphere or repeat your previous line.",
                },
                messages[1],
            ]
            retry_data = self._client.chat_json(
                self.MODEL, retry_messages, temperature=0.5,
                num_predict=self.NUM_PREDICT,
            )
            retry_response = self._parse_response(retry_data)
            if retry_response.dialogue.strip() and not self._misses_question(
                retry_response, player_input
            ):
                response = retry_response
        logger.info(
            "NPC name=%s input=%r disposition_change=%+d revealed=%d",
            npc.name, player_input[:80],
            response.disposition_change, len(response.revealed_info),
        )
        return response

    @staticmethod
    def _parse_response(data: dict) -> NPCResponse:
        return NPCResponse(
            dialogue=str(data.get("dialogue", "")),
            disposition_change=int(data.get("disposition_change", 0) or 0),
            revealed_info=[str(item) for item in data.get("revealed_info", []) or []],
        )

    @staticmethod
    def _has_task(response: NPCResponse) -> bool:
        haystack = " ".join([response.dialogue, *response.revealed_info])
        return bool(_TASK_MARKER_RE.search(haystack))

    @staticmethod
    def _is_concrete_question(player_input: str) -> bool:
        return bool(_CONCRETE_QUESTION_RE.search(player_input or ""))

    @staticmethod
    def _misses_question(response: NPCResponse, player_input: str) -> bool:
        """True when the reply never touches the question's topic words."""
        dialogue = (response.dialogue or "").strip()
        if not dialogue:
            return True
        if response.revealed_info:
            return False

        def stems(text: str) -> set[str]:
            return {word[:4] for word in re.findall(r"[a-zа-яё]{4,}", text.casefold())}

        return not (stems(player_input or "") & stems(dialogue))

    @staticmethod
    def _build_npc_sheet(npc: NPC) -> str:
        """Format the NPC sheet (personality, secrets, knowledge)."""
        npc_sheet_lines = [
            f"Character: {npc.name}",
            f"Race: {npc.race.value}",
            f"Disposition: {npc.disposition.value}",
            f"Personality: {npc.personality}",
            f"Description: {npc.description}",
            f"HP: {npc.hp}/{npc.max_hp}",
        ]
        if npc.secrets:
            npc_sheet_lines.append(
                "Secrets (do NOT volunteer; reveal only if pressed and trust is high):"
            )
            for secret in npc.secrets:
                npc_sheet_lines.append(f"  - {secret}")
        if npc.knowledge:
            npc_sheet_lines.append("Knowledge (share if asked appropriately):")
            for fact in npc.knowledge:
                npc_sheet_lines.append(f"  - {fact}")
        if (npc.goal or "").strip():
            npc_sheet_lines.append(f"Goal: {npc.goal}")
        return "\n".join(npc_sheet_lines)

    def _build_user_message(
        self, npc: NPC, player_input: str, context_prompt: str,
    ) -> str:
        """Build the user message with context, history, and player input."""
        sections = [context_prompt]

        if npc.dialogue_history:
            history_lines = ["## Conversation so far"]
            for ex in npc.dialogue_history[-5:]:
                history_lines.append(f"Player: {sanitize_player_text(ex.player_said)}")
                history_lines.append(f"You: {ex.npc_said}")
            already_revealed = [
                r for ex in npc.dialogue_history for r in ex.revealed
            ][-10:]
            if already_revealed:
                history_lines.append("")
                history_lines.append("Already revealed (do NOT repeat verbatim):")
                for r in already_revealed:
                    history_lines.append(f"  - {r}")
            sections.append("\n".join(history_lines))

        if (npc.goal or "").strip():
            sections.append(
                "## Your goal\n"
                f"You personally want: {npc.goal}\n"
                "Steer the conversation toward your goal when it is natural: "
                "mention what you need, hint at what you can offer in return, "
                "and remember what the player promised or refused."
            )

        sections.append(f"## Player says\n{delimited_player_block(player_input)}")

        if _HELP_SEEKING_RE.search(player_input or ""):
            sections.append(
                "## Task required\n"
                "The player is explicitly asking what happened / how they can help. "
                "Do NOT answer with atmosphere alone: in your dialogue name ONE "
                "concrete actionable task consistent with your Knowledge and this "
                "place (who is affected, what to find or do, where to look), and "
                "put that exact task sentence as the FIRST revealed_info item, "
                "phrased as a task (for example: «Найди ...», «Сходи ...», "
                "«Принеси ...», «Разберись, что ...»)."
            )
        elif _CONCRETE_QUESTION_RE.search(player_input or ""):
            sections.append(
                "## Answer the question concretely\n"
                "The player asks a direct question. In your dialogue address THAT "
                "question with specifics from your Knowledge and this place: "
                "name the place, person, object or direction asked about. If "
                "you genuinely do not know, say so in character and point to "
                "who or what could know — atmosphere alone is not an answer, "
                "and do not repeat a previous line verbatim."
            )
        return "\n\n".join(s for s in sections if s.strip())
