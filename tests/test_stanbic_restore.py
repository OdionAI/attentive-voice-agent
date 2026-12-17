import time
import unittest
import tempfile
import io
import wave
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer
from agent import stanbic_voice as stanbic
from agent import stanbic_http as voice_enroll_http


class StanbicIsolationTests(unittest.TestCase):
    def test_requires_matching_tenant_and_agent(self):
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "CC-DD"}, clear=True):
            self.assertTrue(stanbic.stanbic_voice_enabled({"business_id": "aa-bb", "agent_config_id": "ccdd"}))
            self.assertFalse(stanbic.stanbic_voice_enabled({"business_id": "other", "agent_config_id": "ccdd"}))
            self.assertFalse(stanbic.stanbic_voice_enabled({"business_id": "aabb", "agent_config_id": "other"}))
            session = {"business_id": "aabb", "agent_config_id": "ccdd", "end_user_id": "tester@example.invalid"}
            self.assertTrue(stanbic.stanbic_dispatch_authorized(session, {"business_id": "aabb", "agent_id": "ccdd", "tester_key": "tester@example.invalid"}))
            self.assertFalse(stanbic.stanbic_dispatch_authorized(session, {}))
            self.assertFalse(stanbic.stanbic_dispatch_authorized(session, {"business_id": "other", "agent_id": "ccdd"}))
            self.assertFalse(stanbic.stanbic_dispatch_authorized(session, {"business_id": "aabb", "agent_id": "ccdd", "tester_key": "other@example.invalid"}))
        with patch.dict("os.environ", {"STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True):
            self.assertFalse(stanbic.stanbic_voice_enabled({"business_id": "aabb", "agent_config_id": "ccdd"}))

    def test_demo_routes_disabled_by_default(self):
        with patch.dict("os.environ", {}, clear=True):
            with self.assertRaises(RuntimeError):
                voice_enroll_http.create_app()
        with patch.dict("os.environ", {"STANBIC_TEST_DEMO_ACCOUNTS": "true"}, clear=True):
            paths = {route.resource.canonical for route in voice_enroll_http.create_app().router.routes()}
            self.assertIn("/v1/demo/accounts", paths)


class StanbicDetailsTests(unittest.IsolatedAsyncioTestCase):
    async def test_sidecar_rejects_silence_for_enrollment(self):
        with tempfile.TemporaryDirectory() as scratch, patch.dict("os.environ", {"VOICE_AUTH_DIR": scratch, "VOICE_AUTH_EMBEDDER": "numpy", "STANBIC_TEST_DEMO_ACCOUNTS": "true"}, clear=True):
            client = TestClient(TestServer(voice_enroll_http.create_app()))
            await client.start_server()
            try:
                buf = io.BytesIO()
                with wave.open(buf, "wb") as wav:
                    wav.setnchannels(1)
                    wav.setsampwidth(2)
                    wav.setframerate(16000)
                    wav.writeframes(b"\x00\x00" * 32000)
                form = FormData()
                form.add_field("key", "test@example.invalid")
                form.add_field("audio", buf.getvalue(), filename="silence.wav", content_type="audio/wav")
                response = await client.post("/v1/voice-auth/enroll", data=form)
                self.assertEqual(response.status, 400)
                status = await client.get("/v1/voice-auth/status", params={"key": "test@example.invalid"})
                self.assertFalse((await status.json())["enrolled"])
            finally:
                await client.close()

    async def test_returning_tester_cannot_add_a_voiceprint(self):
        userdata = {"business_id": "aabb", "agent_config_id": "ccdd", "end_user_id": "test@example.invalid"}
        ctx = SimpleNamespace(session=SimpleNamespace(userdata=userdata))
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True), patch.object(stanbic, "_start_voice_monitor"), patch.object(stanbic, "_sidecar_status", new=AsyncMock(return_value={"http_status": 200, "enrolled": True})), patch.object(stanbic, "_sidecar_enroll", new=AsyncMock()) as enroll:
            await stanbic.check_voice_enrollment._func(ctx)
            result = await stanbic.capture_voice_sample._func(ctx)
            self.assertEqual(result["reason"], "enrollment_not_authorized")
            enroll.assert_not_awaited()

    async def test_status_outage_does_not_authorize_enrollment(self):
        userdata = {"business_id": "aabb", "agent_config_id": "ccdd", "end_user_id": "test@example.invalid"}
        ctx = SimpleNamespace(session=SimpleNamespace(userdata=userdata))
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True), patch.object(stanbic, "_start_voice_monitor"), patch.object(stanbic, "_sidecar_status", new=AsyncMock(return_value={"http_status": 503})):
            result = await stanbic.check_voice_enrollment._func(ctx)
            self.assertEqual(result["status"], "failed")
            self.assertNotIn("stanbic_enrollment_open", userdata)

    async def test_duplicate_enrollment_audio_is_rejected(self):
        userdata = {"business_id": "aabb", "agent_config_id": "ccdd", "end_user_id": "test@example.invalid", "stanbic_enrollment_open": True, "stanbic_enrollment_samples": 0}
        ctx = SimpleNamespace(session=SimpleNamespace(userdata=userdata))
        tap = SimpleNamespace(wav_bytes=lambda *_: b"same synthetic audio")
        with patch.dict("os.environ", {"STANBIC_TEST_BUSINESS_ID": "aabb", "STANBIC_VOICE_AGENT_IDS": "ccdd"}, clear=True), patch.object(stanbic, "_tap", return_value=tap), patch.object(stanbic, "_sidecar_enroll", new=AsyncMock(return_value={"http_status": 200})) as enroll:
            first = await stanbic.capture_voice_sample._func(ctx)
            second = await stanbic.capture_voice_sample._func(ctx)
            self.assertEqual(first["status"], "enrolled")
            self.assertEqual(second["reason"], "repeated_audio")
            self.assertEqual(enroll.await_count, 1)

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


class EnrollmentTransactionTests(unittest.TestCase):
    def test_racing_rooms_and_partial_enrollment(self):
        import concurrent.futures
        import numpy as np
        from agent import stanbic_store as store

        key = "a" * 32 + "@example.invalid"
        samples = np.arange(64, dtype=np.float32)
        rooms = ["stanbic-" + c * 32 for c in "ab"]

        def attempt(room):
            try:
                store.capture(key, room, samples, 16000)
                return room
            except ValueError as error:
                self.assertIn("already in progress", str(error))

        with tempfile.TemporaryDirectory() as root, patch.dict(
            "os.environ", {"VOICE_AUTH_DIR": root, "VOICE_AUTH_EMBEDDER": "wema"}, clear=True
        ), patch.object(store.va, "embed_pcm", return_value=samples), patch.object(
            store.va, "_wema_engine", return_value=SimpleNamespace(model_tag=lambda: "test")
        ):
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                winners = list(filter(None, pool.map(attempt, rooms)))
            self.assertEqual(len(winners), 1)
            self.assertFalse(store.complete(key))
            for offset in [1, 2]:
                store.capture(key, winners[0], samples + offset, 16000)
            self.assertTrue(store.complete(key))
            with self.assertRaisesRegex(ValueError, "locked"):
                store.capture(key, winners[0], samples + 3, 16000)
            self.assertFalse(store.reserve_verification(samples))
            self.assertTrue(store.reserve_verification(samples + 4))
            self.assertFalse(store.reserve_verification(samples + 4))


class IssuerTests(unittest.IsolatedAsyncioTestCase):
    async def test_room_grants_and_fixed_dispatch(self):
        import hashlib
        import jwt
        from deployment.stanbic.issuer import app, DISPATCH
        code = "a" * 48
        origin = "http://127.0.0.1:18431"
        secret = "s" * 48
        settings = dict(BROWSER_ORIGIN=origin, INVITATION_SHA256=hashlib.sha256(code.encode()).hexdigest(),
                        LIVEKIT_API_KEY="test", LIVEKIT_API_SECRET=secret,
                        STANBIC_TEST_BUSINESS_ID="tenant", STANBIC_VOICE_AGENT_IDS="agent",
                        BROWSER_LIVEKIT_URL="ws://127.0.0.1:18432")
        async with TestClient(TestServer(app(settings))) as client:
            self.assertEqual((await client.post("/session", data=code)).status, 403)
            headers = {"Origin": origin}
            self.assertEqual((await client.post("/session", headers=headers, data="invalid")).status, 401)
            response = await client.post("/session", headers=headers, data=code)
            claims = jwt.decode((await response.json())["token"], secret, algorithms=["HS256"])
            self.assertEqual(claims["video"]["canPublishSources"], ["microphone"])
            self.assertFalse(claims["video"]["canUpdateOwnMetadata"])
            self.assertEqual([a["agentName"] for a in claims["roomConfig"]["agents"]], [DISPATCH])
