"""Offline Wema tests. No LiveKit credentials, endpoints, or banking operations."""

import asyncio
from contextlib import AsyncExitStack
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from agent import wema_speech as voice
from agent.wema_caller_context import BUSINESS
from deployment.wema import speech_overlay

STT = "wss://speech.invalid/asr-rt/v1/realtime"
TTS = "https://speech.invalid/tts/v1/audio/speech"
ENV = dict(ODION_STT_BASE_URL=STT, ODION_TTS_BASE_URL=TTS, AGENT_NAME=voice.WORKER)
DATA = dict(business_id=BUSINESS, agent_config_id="synthetic")


class Scope(unittest.TestCase):
    @patch.dict(os.environ, ENV, clear=True)
    def test_only_matching_english_voice_and_endpoint_pair(self):
        self.assertTrue(voice.eligible(DATA, "en", "nneka", STT, TTS))
        for changes in (
            dict(data={}),
            dict(data=dict(DATA, business_id="other")),
            dict(language="fr"),
            dict(voice="other"),
            dict(asr_url=STT + "?session=changed"),
            dict(tts_url=TTS + "/"),
        ):
            values = dict(data=DATA, language="en", voice="nneka", asr_url=STT, tts_url=TTS)
            self.assertFalse(voice.eligible(**{**values, **changes}))
        os.environ["AGENT_NAME"] = "shared"
        self.assertFalse(voice.eligible(DATA, "en", "nneka", STT, TTS))

    def test_runtime_eligibility_rechecked_on_each_request(self):
        req = dict(
            model="Qwen3-TTS",
            voice="nneka",
            language="English",
            task_type="Base",
            x_vector_only_mode=False,
            response_format="pcm",
            stream=True,
        )
        self.assertTrue(voice.matches("english", req))
        self.assertTrue(voice.matches("dual", req))
        for profile in ("off", "keep", None):
            self.assertFalse(voice.matches(profile, req))
        for change in (
            dict(model="other"),
            dict(voice="other"),
            dict(language="Auto"),
            dict(x_vector_only_mode=True),
            dict(response_format="wav"),
            dict(stream=False),
        ):
            self.assertFalse(voice.matches("dual", {**req, **change}))

    def test_no_implicit_activation_or_demo_flip(self):
        env = {"WEMA_DEV_TRANSACTION_DEMO": "1"}
        self.assertEqual(speech_overlay.configure([], env, "keep", False), {})
        self.assertEqual(env, {"WEMA_DEV_TRANSACTION_DEMO": "1"})
        env["WEMA_SPEECH_PROFILE"] = "dual"
        self.assertEqual(speech_overlay.configure([], env, "off", False), {})
        self.assertEqual(env, {"WEMA_DEV_TRANSACTION_DEMO": "1"})

    def test_dual_requires_separate_verification(self):
        with self.assertRaisesRegex(ValueError, "Verify both"):
            speech_overlay.configure([], ENV.copy(), "dual", False)
        with self.assertRaisesRegex(ValueError, "dedicated"):
            speech_overlay.configure([], {}, "dual", True)

    def test_unknown_mounted_code_fails_before_activation(self):
        with self.assertRaisesRegex(ValueError, "Unverified"):
            speech_overlay.stage({name: "# changed" for name in speech_overlay.PATCH})


class Scheduling(unittest.IsolatedAsyncioTestCase):
    async def test_two_unrouted_slots_and_five_private_slots(self):
        for mode, wanted in (
            ("english", [(None, 4), (None, 10)]),
            (
                "dual",
                [
                    ("wema-nneka-v1", 4),
                    ("wema-nneka-base-v1", 10),
                    ("wema-nneka-v1", 10),
                    ("wema-nneka-base-v1", 10),
                    ("wema-nneka-v1", 10),
                ],
            ),
        ):
            with TemporaryDirectory() as path:
                root = Path(path)
                async with AsyncExitStack() as stack:
                    for route in wanted:
                        self.assertEqual(
                            await stack.enter_async_context(
                                voice.speech_slot(mode, directory=root)
                            ),
                            route,
                        )
                    async with voice.speech_slot(mode, directory=root, timeout=0) as full:
                        self.assertEqual(full, (None, 10))
                self.assertFalse(list(root.glob("*.wait")))
                async with voice.speech_slot(mode, directory=root) as first:
                    self.assertEqual(first, wanted[0])

    async def test_cancelled_waiter_leaves_queue(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            async with AsyncExitStack() as stack:
                for _ in range(2):
                    await stack.enter_async_context(voice.speech_slot("english", directory=root))

                async def blocked():
                    async with voice.speech_slot("english", directory=root):
                        self.fail("occupied")

                task = asyncio.create_task(blocked())
                await asyncio.sleep(0.03)
                self.assertEqual(len(list(root.glob("*.wait"))), 1)
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assertFalse(list(root.glob("*.wait")))

    async def test_stale_tickets_do_not_block_after_crash(self):
        with TemporaryDirectory() as path:
            root = Path(path)
            old = root / "000.wait"
            old.touch()
            async with voice.speech_slot("dual", directory=root, timeout=0) as result:
                self.assertEqual(result, ("wema-nneka-v1", 4))
            self.assertFalse(old.exists())
