import unittest

from ai_provider_policy import (
    cooldown_seconds,
    gemini_chat_models,
    ready_candidates,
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


    def test_trident_chat_models_keep_primary_and_add_catalog_fallbacks(self):
        self.assertEqual(
            trident_chat_models("DeepSeek-V4-Flash-Workspace"),
            [
                "DeepSeek-V4-Flash-Workspace",
                "LongCat-2.6-Flash-Preview",
                "MiniMaxAI/MiniMax-M2.7",
                "Qwen/Qwen3-14B-AWQ",
            ],
        )

    def test_trident_chat_models_deduplicate_primary_and_ignore_blank_values(self):
        self.assertEqual(
            trident_chat_models(" MiniMaxAI/MiniMax-M2.7 "),
            [
                "MiniMaxAI/MiniMax-M2.7",
                "LongCat-2.6-Flash-Preview",
                "Qwen/Qwen3-14B-AWQ",
            ],
        )

if __name__ == "__main__":
    unittest.main()
