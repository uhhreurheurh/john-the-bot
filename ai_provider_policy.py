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

TRIDENT_CHAT_MODELS = (
    "abliterated-large-flash",
    "deepseek-ai/deepseek-v4.1-flash-abliterated",
    "qwen/qwen4-35b-abliterated",
    "huihui-ai/huihui-qwen3.8-27b-abliterated",
    "grok-4.7",
    "grok-4.1-fast",
    "grok-chat-fast",
)


def trident_chat_models(
    primary_model: str | None,
    available_models: list[str] | None = None,
) -> list[str]:
    """Prefer approved Trident models, then use other catalogued chat models as backups."""
    selected = primary_model.strip() if isinstance(primary_model, str) else ""
    if selected not in TRIDENT_CHAT_MODELS:
        selected = TRIDENT_CHAT_MODELS[0]

    preferred = [selected, *(model for model in TRIDENT_CHAT_MODELS if model != selected)]
    fallbacks: list[str] = []
    for candidate in available_models or []:
        if not isinstance(candidate, str):
            continue
        model = candidate.strip()
        normalized = model.casefold()
        if (
            not model
            or model in preferred
            or "embed" in normalized
            or model in fallbacks
        ):
            continue
        fallbacks.append(model)
    return [*preferred, *fallbacks]


def trident_catalog_chat_models(payload: object) -> list[str]:
    """Extract unique Trident chat model IDs, excluding embedding-only entries."""
    if isinstance(payload, dict):
        records = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        records = payload
    else:
        return []

    if not isinstance(records, list):
        return []

    model_ids: list[str] = []
    for record in records:
        if isinstance(record, str):
            model_id = record.strip()
            metadata = ""
        elif isinstance(record, dict):
            model_id = record.get("id") or ""
            metadata = " ".join(
                str(record.get(field, ""))
                for field in ("type", "modality", "task", "capability")
            ).casefold()
        else:
            continue

        if not isinstance(model_id, str):
            continue
        model_id = model_id.strip()
        if not model_id or "embed" in model_id.casefold() or "embed" in metadata:
            continue
        if model_id not in model_ids:
            model_ids.append(model_id)
    return model_ids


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


def order_providers(
    providers: list[dict[str, object]],
    *,
    preferred_provider: str | None = None,
    active_provider: str | None = None,
) -> list[dict[str, object]]:
    """Put an explicitly preferred configured provider first, else the last active one."""
    configured_names = {
        str(provider.get("name", "")).casefold()
        for provider in providers
    }
    preferred = preferred_provider.strip() if isinstance(preferred_provider, str) else ""
    active = active_provider.strip() if isinstance(active_provider, str) else ""
    target = preferred if preferred.casefold() in configured_names else active
    if target.casefold() not in configured_names:
        return list(providers)
    return sorted(
        providers,
        key=lambda provider: str(provider.get("name", "")).casefold() != target.casefold(),
    )
