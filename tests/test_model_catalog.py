import json
import sys
import unittest
from unittest.mock import AsyncMock, patch

from agentctl.common import UserError
from agentctl.model_catalog import model_choices
from test_agents import fake_sdk


class ModelCatalog(unittest.TestCase):
    def test_codex_only_offers_visible_choices(self):
        rows = [{"slug": "gpt-fixture", "display_name": "Fixture GPT", "visibility": "list"},
                {"slug": "hidden", "display_name": "Hidden", "visibility": "hide"}]
        with patch("agentctl.model_catalog.cli_catalog", return_value=json.dumps({"models": rows})) as command:
            choices = model_choices("codex", {"codex_bin": "/fixture/bin"})
        self.assertEqual(command.call_args.args[0], ["/fixture/bin", "debug", "models"])
        self.assertEqual(choices["models"], [{"id": "gpt-fixture", "label": "Fixture GPT"}])

    def test_sdk_lists_session_models(self):
        sdk = fake_sdk()
        sdk.ClaudeSDKClient.get_server_info = AsyncMock(return_value={"models": [{"value": "opus", "displayName": "Fixture Opus"}]})
        with patch.dict(sys.modules, {"claude_agent_sdk": sdk}):
            self.assertEqual(model_choices("claude-sdk", {})["models"], [{"id": "opus", "label": "Fixture Opus"}])
        self.assertEqual(sdk.ClaudeSDKClient.last_options.tools, [])

    def test_local_catalog_and_missing_runtime(self):
        with patch("agentctl.model_catalog.Ollama") as api:
            api.return_value.request.return_value = {"models": [{"name": "fixture:3b"}, {"name": "hosted:cloud"},
                                                               {"name": "alias", "remote_model": "remote"}]}
            for backend in ("local", "codex-local"):
                self.assertEqual(model_choices(backend, {})["models"], [{"id": "fixture:3b", "label": "fixture:3b"}])
            api.return_value.request.assert_called_with("/api/tags")
        with self.assertRaises(UserError):
            model_choices("opencode", {"opencode_bin": "/missing-fixture-binary"})
