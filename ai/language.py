"""Language support for AI prompt injection."""

import logging

logger = logging.getLogger(__name__)

LANGUAGE_NAMES: dict[str, str] = {
    "fr": "French",
    "en": "English",
    "es": "Spanish",
    "de": "German",
    "pt": "Portuguese",
    "ru": "Russian",
}


def language_instruction(code: str) -> str:
    """Build a system prompt prefix that instructs the LLM to use a language.

    Args:
        code: ISO 639-1 language code (e.g. "ru", "en"). Unknown codes fall
            back to Russian explicitly, with a warning.

    Returns:
        Instruction string to prepend to the system prompt.
    """
    name = LANGUAGE_NAMES.get(code)
    if name is None:
        logger.warning("Unknown language code %r — falling back to Russian", code)
        name = "Russian"
    return (
        f"LANGUAGE (ABSOLUTE — overrides the language of every other "
        f"instruction, context block and example): write EVERY sentence — "
        f"narration, dialogue, descriptions, labels — in {name}. Never write "
        f"in another language and never switch languages mid-sentence. If the "
        f"surrounding context or instructions are written in another language, "
        f"you STILL answer in {name} only.\n\n"
    )
