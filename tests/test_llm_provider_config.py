import os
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

    def test_environment_key_is_used_as_container_fallback(self):
        with patch.object(provider_config.keyring, "get_password", return_value=None), patch.dict(
            os.environ, {"ASSISTANT_LLM_API_KEY": "environment"}
        ):
            self.assertEqual(provider_config.get_provider_api_key("openai"), "environment")

    def test_provider_catalog_has_custom_endpoint(self):
        ids = {item["id"] for item in provider_config.list_provider_presets()}
        self.assertIn("custom", ids)
        self.assertIn("openrouter", ids)
        self.assertIn("gemini", ids)


if __name__ == "__main__":
    unittest.main()
