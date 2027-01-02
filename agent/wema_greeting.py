"""Reuse a completed, voice-specific opening; never cache an interrupted phrase."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import wave

from agent.wema_caller_context import selected

CACHE = Path('/tmp/wema-greetings-v1')
logger = logging.getLogger(__name__)


def cache_key(text: str, data: dict, config: dict) -> str:
    identity = {'text': text, 'business': data.get('business_id'), 'agent': data.get('agent_config_id'),
                'voice': data.get('tts_voice_id') or config.get('tts_voice_id'),
                'owner': data.get('tts_owner_id') or config.get('tts_owner_id'),
                'language': data.get('language'), 'seed': data.get('tts_seed'),
                'runtime': data.get('runtime_overrides'), 'config': {k: v for k, v in config.items() if k.startswith('tts_')}}
    return hashlib.sha256(json.dumps(identity, sort_keys=True, default=str).encode()).hexdigest()


async def audio(tts, text: str, key: str, *, directory: Path = CACHE, frame_factory=None):
    if frame_factory is None:
        from livekit import rtc
        frame_factory = rtc.AudioFrame
    path = directory / (key + '.wav')
    if path.exists():
        cached = None
        try:
            with wave.open(str(path), 'rb') as recording:
                rate, channels, count = recording.getframerate(), recording.getnchannels(), recording.getnframes()
                if recording.getsampwidth() != 2 or not 0 < count <= rate * 30 or channels not in {1, 2}:
                    raise ValueError('Invalid cached greeting')
                cached = recording.readframes(count)
                if len(cached) != count * channels * 2:
                    raise ValueError('Incomplete cached greeting')
        except (OSError, ValueError, EOFError, wave.Error):
            logger.warning('[GREETING] unusable cache; synthesizing opening')
            cached = None
        if cached is not None:
            logger.info('[GREETING] cached opening replay')
            size = max(1, rate // 50) * channels * 2
            for offset in range(0, len(cached), size):
                block = cached[offset:offset+size]
                yield frame_factory(data=block, sample_rate=rate, num_channels=channels,
                                    samples_per_channel=len(block) // (2 * channels))
            return
    pcm, format_ = bytearray(), None
    async with tts.synthesize(text) as stream:
        async for event in stream:
            frame = event.frame
            current = (frame.sample_rate, frame.num_channels)
            if format_ is not None and format_ != current:
                raise ValueError('Greeting audio format changed')
            format_ = current
            pcm.extend(bytes(frame.data))
            if len(pcm) > frame.sample_rate * frame.num_channels * 2 * 30:
                raise ValueError('Greeting audio is too long')
            yield frame
    # This point is reached only on complete synthesis, not cancellation/close.
    if pcm and format_:
        temporary = None
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd, temporary = tempfile.mkstemp(prefix=key+'-', suffix='.wav', dir=directory)
            os.close(fd)
            with wave.open(temporary, 'wb') as recording:
                recording.setparams((format_[1], 2, format_[0], 0, 'NONE', 'not compressed'))
                recording.writeframes(pcm)
            os.replace(temporary, path)
            logger.info('[GREETING] completed opening cached')
        except OSError:
            logger.warning('[GREETING] cache unavailable; opening was synthesized')
        finally:
            if temporary and os.path.exists(temporary):
                os.unlink(temporary)


TOPIC = "attentive.opening.v2"
QUESTION = "How can I help you today?"
SCRIPT = "Hello, thanks for calling Wema Bank. This is Saw. " + QUESTION


class LocalOpening:
    """Single-use handoff. Only the current caller may report local playback."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.identity = bridge.caller().identity
        self.started = asyncio.Event()
        self.finished = asyncio.Event()
        self.ready = False
        self.used = False
        self.committed = False

    def current(self):
        caller = self.bridge.caller()
        return not self.bridge.closed and caller is not None and caller.identity == self.identity

    async def probe(self):
        if self.current() and not self.started.is_set():
            try:
                await asyncio.wait_for(self.bridge.ctx.room.local_participant.publish_data(
                    b"probe", topic=TOPIC, reliable=True, destination_identities=[self.identity]), .3)
            except Exception:
                logger.debug("[GREETING] local playback check unavailable")

    async def acknowledge(self):
        if self.current() and self.committed:
            await self.bridge.ctx.room.local_participant.publish_data(
                b"listening", topic=TOPIC, reliable=True, destination_identities=[self.identity])

    def receive(self, packet):
        sender = getattr(packet, "participant", None)
        if (not self.current() or getattr(sender, "identity", None) != self.identity
                or getattr(packet, "topic", "") != TOPIC):
            return
        if self.finished.is_set():
            if self.committed and packet.data == b"ready":
                self.bridge.track(self.acknowledge())
            return
        if packet.data == b"playing":
            self.started.set()
        elif packet.data in (b"ready", b"failed"):
            self.ready = packet.data == b"ready"
            self.started.set()
            self.finished.set()

    async def deliver(self, session, data, config, allow_interruptions):
        if not self.started.is_set():
            self.bridge.track(self.probe())
        try:
            if not self.started.is_set():
                await asyncio.wait_for(self.started.wait(), .35)
            if not self.bridge.closed and not self.finished.is_set():
                await asyncio.wait_for(self.finished.wait(), 8)
        except asyncio.TimeoutError:
            pass
        if self.bridge.closed:
            return
        self.finished.set()
        if self.ready and self.current():
            # Never accept caller-provided text as an assistant message. Record
            # the approved script once before permitting the microphone publish.
            agent = session.current_agent
            history = agent.chat_ctx.copy()
            item = history.add_message(role="assistant", content=SCRIPT)
            await agent.update_chat_ctx(history)
            if not self.current():
                return
            session._conversation_item_added(item)
            self.committed = True
            await self.acknowledge()
            return
        text = SCRIPT
        try:
            _say(session, text, data, config, allow_interruptions=allow_interruptions)
        except Exception:
            session.say(text, allow_interruptions=allow_interruptions)


def speak(session, text: str, data: dict, config: dict, *, allow_interruptions: bool):
    opening = data.get("_local_opening")
    if opening and text == SCRIPT and not data.get("outbound_call"):
        if not opening.used:
            opening.used = True
            return opening.bridge.track(opening.deliver(session, data, config, allow_interruptions))
        return None
    return _say(session, text, data, config, allow_interruptions=allow_interruptions)


def _say(session, text: str, data: dict, config: dict, *, allow_interruptions: bool):
    tts = getattr(session, 'tts', None)
    if selected(data) and tts is not None:
        return session.say(text, audio=audio(tts, text, cache_key(text, data, config)),
                           allow_interruptions=allow_interruptions)
    return session.say(text, allow_interruptions=allow_interruptions)
