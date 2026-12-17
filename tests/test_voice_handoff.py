import unittest
from agent.voice_handoff import handoff_fields, record_attempt


class HandoffTests(unittest.TestCase):
    def test_distinct_completed_attempts_only(self):
        data = {}
        mismatch = dict(http_status=200, enrolled=True, matched=False, reason="below_threshold")
        for reason in ("not_speech", "voice_verification_unavailable", "repeated_audio", "audio_too_short"):
            record_attempt(data, reason.encode(), dict(mismatch, reason=reason), False)
        for _ in range(2):
            record_attempt(data, b"one", mismatch, False)
        self.assertEqual(handoff_fields(data), {})
        record_attempt(data, b"two", mismatch, False)
        self.assertEqual(handoff_fields(data), {"voice_review": {"mismatches": 2, "later_match": False}})
        record_attempt(data, b"three", dict(mismatch, matched=True, reason=""), True)
        self.assertEqual(handoff_fields(data), {"voice_review": {"mismatches": 2, "later_match": True}})
        self.assertEqual(handoff_fields({}), {})


class OperatorFlow(unittest.IsolatedAsyncioTestCase):
    async def test_denied_details_then_sandbox_transfer(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from agent import salon_agent, stanbic_voice

        data = dict(business_id="demo", agent_config_id="test", session_tracker_id="call",
                    end_user_id="tester@example.invalid", enabled_tool_names=["transfer_to_aicc"])
        ctx = SimpleNamespace(session=SimpleNamespace(userdata=data))
        tap = SimpleNamespace(wav_bytes=lambda _: b"one")
        failure = dict(http_status=200, enrolled=True, matched=False, score=0.2, reason="below_threshold")
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "demo", "STANBIC_VOICE_AGENT_IDS": "test"}), \
             patch.object(stanbic_voice, "_tap", return_value=tap), \
             patch.object(stanbic_voice, "_sidecar_verify", AsyncMock(return_value=failure)), \
             patch.object(salon_agent, "conversation_service_enabled", return_value=True), \
             patch.object(salon_agent, "transfer_to_aicc_api", AsyncMock(side_effect=[{"status":"failed"}, {"status":"success"}])), \
             patch.object(salon_agent, "create_session_event_api", AsyncMock(return_value={"status":"success"})) as save:
            for clip in [b"one", b"two"]:
                tap.wav_bytes = lambda _, value=clip: value
                self.assertEqual((await stanbic_voice.get_account_details._func(ctx))["status"], "blocked")
            transfer = salon_agent.SalonAgent.transfer_to_aicc._func
            await transfer(None, ctx)
            save.assert_not_awaited()
            await transfer(None, ctx)
            event = save.await_args.kwargs
            self.assertEqual(event["session_id"], "call")
            self.assertEqual(event["event_type"], "aicc_handoff")
            self.assertEqual(event["payload"]["voice_review"], {"mismatches": 2, "later_match": False})
