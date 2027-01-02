"""Small, dependency-free policies for AI provider retries and cooldowns."""
from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


GEMINI_FALLBACK_MODELS = (
    "gemini-3.8-flash",
    "gemini-helium",
    "gemini-4-neon",
    "gemini-4-carbon",
)


def gemini_chat_models(primary_model: str | None) -> list[str]:
    """Keep the configured Gemini model first, then try supported chat fallbacks."""
    candidates = (primary_model, *GEMINI_FALLBACK_MODELS)
    return list(dict.fromkeys(
        model.strip()
        for model in candidates
        if isinstance(model, str) and model.strip()
    ))

TRIDENT_FALLBACK_MODELS = (
    "LongCat-2.6-Flash-Preview",
    "MiniMaxAI/MiniMax-M2.7",
    "Qwen/Qwen3-14B-AWQ",
)


def trident_chat_models(primary_model: str | None) -> list[str]:
    """Keep the configured Trident model first, then try catalog chat fallbacks."""
    candidates = (primary_model, *TRIDENT_FALLBACK_MODELS)
    return list(dict.fromkeys(
        model.strip()
        for model in candidates
        if isinstance(model, str) and model.strip()
    ))


def cooldown_seconds(
    status_code: int | None = None,
    retry_after: str | None = None,
    *,
    now: float | None = None,
) -> int:
    """Return a bounded cooldown, honoring a provider's Retry-After header."""
    if status_code == 429:
        if retry_after:
            try:
                return max(1, min(3600, int(float(retry_after))))
            except (TypeError, ValueError, OverflowError):
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    current = datetime.fromtimestamp(now, timezone.utc) if now is not None else datetime.now(timezone.utc)
                    return max(1, min(3600, int((retry_at - current).total_seconds())))
                except (TypeError, ValueError, OverflowError):
                    pass
        return 60
    if status_code in (401, 403):
        return 300
    if status_code == 404:
        return 3600
    if status_code == 400:
        return 900
    if status_code is not None and status_code >= 500:
        return 30
    return 30


def ready_candidates(candidates, cooldowns, *, now: float):
    """Return only routes whose cooldown has expired; never probe a cooling route."""
    return [candidate for candidate in candidates if cooldowns.get(candidate, 0.0) <= now]
