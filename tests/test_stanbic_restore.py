import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent import stanbic_voice as stanbic
from agent import voice_enroll_http


class StanbicIsolationTests(unittest.TestCase):
    def test_requires_matching_tenant_and_agent(self):
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "CC-DD"}, clear=True):
            self.assertTrue(stanbic.stanbic_voice_enabled({"business_id": "aa-bb", "agent_config_id": "ccdd"}))
            self.assertFalse(stanbic.stanbic_voice_enabled({"business_id": "other", "agent_config_id": "ccdd"}))
            self.assertFalse(stanbic.stanbic_voice_enabled({"business_id": "aabb", "agent_config_id": "other"}))
            session = {"business_id": "aabb", "agent_config_id": "ccdd"}
            self.assertTrue(stanbic.stanbic_dispatch_authorized(session, {"business_id": "aabb", "agent_id": "ccdd"}))
            self.assertFalse(stanbic.stanbic_dispatch_authorized(session, {}))
            self.assertFalse(stanbic.stanbic_dispatch_authorized(session, {"business_id": "other", "agent_id": "ccdd"}))
        with patch.dict("os.environ", {"STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True):
            self.assertFalse(stanbic.stanbic_voice_enabled({"business_id": "aabb", "agent_config_id": "ccdd"}))

    def test_demo_routes_disabled_by_default(self):
        with patch.dict("os.environ", {}, clear=True):
            paths = {route.resource.canonical for route in voice_enroll_http.create_app().router.routes()}
            self.assertNotIn("/v1/demo/accounts", paths)
        with patch.dict("os.environ", {"STANBIC_TEST_DEMO_ACCOUNTS": "true"}, clear=True):
            paths = {route.resource.canonical for route in voice_enroll_http.create_app().router.routes()}
            self.assertIn("/v1/demo/accounts", paths)


class StanbicDetailsTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_audio_and_sidecar_outage_fail_closed(self):
        userdata = {"business_id": "aabb", "agent_config_id": "ccdd", "end_user_id": "test@example.invalid"}
        ctx = SimpleNamespace(session=SimpleNamespace(userdata=userdata))
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True), patch.object(stanbic, "_demo_get", new=AsyncMock()) as get_account:
            with patch.object(stanbic, "_tap", return_value=None):
                result = await stanbic.get_account_details._func(ctx)
                self.assertEqual(result["reason"], "no_audio_tap")
            tap = SimpleNamespace(wav_bytes=lambda *_: b"synthetic")
            with patch.object(stanbic, "_tap", return_value=tap), patch.object(stanbic, "_sidecar_verify", new=AsyncMock(side_effect=ConnectionError("unavailable"))):
                result = await stanbic.get_account_details._func(ctx)
                self.assertEqual(result["status"], "failed")
            get_account.assert_not_awaited()

    async def test_failed_verification_never_reads_account(self):
        userdata = {"business_id": "aabb", "agent_config_id": "ccdd", "end_user_id": "test@example.invalid"}
        ctx = SimpleNamespace(session=SimpleNamespace(userdata=userdata))
        tap = SimpleNamespace(wav_bytes=lambda *_: b"synthetic")
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True), patch.object(stanbic, "_tap", return_value=tap), patch.object(stanbic, "_sidecar_verify", new=AsyncMock(return_value={"http_status": 200, "matched": False})), patch.object(stanbic, "_demo_get", new=AsyncMock()) as get_account:
            result = await stanbic.get_account_details._func(ctx)
            self.assertEqual(result["status"], "blocked")
            get_account.assert_not_awaited()

    async def test_recent_mismatch_blocks_weak_match(self):
        userdata = {"business_id": "aabb", "agent_config_id": "ccdd", "end_user_id": "test@example.invalid", "stanbic_voice_status": {"matched": False, "at": time.monotonic()}}
        ctx = SimpleNamespace(session=SimpleNamespace(userdata=userdata))
        tap = SimpleNamespace(wav_bytes=lambda *_: b"synthetic")
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True), patch.object(stanbic, "_tap", return_value=tap), patch.object(stanbic, "_sidecar_verify", new=AsyncMock(return_value={"http_status": 200, "matched": True, "score": 0.70})), patch.object(stanbic, "_demo_get", new=AsyncMock()) as get_account:
            result = await stanbic.get_account_details._func(ctx)
            self.assertEqual(result["status"], "blocked")
            get_account.assert_not_awaited()
