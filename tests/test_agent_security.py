import importlib.util
import unittest
from pathlib import Path
from unittest import mock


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


class UpstreamTransportTests(unittest.TestCase):
    class _Handler:
        def __init__(self, base_url, authorized=True):
            self.headers = {"X-Linren-Upstream": base_url} if base_url else {}
            self.authorized = authorized
            self.json_calls = []

        def _authorized(self):
            return self.authorized

        def _json(self, body, code=200):
            self.json_calls.append((body, code))

    def test_remote_http_upstream_is_rejected(self):
        handler = self._Handler("http://api.example/v1")

        self.assertIsNone(AGENT.Handler._proxy_base(handler))
        self.assertEqual(handler.json_calls[-1][1], 400)

    def test_https_upstream_is_allowed_and_normalized(self):
        handler = self._Handler("https://api.example/v1/chat/completions?secret=value")

        self.assertEqual(AGENT.Handler._proxy_base(handler), "https://api.example/v1")
        self.assertEqual(handler.json_calls, [])

    def test_loopback_http_upstream_is_allowed(self):
        handler = self._Handler("http://127.0.0.1:8080/v1")

        self.assertEqual(AGENT.Handler._proxy_base(handler), "http://127.0.0.1:8080/v1")
        self.assertEqual(handler.json_calls, [])

    def test_remote_http_environment_default_is_rejected(self):
        handler = self._Handler(None)

        with mock.patch.object(AGENT, "UPSTREAM", "http://api.example/v1"):
            self.assertIsNone(AGENT.Handler._proxy_base(handler))

        self.assertEqual(handler.json_calls[-1][1], 400)

    def test_https_environment_default_is_allowed(self):
        handler = self._Handler(None)

        with mock.patch.object(AGENT, "UPSTREAM", "https://api.example/v1"):
            self.assertEqual(AGENT.Handler._proxy_base(handler), "https://api.example/v1")

        self.assertEqual(handler.json_calls, [])


if __name__ == "__main__":
    unittest.main()
