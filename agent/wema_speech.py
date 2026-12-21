"""Wema pre-RVC English policy. No account data, voice substitution or cross-host lock assumptions."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import fcntl
import logging
import os
from pathlib import Path
import time
from urllib.parse import urlsplit
import uuid

from agent.wema_caller_context import selected

logger = logging.getLogger(__name__)
WORKER = "sales-girl-agent-en-wema-exact"
POOL = Path("/tmp/wema-nneka-slots-v1")
SLOTS = ("fast-0", "base-0", "fast-1", "base-1", "fast-2")


def eligible(data, language, voice, asr_url, tts_url):
    if not (
        selected(data)
        and data.get("agent_config_id")
        and language == "en"
        and voice == "nneka"
        and os.environ.get("AGENT_NAME") == WORKER
    ):
        return False
    # Resolve only the existing operator-configured pair. Never attach a
    # private route to a session-supplied endpoint, alias, or redirect.
    if (
        not asr_url
        or not tts_url
        or (asr_url, tts_url)
        != (os.environ.get("ODION_STT_BASE_URL"), os.environ.get("ODION_TTS_BASE_URL"))
    ):
        return False
    a, t = urlsplit(asr_url), urlsplit(tts_url)
    return (
        a.scheme in {"ws", "wss"}
        and t.scheme in {"http", "https"}
        and a.netloc == t.netloc
        and a.hostname
        and a.path == "/asr-rt/v1/realtime"
        and t.path == "/tts/v1/audio/speech"
        and not (a.username or t.username or a.query or t.query or a.fragment or t.fragment)
    )


def configure(data, language, stt, tts):
    profile = os.environ.get("WEMA_SPEECH_PROFILE", "off")
    if profile not in ("english", "dual"):
        return
    from agent.odion_stt import OdionSTT
    from agent.odion_tts import (
        OdionTTS,
        _ascend_cached_voice,
        _ascend_task_type,
        _ascend_x_vector_only_mode,
    )

    if not isinstance(stt, OdionSTT) or not isinstance(tts, OdionTTS):
        return
    opt = tts._opts
    if not (
        eligible(
            data, language, opt.voice_id or _ascend_cached_voice(), stt.endpoint, opt.endpoint_url
        )
        and opt.is_ascend_openai
        and opt.language.lower() == "english"
        and opt.model_profile in ("", "Qwen3-TTS")
        and opt.output_sample_rate == 24000
        and _ascend_task_type() == "Base"
        and not _ascend_x_vector_only_mode()
        and stt.model.lower() in {"qwen3-asr", "qwen/qwen3-asr-1.7b"}
        and stt.endpointing_vad is not None
        and stt.capabilities.streaming
    ):
        return
    stt.endpointing_vad.update_options(min_silence_duration=0.35, activation_threshold=0.45)
    stt._wema_batch = True
    stt._wema_activity = data["_wema_activity"] = {}
    tts._wema_profile = profile
    tts._opts = replace(opt, frame_size_ms=40, initial_buffer_ms=200, retry_attempts=1)
    logger.info("Wema English speech profile enabled mode=%s", profile)


def matches(profile, payload):
    return (
        profile in ("english", "dual")
        and payload.get("model") == "Qwen3-TTS"
        and payload.get("voice") == "nneka"
        and payload.get("language", "").lower() == "english"
        and payload.get("task_type") == "Base"
        and payload.get("x_vector_only_mode") is False
        and payload.get("response_format") == "pcm"
        and payload.get("stream") is True
    )


def _try_lock(path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise
    return fd


def _first(ticket):
    for older in sorted(ticket.parent.glob("*.wait")):
        if older >= ticket:
            break
        try:
            fd = os.open(older, os.O_RDWR | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            older.unlink(missing_ok=True)
        except BlockingIOError:
            return False
        finally:
            os.close(fd)
    return True


@asynccontextmanager
async def speech_slot(profile, *, directory=POOL, timeout=8.0):
    """Serialize contenders across worker processes in the same container."""
    start = time.monotonic()
    ticket = directory / f"{time.monotonic_ns():020d}-{uuid.uuid4().hex}.wait"
    temporary = ticket.with_suffix(".tmp")
    choices = SLOTS if profile == "dual" else ("base-0", "base-1")
    lock = head = chosen = None
    try:
        try:
            directory.mkdir(mode=0o700, exist_ok=True)
            st = directory.lstat()
            if directory.is_symlink() or st.st_uid != os.geteuid() or st.st_mode & 0o077:
                raise OSError("unsafe TTS queue directory")
            head = _try_lock(temporary)
            if head is None:
                raise OSError("duplicate TTS ticket")
            temporary.rename(ticket)
            while lock is None:
                if _first(ticket):
                    for name in choices:
                        lock = _try_lock(directory / (name + ".lock"))
                        if lock is not None:
                            chosen = name
                            break
                if lock is not None or time.monotonic() - start >= timeout:
                    break
                await asyncio.sleep(0.020)
        except OSError:
            logger.warning("Wema speech queue unavailable, using original backend")
        finally:
            if head is not None:
                try:
                    ticket.unlink(missing_ok=True)
                    temporary.unlink(missing_ok=True)
                finally:
                    os.close(head)
        logger.info("Wema speech slot=%s waited_ms=%.0f", chosen, (time.monotonic() - start) * 1000)
        route = None
        if profile == "dual" and chosen:
            route = "wema-nneka-v1" if chosen.startswith("fast-") else "wema-nneka-base-v1"
        first = "fast-0" if profile == "dual" else "base-0"
        yield route, (4 if chosen == first else 10)
    finally:
        if lock is not None:
            os.close(lock)
