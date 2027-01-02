"""No-network tests against the staged Wema mounts and image before any stop."""

import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from agent.wema_turns import WemaAgent
from agent import odion_stt, odion_tts, wema_batch, wema_speech
from agent.wema_caller_context import BUSINESS

STT = "ws://speech.invalid/asr-rt/v1/realtime"
TTS = "http://speech.invalid/tts/v1/audio/speech"
ENV = {
    "AGENT_NAME": wema_speech.WORKER,
    "ODION_TTS_BASE_URL": TTS,
    "ODION_STT_BASE_URL": STT,
    "ASCEND_TTS_VOICE": "nneka",
    "WEMA_SPEECH_PROFILE": "dual",
}
DATA = {"business_id": BUSINESS, "agent_config_id": "check"}


class RealOverlay(unittest.IsolatedAsyncioTestCase):
    def test_preconnect_contract(self):
        from livekit.agents import AgentSession
        from livekit.agents.voice.room_io.types import AudioInputOptions
        self.assertTrue(AudioInputOptions().pre_connect_audio)
        self.assertTrue(callable(AgentSession._conversation_item_added))


    def setUp(self):
        ctx = patch.dict(os.environ, ENV, clear=True)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.tts = odion_tts.OdionTTS(
            owner_id="sample",
            voice_id="nneka",
            language="en",
            seed=17,
            base_url=TTS,
            mode="cloned_voice",
        )
        self.stt = odion_stt.OdionSTT(
            model="Qwen3-ASR",
            language="en",
            base_url=STT,
            transport="realtime",
            endpointing_vad=Mock(),
        )
        self.assertFalse(hasattr(self.tts, "_wema_profile"))
        wema_speech.configure(DATA, "en", self.stt, self.tts)
        self.assertEqual(getattr(self.tts, "_wema_profile", None), "dual")
        self.assertTrue(self.stt._wema_batch)
        self.assertEqual(self.tts._opts.frame_size_ms, 40)
        self.assertEqual(self.tts._opts.initial_buffer_ms, 200)
        self.stt.endpointing_vad.update_options.assert_called_once_with(
            min_silence_duration=0.35, activation_threshold=0.45
        )

    async def test_non_matching(self):
        other = odion_tts.OdionTTS(
            owner_id="sample", voice_id="other", language="en", base_url=TTS, mode="cloned_voice"
        )
        wema_speech.configure(DATA, "en", self.stt, other)
        self.assertFalse(hasattr(other, "_wema_profile"))

    async def test_split_airtime_and_activity(self):
        stream = object.__new__(wema_batch.EnglishStream)
        stream._odion_stt = self.stt
        stream._utt_pcm = bytearray()
        stream._raw_transcript = ""
        stream._speaking = False
        stream._vad_speech_active = False
        stream._number_flush_task = None
        stream._emit_transcript = Mock()
        stream._hold_checkin()
        self.assertGreater(DATA["_wema_activity"]["hold_until"], 0)
        stream._process_done("Yeah, I want to buy.")
        stream._emit_transcript.assert_not_called()
        stream._process_done("Yeah, time.")
        stream._emit_transcript.assert_called_once()
        self.assertEqual(stream._emit_transcript.call_args.args[0], "Yeah, I want to buy airtime.")
        stream._process_done("I want to buy time for my line.")
        self.assertIn("buy airtime", stream._emit_transcript.call_args.args[0])
        for text in ("What time is it?", "I need more time.", "I want to buy time to think.", "Time."):
            self.assertEqual(wema_batch.purchase_text(text), text)
        stream._process_done("I want to buy.")
        stream._process_done("data")
        self.assertIn("buy data", stream._emit_transcript.call_args.args[0])
        stream._process_done("I want to buy.")
        stream._purchase_timer.cancel()
        stream._flush_purchase()
        self.assertEqual(stream._emit_transcript.call_args.args[0], "I want to buy.")

    async def test_digits(self):
        self.assertEqual(wema_batch.normalize("12345"), "12345")
        stream = object.__new__(wema_batch.EnglishStream)
        stream._utt_pcm = bytearray()
        stream._raw_transcript = ""
        stream._speaking = False
        stream._number_flush_task = None
        stream._odion_stt = self.stt
        self.stt.set_number_capture(True)
        stream._emit_transcript = Mock()
        stream._process_done("12345")
        self.assertEqual(self.stt._number_buffer, "12345")
        stream._process_done("67890")
        self.assertEqual(stream._emit_transcript.call_args.args[0], "12345 67890")
        self.assertEqual(self.stt._number_buffer, "")
        stream._process_done("1234")
        self.stt.set_number_capture(False)
        self.assertEqual(self.stt._number_buffer, "")
        stream._cancel_number_flush()

    async def test_batch(self):
        q = object.__new__(wema_batch.EnglishStream)
        q._odion_stt = self.stt
        q._preview = None
        q._batch_final = True
        q._ws = None
        self.assertEqual(
            q._batch_endpoint(), "http://speech.invalid/asr-rt/v1/audio/transcriptions"
        )
        q._batch_transcribe = AsyncMock(return_value="hello")
        q._process_done = Mock()
        q._connect_ws = AsyncMock()
        await q._finish_utterance(bytearray(b"pcm"))
        q._process_done.assert_called_once_with("hello")
        q._connect_ws.assert_not_awaited()
        q._ws_ready = asyncio.Event()
        q._batch_transcribe = AsyncMock(return_value="")
        q._send_audio_chunk = AsyncMock()
        q._finalize_generation = AsyncMock()
        await q._finish_utterance(bytearray(b"pcm"))
        self.assertFalse(q._batch_final)
        q._send_audio_chunk.assert_awaited_once_with(q._ws, b"pcm")
        await q._finish_utterance(bytearray(b"next"))
        self.assertEqual(q._batch_transcribe.await_count, 1)

    async def test_retry(self):
        stream = object.__new__(odion_tts.ChunkedStream)
        stream._tts = self.tts
        stream._opts = self.tts._opts
        stream._input_text = "Hello"
        stream._post_speech = AsyncMock(
            side_effect=[odion_tts.APIStatusError("unavailable", status_code=503), None]
        )
        with tempfile.TemporaryDirectory() as td:
            slot = wema_speech.speech_slot
            with patch.object(wema_speech, "speech_slot", lambda p: slot(p, directory=Path(td))):
                await stream._stream_request(Mock(), self.tts._opts)
        self.assertEqual(stream._post_speech.await_count, 2)
        a, b = stream._post_speech.await_args_list
        self.assertEqual(a.kwargs["route"], "wema-nneka-v1")
        self.assertEqual(a.args[2]["initial_codec_chunk_frames"], 4)
        self.assertNotIn("route", b.kwargs)
        self.assertEqual(a.args[2]["voice"], b.args[2]["voice"])
        self.assertEqual(a.args[2]["seed"], b.args[2]["seed"])

    async def test_no_replay_on_disconnect(self):
        stream = object.__new__(odion_tts.ChunkedStream)
        stream._tts = self.tts
        stream._opts = self.tts._opts
        stream._input_text = "Hello"
        stream._post_speech = AsyncMock(side_effect=odion_tts.APIConnectionError("aborted"))
        with tempfile.TemporaryDirectory() as td:
            slot = wema_speech.speech_slot
            with patch.object(wema_speech, "speech_slot", lambda p: slot(p, directory=Path(td))):
                with self.assertRaises(odion_tts.APIConnectionError):
                    await stream._stream_request(Mock(), self.tts._opts)
        self.assertEqual(stream._post_speech.await_count, 1)


if __name__ == "__main__":
    unittest.main()
