"""Tiny in-process guard against duplicate Discord message-event handling."""

from __future__ import annotations


def claim_message_once(
    message_id: int,
    seen_message_ids: dict[int, None],
    *,
    max_entries: int = 4096,
) -> bool:
    """Return True once per message ID, retaining only a bounded recent history."""
    if message_id in seen_message_ids:
        return False
    seen_message_ids[message_id] = None
    if len(seen_message_ids) > max_entries:
        oldest_message_id = next(iter(seen_message_ids))
        seen_message_ids.pop(oldest_message_id, None)
    return True
