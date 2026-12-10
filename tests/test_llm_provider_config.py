import os
import tempfile
import unittest
from unittest.mock import patch

from core.main_engine.llm import provider_config


class ProviderConfigTests(unittest.TestCase):
    def test_api_key_is_saved_to_os_credential_store(self):
        with patch.object(provider_config.keyring, "set_password") as save:
            provider_config.save_provider_api_key("openai", "secret-value")
        save.assert_called_once_with(provider_config.KEYRING_SERVICE, "openai:default", "secret-value")

    def test_empty_api_key_is_rejected(self):
        with self.assertRaises(ValueError):
            provider_config.save_provider_api_key("openai", "   ")

    def test_keyring_value_takes_precedence_over_environment(self):
        with patch.object(provider_config.keyring, "get_password", return_value="stored"), patch.dict(
            os.environ, {"ASSISTANT_LLM_API_KEY": "environment"}
        ):
            self.assertEqual(provider_config.get_provider_api_key("openai"), "stored")


    def test_legacy_default_key_is_read_for_backward_compatibility(self):
        with patch.object(provider_config.keyring, "get_password", side_effect=[None, "legacy-secret"]):
            self.assertEqual(provider_config.get_provider_api_key("openai"), "legacy-secret")

    def test_environment_key_is_used_as_container_fallback(self):
        with patch.object(provider_config.keyring, "get_password", return_value=None), patch.dict(
            os.environ, {"ASSISTANT_LLM_API_KEY": "environment"}
        ):
            self.assertEqual(provider_config.get_provider_api_key("openai"), "environment")


    def test_named_profile_uses_separate_keyring_account(self):
        with patch.object(provider_config.keyring, "set_password") as save, patch.object(
            provider_config, "list_provider_profiles", return_value=[]
        ):
            provider_config.save_provider_profile("openai", "work", "secret", "Work account")
        self.assertEqual(save.call_args_list[0].args, (provider_config.KEYRING_SERVICE, "openai:work", "secret"))
        self.assertEqual(save.call_args_list[1].args[1], "profiles:openai")

    def test_profile_identifier_is_validated(self):
        with self.assertRaises(ValueError):
            provider_config.save_provider_profile("openai", "../bad", "secret")


    def test_routing_config_round_trips_without_credentials(self):
        routes = {"code": {"provider": "openai", "model": "gpt-test", "profile_id": "work"}}
        fallbacks = [{"role": "code", "provider": "deepseek", "model": "deepseek-chat"}]
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ, {"ASSISTANT_CONFIG_DIR": directory}
        ):
            provider_config.save_llm_routing_config(routes, fallbacks)
            self.assertEqual(
                provider_config.load_llm_routing_config(),
                {"llm_routes": routes, "llm_fallbacks": fallbacks},
            )
            saved = (provider_config.Path(directory) / "llm-routing.json").read_text(encoding="utf-8")
            self.assertNotIn("api_key", saved)

    def test_provider_catalog_has_custom_endpoint(self):
        ids = {item["id"] for item in provider_config.list_provider_presets()}
        self.assertIn("custom", ids)
        self.assertIn("openrouter", ids)
        self.assertIn("gemini", ids)


if __name__ == "__main__":
    unittest.main()
