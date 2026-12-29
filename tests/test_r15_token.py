"""R15-02：TokenCounter 统一入口单测。"""

import sys
import unittest
from pathlib import Path

AGENT_DIR = (
    Path(__file__).resolve().parents[1]
    / "app/src/main/assets/linren/agent"
)
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.context.token_counter import TokenCounter  # noqa: E402


class TokenCounterTests(unittest.TestCase):
    def test_token_counter_estimates_and_flags(self):
        counter = TokenCounter()
        good, payload, err = counter.count("你好 world")
        self.assertTrue(good)
        self.assertIsNone(err)
        self.assertFalse(payload["exact"])
        self.assertGreater(payload["tokens"], 0)
        self.assertEqual(counter.count("")[1], {"tokens": 0, "exact": False})
        messages = [
            {"role": "system", "content": "你是一个助手"},
            {"role": "user", "content": "hello world"},
        ]
        good, mp, _ = counter.count_messages(messages)
        self.assertTrue(good)
        self.assertFalse(mp["exact"])
        self.assertGreater(mp["tokens"], 5)
        self.assertFalse(counter.count_messages("oops")[0])

    def test_token_counter_injected_exact(self):
        calls = []

        def tok(text):
            calls.append(text)
            return len(text.split())

        counter = TokenCounter(tokenizer=tok)
        good, payload, _ = counter.count("a b c")
        self.assertTrue(good)
        self.assertEqual(payload, {"tokens": 3, "exact": True})
        good, mp, _ = counter.count_messages([{"role": "user", "content": "a b"}])
        self.assertTrue(good)
        self.assertTrue(mp["exact"])

    def test_token_counter_truncate_respects_budget(self):
        counter = TokenCounter()
        text = "这是一段很长的中文内容。" * 50
        out = counter.truncate(text, 40)
        self.assertLessEqual(counter.count_text(out), 40)
        self.assertTrue(out.startswith("这是一段"))
        self.assertEqual(counter.truncate("短", 40), "短")


if __name__ == "__main__":
    unittest.main()
