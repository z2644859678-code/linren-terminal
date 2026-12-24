import importlib.util
import unittest
from pathlib import Path


AGENT_PATH = (
    Path(__file__).resolve().parents[1]
    / "app/src/main/assets/linren/agent/linren-agent.py"
)
SPEC = importlib.util.spec_from_file_location("linren_agent", AGENT_PATH)
AGENT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AGENT)


class FrontendTokenInjectionTests(unittest.TestCase):
    def setUp(self):
        self.previous_token = AGENT.TOKEN
        AGENT.TOKEN = "test-runtime-token"
        self.page = b'<script src="js/husk-bridge.js"></script>'

    def tearDown(self):
        AGENT.TOKEN = self.previous_token

    def test_anonymous_request_does_not_receive_token(self):
        self.assertEqual(AGENT.inject_frontend_token(self.page, ""), self.page)

    def test_wrong_token_does_not_receive_token(self):
        self.assertEqual(AGENT.inject_frontend_token(self.page, "wrong"), self.page)

    def test_authenticated_host_request_receives_token(self):
        result = AGENT.inject_frontend_token(self.page, "test-runtime-token")
        self.assertIn(b'window.__LINREN_TOKEN__="test-runtime-token"', result)
        self.assertIn(self.page, result)


if __name__ == "__main__":
    unittest.main()
