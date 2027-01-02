import unittest

from ai_provider_policy import (
    cooldown_seconds,
    gemini_chat_models,
    order_providers,
    ready_candidates,
    trident_catalog_chat_models,
    trident_chat_models,
)


class ProviderPolicyTests(unittest.TestCase):
    def test_rate_limit_honors_retry_after_seconds(self):
        self.assertEqual(cooldown_seconds(429, "90", now=1000), 90)

    def test_rate_limit_without_header_uses_safe_default(self):
        self.assertEqual(cooldown_seconds(429, None, now=1000), 60)

    def test_rate_limit_honors_http_date_retry_after(self):
        self.assertEqual(
            cooldown_seconds(429, "Thu, 01 Jan 1970 00:18:20 GMT", now=1000),
            100,
        )

    def test_invalid_model_is_cooled_longer_than_transient_server_error(self):
        self.assertGreater(cooldown_seconds(404), cooldown_seconds(503))

    def test_ready_candidates_excludes_models_still_in_cooldown(self):
        candidates = [("Groq", "model-a"), ("OpenRouter", "openrouter/free")]
        cooldowns = {("Groq", "model-a"): 120.0}
        self.assertEqual(ready_candidates(candidates, cooldowns, now=100.0), [candidates[1]])

    def test_all_candidates_in_cooldown_returns_no_candidate(self):
        candidates = [("Groq", "model-a"), ("OpenRouter", "openrouter/free")]
        cooldowns = {candidate: 120.0 for candidate in candidates}
        self.assertEqual(ready_candidates(candidates, cooldowns, now=100.0), [])

    def test_gemini_chat_models_keep_primary_and_add_current_fallbacks(self):
        self.assertEqual(
            gemini_chat_models("gemini-3.5-flash-lite"),
            [
                "gemini-3.5-flash-lite",
                "gemini-3.8-flash",
                "gemini-helium",
                "gemini-4-neon",
                "gemini-4-carbon",
            ],
        )

    def test_gemini_chat_models_deduplicate_primary_and_ignore_blank_values(self):
        self.assertEqual(
            gemini_chat_models(" gemini-helium "),
            [
                "gemini-helium",
                "gemini-3.8-flash",
                "gemini-4-neon",
                "gemini-4-carbon",
            ],
        )


    def test_trident_models_are_restricted_to_abliterated_and_grok_catalog_entries(self):
        self.assertEqual(
            trident_chat_models(None),
            [
                "abliterated-large-flash",
                "deepseek-ai/deepseek-v4.1-flash-abliterated",
                "qwen/qwen4-35b-abliterated",
                "huihui-ai/huihui-qwen3.8-27b-abliterated",
                "grok-4.7",
                "grok-4.1-fast",
                "grok-chat-fast",
            ],
        )

    def test_trident_rejects_non_abliterated_custom_primary_model(self):
        self.assertEqual(
            trident_chat_models("DeepSeek-V4-Flash-Workspace"),
            trident_chat_models(None),
        )

    def test_trident_allows_grok_primary_and_keeps_only_approved_models(self):
        self.assertEqual(
            trident_chat_models(" grok-4.7 "),
            [
                "grok-4.7",
                "abliterated-large-flash",
                "deepseek-ai/deepseek-v4.1-flash-abliterated",
                "qwen/qwen4-35b-abliterated",
                "huihui-ai/huihui-qwen3.8-27b-abliterated",
                "grok-4.1-fast",
                "grok-chat-fast",
            ],
        )


    def test_trident_catalog_models_are_only_appended_after_preferred_models(self):
        preferred = trident_chat_models(None)
        self.assertEqual(
            trident_chat_models(
                None,
                [
                    "other-provider/model-a",
                    "abliterated-large-flash",
                    "text-embedding-004",
                    "other-provider/model-b",
                    "other-provider/model-a",
                ],
            ),
            preferred + ["other-provider/model-a", "other-provider/model-b"],
        )

    def test_trident_keeps_approved_primary_first_before_any_catalog_fallback(self):
        models = trident_chat_models(
            "grok-4.7",
            ["other-provider/model-a", "other-provider/model-b"],
        )
        self.assertEqual(models[0], "grok-4.7")
        self.assertEqual(models[-2:], ["other-provider/model-a", "other-provider/model-b"])


    def test_trident_catalog_parser_extracts_chat_ids_and_skips_embeddings(self):
        self.assertEqual(
            trident_catalog_chat_models({
                "data": [
                    {"id": "vendor/chat-a", "object": "model"},
                    {"id": "vendor/embed-v1", "object": "model"},
                    {"id": "vendor/chat-b", "type": "chat"},
                    {"id": "vendor/vector", "modality": "embedding"},
                    {"name": "missing-model-id"},
                ]
            }),
            ["vendor/chat-a", "vendor/chat-b"],
        )

    def test_trident_catalog_parser_accepts_a_models_array(self):
        self.assertEqual(
            trident_catalog_chat_models({
                "models": [{"id": "vendor/chat-c"}, {"id": "vendor/chat-c"}]
            }),
            ["vendor/chat-c"],
        )

    def test_configured_provider_preference_overrides_last_active_provider(self):
        providers = [
            {"name": "Groq"},
            {"name": "OpenRouter"},
            {"name": "Trident"},
        ]
        ordered = order_providers(
            providers,
            preferred_provider="Trident",
            active_provider="OpenRouter",
        )
        self.assertEqual(
            [provider["name"] for provider in ordered],
            ["Trident", "Groq", "OpenRouter"],
        )

    def test_unknown_configured_preference_falls_back_to_last_active_provider(self):
        providers = [{"name": "Groq"}, {"name": "OpenRouter"}, {"name": "Trident"}]
        ordered = order_providers(
            providers,
            preferred_provider="NotConfigured",
            active_provider="OpenRouter",
        )
        self.assertEqual(
            [provider["name"] for provider in ordered],
            ["OpenRouter", "Groq", "Trident"],
        )


if __name__ == "__main__":
    unittest.main()
