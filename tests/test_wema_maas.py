import json
import unittest
from unittest.mock import Mock
from deployment.wema.maas import BASE, MODEL, configure, verify


class MaaSSettings(unittest.TestCase):
    def setUp(self):
        self.env = dict(AGENT_NAME="sales-girl-agent-en-wema-exact", LLM_PROVIDER="google",
                        WEMA_SPEECH_PROFILE="dual", WEMA_DEV_TRANSACTION_DEMO="1")
        self.source = dict(RVC_LAB_DEEPSEEK_BASE_URL=BASE, RVC_LAB_DEEPSEEK_API_KEY="test-only")

    def test_both_languages_and_preserve_demo(self):
        configure(self.env, self.source)
        self.assertEqual(self.env["LLM_PROVIDER"], "openai_compatible")
        self.assertEqual(self.env["QWEN_LLM_DISABLE_THINKING"], "true")
        for lang in ("DEFAULT", "EN", "FR"):
            self.assertEqual(self.env["QWEN_LLM_MODEL_" + lang], "deepseek-v4.1-flash-1214")
        self.assertEqual(self.env["WEMA_DEV_TRANSACTION_DEMO"], "1")
        self.assertEqual(self.env["WEMA_SPEECH_PROFILE"], "dual")

    def test_fail_closed(self):
        with self.assertRaises(RuntimeError):
            configure(dict(self.env, AGENT_NAME="shared"), self.source)
        for changes in (dict(RVC_LAB_DEEPSEEK_BASE_URL="https://example.invalid"),
                        dict(RVC_LAB_DEEPSEEK_API_KEY="")):
            with self.assertRaises(RuntimeError):
                configure(self.env, dict(self.source, **changes))
        self.assertEqual(self.env["LLM_PROVIDER"], "google")

    def test_probe_does_not_expose_key_in_arguments(self):
        source = json.dumps([{"Config":{"Env":[k+"="+v for k,v in self.source.items()]}}])
        run = Mock(side_effect=[source, "OK"])
        verify(self.env, run)
        self.assertNotIn("test-only", str(run.call_args.args))
        self.assertEqual(json.loads(run.call_args.kwargs["input"])["QWEN_LLM_MODEL_EN"], MODEL)
