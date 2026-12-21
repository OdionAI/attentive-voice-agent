"""Optional English Qwen speech recognition for the pinned Wema pre-RVC image."""

from __future__ import annotations
import asyncio
import io
import json
import logging
import os
import re
import time
from urllib.parse import urlparse, urlunparse
from uuid import uuid4
import wave

import aiohttp
from agent.odion_stt import (
    APIStatusError,
    ODION_STT_REALTIME_CHUNK_MS,
    ODION_STT_REALTIME_SAMPLE_RATE,
    ODION_STT_REALTIME_ENDPOINTING_SILENCE_SECONDS,
    _OdionRealtimeSTTStream,
    _audio_frame_bytes,
    _clean_realtime_transcript,
    _count_spoken_digits,
    _normalize_realtime_transcript,
    stt,
    vad,
)

logger = logging.getLogger(__name__)


def normalize(text):
    raw = _clean_realtime_transcript(text)
    # Keep number-only finals without accepting a garbled non-Latin transcript.
    if re.fullmatch(r"[0-9+() .,-]+", raw) and re.search(r"[0-9]", raw):
        return raw.strip()
    return _normalize_realtime_transcript(raw, language="en", model="Qwen3-ASR")


# Join only a trailing, incomplete purchase request. Keep "time" literal
# outside this context (including "what time" and "buy time to think").
_BUY = re.compile(r"\b(?:i (?:want to|need to|would like to|wanna)|i'd like to|can (?:you|i)|please) buy[ .!?]*$", re.I)
_TIME = re.compile(r"^(?:(?:yeah|yes|uh|um|okay)[ ,.]*)*(?:air\s*)?time[ .!?]*$", re.I)


def purchase_text(text, prefix=""):
    if prefix and _TIME.fullmatch(text):
        return prefix.rstrip(" .,!?") + " airtime."
    if prefix:
        text = prefix.rstrip(" .,!?") + " " + text
    return re.sub(r"\b(buy|purchase|recharge) (?:air )?time(?=[.!?, ]*$| for (?:my (?:line|number|phone)|me)\b)",
                  r"\1 airtime", text, flags=re.I)


class EnglishStream(_OdionRealtimeSTTStream):
    """No idle WebSocket. Switch once to realtime for failed batches or long speech."""

    def __init__(self, **kwargs):
        self._purchase_timer = None
        self._purchase_prefix = ""
        self._preview = None
        self._batch_final = True
        self._ws = None
        self._ws_ready = asyncio.Event()
        super().__init__(**kwargs)

    async def _run(self):
        self._ws_ready.clear()
        tasks = [
            asyncio.create_task(self._send_audio(None)),
            asyncio.create_task(self._receive_when_connected()),
            asyncio.create_task(self._endpoint_on_silence()),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._cancel_number_flush()
            if self._purchase_timer is not None:
                self._purchase_timer.cancel()
            await self._stop_preview()
            if self._ws is not None:
                await self._ws.close()
                self._ws = None
            await self._endpointing_vad_stream.aclose()
            self._emit_usage()

    async def _receive_when_connected(self):
        await self._ws_ready.wait()
        if self._ws is not None:
            await self._receive_events(self._ws)

    def _hold_checkin(self):
        activity = getattr(self._odion_stt, "_wema_activity", None)
        if activity is not None:
            # Refresh while receiving speech frames and through the bounded
            # final request. A dead stream cannot hold the timer indefinitely.
            activity["hold_until"] = time.monotonic() + 3.0

    async def _endpoint_on_silence(self) -> None:
        assert self._endpointing_vad_stream is not None
        chunk_size = ODION_STT_REALTIME_SAMPLE_RATE * 2 * ODION_STT_REALTIME_CHUNK_MS // 1000
        pending = bytearray()

        async for event in self._endpointing_vad_stream:
            if event.type == vad.VADEventType.START_OF_SPEECH:
                self._vad_speech_active = True
                self._hold_checkin()
                self._cancel_number_flush()
                pending.clear()
                for frame in event.frames:
                    pending.extend(_audio_frame_bytes(frame))
                if self._batch_final:
                    self._request_id = uuid4().hex
                else:
                    assert self._ws is not None
                    await self._flush_audio(self._ws, pending, chunk_size=chunk_size)
                continue

            if event.type == vad.VADEventType.INFERENCE_DONE:
                if not self._vad_speech_active:
                    continue
                self._hold_checkin()
                for frame in event.frames:
                    pending.extend(_audio_frame_bytes(frame))
                if self._batch_final:
                    # vLLM re-decodes the entire prefix every 800 ms. Retain
                    # one interim for word-gated interruptions, then decode
                    # the full utterance only once, after the VAD ends it.
                    # Include Silero's 500 ms pre-roll plus enough speech
                    # for a two-word interruption at about 800 ms.
                    if self._preview is None and len(pending) >= 12 * chunk_size:
                        self._preview = asyncio.create_task(self._batch_preview(bytes(pending)))
                    if len(pending) < 25 * ODION_STT_REALTIME_SAMPLE_RATE * 2:
                        continue
                    # Long speech must stay on the original streaming path.
                    await self._resume_streaming()
                assert self._ws is not None
                await self._flush_audio(self._ws, pending, chunk_size=chunk_size)
                continue

            if event.type != vad.VADEventType.END_OF_SPEECH or not self._vad_speech_active:
                continue

            self._vad_speech_active = False
            self._hold_checkin()
            self._finalizing_purchase = True
            try:
                await self._finish_utterance(pending)
            finally:
                self._finalizing_purchase = False
            logger.info(
                "Odion realtime STT finalized utterance after %.1fms silence",
                getattr(event, "silence_duration", ODION_STT_REALTIME_ENDPOINTING_SILENCE_SECONDS)
                * 1000,
            )

        self._vad_events_drained = True
        if self._vad_speech_active:
            self._vad_speech_active = False
            self._hold_checkin()
            self._finalizing_purchase = True
            try:
                await self._finish_utterance(pending)
            finally:
                self._finalizing_purchase = False
        if self._ws is None:
            self._ws_ready.set()  # Batch-only input drained without a socket.
        elif self._input_ended and not self._generation_has_audio:
            await self._ws.close()

    async def _batch_preview(self, pcm: bytes) -> None:
        try:
            text = await self._batch_transcribe(pcm)
        except Exception as exc:
            logger.warning("Qwen ASR interim failed (%s)", type(exc).__name__)
            return
        if text and self._vad_speech_active:
            self._process_delta(text, revisable=True)

    async def _stop_preview(self) -> None:
        if self._preview is not None:
            self._preview.cancel()
            await asyncio.gather(self._preview, return_exceptions=True)
            self._preview = None

    async def _resume_streaming(self) -> None:
        await self._stop_preview()
        self._batch_final = False
        self._raw_transcript = ""
        self._ws = await self._connect_ws()
        self._ws_ready.set()

    async def _finish_utterance(self, pending: bytearray) -> None:
        if self._batch_final and pending:
            await self._stop_preview()
            started = time.monotonic()
            try:
                text = await self._batch_transcribe(bytes(pending))
            except Exception as exc:
                logger.warning("Qwen ASR batch failed (%s)", type(exc).__name__)
                text = ""
            if text:
                logger.info(
                    "Qwen ASR VAD final audio_ms=%.1f batch_ms=%.1f",
                    len(pending) * 500 / ODION_STT_REALTIME_SAMPLE_RATE,
                    (time.monotonic() - started) * 1000,
                )
                pending.clear()
                self._process_done(text)
                return
            # A missing/failed batch route should cost at most one attempt
            # per call. Replay this utterance once and stream future turns.
            logger.warning("Qwen ASR returning to realtime for this stream")
            await self._resume_streaming()
        if self._ws is None:
            return
        if pending:
            await self._send_audio_chunk(self._ws, bytes(pending))
            pending.clear()
        await self._finalize_generation(self._ws)

    def _schedule_number_flush(self) -> None:
        self._cancel_number_flush()

        async def _flush() -> None:
            try:
                await asyncio.sleep(1.8)
            except asyncio.CancelledError:
                return
            buffer = str(getattr(self._odion_stt, "_number_buffer", "") or "").strip()
            if not buffer or self._vad_speech_active or not self._odion_stt.number_capture_mode:
                return
            self._odion_stt._number_buffer = ""
            self._emit_transcript(buffer, event_type=stt.SpeechEventType.FINAL_TRANSCRIPT)
            if self._speaking:
                self._event_ch.send_nowait(stt.SpeechEvent(type=stt.SpeechEventType.END_OF_SPEECH))
                self._speaking = False

        self._number_flush_task = asyncio.create_task(_flush())

    def _process_done(self, text: str) -> None:
        self._utt_pcm.clear()
        raw_transcript = _clean_realtime_transcript(text) or _clean_realtime_transcript(
            self._raw_transcript
        )
        transcript = normalize(raw_transcript)
        timer = getattr(self, "_purchase_timer", None)
        if timer is not None:
            timer.cancel()
            self._purchase_timer = None
            transcript = purchase_text(transcript, self._purchase_prefix)
            self._purchase_prefix = ""
        elif _BUY.search(transcript):
            self._purchase_prefix = transcript
            self._raw_transcript = self._last_interim = ""
            self._purchase_timer = asyncio.get_running_loop().call_later(1.8, self._flush_purchase)
            return
        else:
            transcript = purchase_text(transcript)
        self._emit_final(transcript)

    def _flush_purchase(self):
        if self._vad_speech_active or getattr(self, "_finalizing_purchase", False):
            self._purchase_timer = asyncio.get_running_loop().call_later(0.25, self._flush_purchase)
            return
        self._purchase_timer = None
        text, self._purchase_prefix = self._purchase_prefix, ""
        if text:
            self._emit_final(text)

    def _emit_final(self, transcript):
        if self._odion_stt.number_capture_mode and _count_spoken_digits(transcript):
            buffer = (
                str(getattr(self._odion_stt, "_number_buffer", "") or "") + " " + transcript
            ).strip()
            min_digits = 10
            if _count_spoken_digits(buffer) >= min_digits:
                self._odion_stt._number_buffer = ""
                self._cancel_number_flush()
                self._emit_transcript(buffer, event_type=stt.SpeechEventType.FINAL_TRANSCRIPT)
                if self._speaking:
                    self._event_ch.send_nowait(
                        stt.SpeechEvent(type=stt.SpeechEventType.END_OF_SPEECH)
                    )
                    self._speaking = False
                self._raw_transcript = ""
                self._last_interim = ""
                return
            self._odion_stt._number_buffer = buffer
            self._emit_transcript(buffer, event_type=stt.SpeechEventType.INTERIM_TRANSCRIPT)
            self._schedule_number_flush()
            self._raw_transcript = ""
            self._last_interim = ""
            return
        if transcript:
            self._odion_stt._number_buffer = ""
            self._cancel_number_flush()
            self._emit_transcript(
                transcript,
                event_type=stt.SpeechEventType.FINAL_TRANSCRIPT,
            )
        elif self._odion_stt._number_buffer:
            self._schedule_number_flush()
        if self._speaking:
            self._event_ch.send_nowait(stt.SpeechEvent(type=stt.SpeechEventType.END_OF_SPEECH))
            self._speaking = False
        self._raw_transcript = ""
        self._last_interim = ""

    def _batch_endpoint(self):
        # Only the allowlisted operator endpoint can reach this stream.
        endpoint = urlparse(self._odion_stt.endpoint)
        scheme = {"ws": "http", "wss": "https"}[endpoint.scheme]
        return urlunparse(endpoint._replace(scheme=scheme, path="/asr-rt/v1/audio/transcriptions"))

    async def _batch_transcribe(self, pcm: bytes) -> str:
        if len(pcm) < int(ODION_STT_REALTIME_SAMPLE_RATE * 2 * 0.2):
            return ""
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(ODION_STT_REALTIME_SAMPLE_RATE)
            wav.writeframes(pcm)
        form = aiohttp.FormData()
        form.add_field(
            "file",
            buf.getvalue(),
            filename="utterance.wav",
            content_type="audio/wav",
        )
        form.add_field("model", self._odion_stt.model)
        form.add_field("language", "en")
        form.add_field("to_language", "en")
        ctx = str(os.getenv("RVC_LAB_STT_CONTEXT") or "").strip()
        if ctx:
            form.add_field("context", ctx)
        async with self._odion_stt._ensure_session().post(
            self._batch_endpoint(),
            data=form,
            timeout=aiohttp.ClientTimeout(total=2.5),
            allow_redirects=False,
        ) as response:
            if not 200 <= response.status < 300:
                raise APIStatusError("Batch transcription failed", status_code=response.status)
            payload = json.loads(await response.text())
        text = str(payload.get("text") or "").strip()
        return normalize(text)
