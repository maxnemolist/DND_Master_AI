"""VK role checks for campaign management commands."""

from __future__ import annotations

import os


def configured_master_ids() -> set[int]:
    """Read trusted VK user IDs from VK_MASTER_IDS (comma/semicolon separated)."""
    raw = os.getenv("VK_MASTER_IDS", "")
    result: set[int] = set()
    for part in raw.replace(";", ",").split(","):
        value = part.strip()
        if not value:
            continue
        try:
            user_id = int(value)
        except ValueError:
            continue
        if user_id > 0:
            result.add(user_id)
    return result


def is_master(user_id: int) -> bool:
    """Return True only for IDs explicitly configured as campaign masters."""
    return int(user_id) in configured_master_ids()
