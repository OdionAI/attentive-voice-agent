"""Verified transformations of the separately mounted Wema pre-RVC sources."""

from hashlib import sha256
from pathlib import Path

BEFORE = {
    "/app/main.py": "96286fee92b033ea46d1ab381f90aab48b3a2f7a9455fb303b6460a4f4eb424a",
    "/app/agent/odion_stt.py": "23518d08489ab49f45b67ade86d697b62fba4cf1b0d40174f8ec88be6c3516ef",
    "/app/agent/odion_tts.py": "8a2a85d6e1d0a58cbcfb97d94ba82fe66e2566d1dd98c975b7f7760428c2a470",
    "/app/agent/pre_rvc_features.py": "94b463bed5f6524ad7ffbe0e7f9edbac4cf84277fd5a1b672ab3abd7e3485b28",
}
AFTER = {
    "/app/agent/odion_stt.py": "85361212746c0509c1112510150a0ee1ae21fc6b9b3e12dc90539d3b18b74d7a",
    "/app/agent/odion_tts.py": "613e5e3287c93e41710030bf33af937ede579528f86a258c098ededd6e6fc06c",
    "/app/agent/pre_rvc_features.py": "760156e34670f2c64ee275d1c298b0bff1c3cb0828abd8c861f917da3d3e37df",
    "/app/main.py": "9e0b435a48801e39fdc1dc492a102aab95b26ccd7eff412db244c35f61b9b6e8",
}


def edit(source, old, new):
    if source.count(old) != 1:
        raise ValueError("Wema speech anchor changed")
    return source.replace(old, new)


def patch_main(s):
    anchor = "        stt_engine = _build_stt_engine_for_language(language=session_language, userdata=userdata)\n"
    s = edit(
        s,
        anchor,
        anchor
        + """        from agent.wema_speech import configure
        configure(userdata, session_language, stt_engine, tts_engine)
""",
    )
    s = edit(
        s,
        "min_delay=TURN_MIN_ENDPOINTING_DELAY,",
        'min_delay=.50 if getattr(odion_stt, "_wema_batch", False) else TURN_MIN_ENDPOINTING_DELAY,',
    )
    return edit(
        s,
        "max_delay=TURN_MAX_ENDPOINTING_DELAY,",
        'max_delay=1.2 if getattr(odion_stt, "_wema_batch", False) else TURN_MAX_ENDPOINTING_DELAY,',
    )


def patch_capture(s):
    anchor = '    stt_obj = userdata.get("_odion_stt")\n    vad = _number_capture_vad(userdata)\n'
    s = edit(
        s,
        anchor,
        anchor
        + '    capture_silence = .75 if getattr(stt_obj, "_wema_batch", False) else NUMBER_CAPTURE_SILENCE_SECONDS\n',
    )
    s = edit(
        s,
        "vad.update_options(min_silence_duration=NUMBER_CAPTURE_SILENCE_SECONDS)",
        "vad.update_options(min_silence_duration=capture_silence)",
    )
    s = edit(
        s,
        "        NUMBER_CAPTURE_SILENCE_SECONDS,\n        effective,\n        NUMBER_CAPTURE_WINDOW_SECONDS,",
        '        capture_silence,\n        effective,\n        30 if getattr(stt_obj, "_wema_batch", False) else NUMBER_CAPTURE_WINDOW_SECONDS,',
    )
    return edit(
        s,
        "await asyncio.sleep(NUMBER_CAPTURE_WINDOW_SECONDS)",
        'await asyncio.sleep(30 if getattr(userdata.get("_odion_stt"), "_wema_batch", False) else NUMBER_CAPTURE_WINDOW_SECONDS)',
    )


def patch_stt(s):
    anchor = "        self.number_capture_mode = bool(enabled)\n"
    s = edit(
        s,
        anchor,
        anchor
        + """        if not enabled and getattr(self, "_wema_batch", False):
            self._number_buffer = ""
""",
    )
    return edit(
        s,
        "            return _OdionRealtimeSTTStream(\n",
        """            if getattr(self, "_wema_batch", False) and resolved_language == "en":
                from agent.wema_batch import EnglishStream
                return EnglishStream(stt=self, language=resolved_language, conn_options=conn_options)
            return _OdionRealtimeSTTStream(
""",
    )


def patch_tts(s):
    # Preserve the installed audio emitter. The sole retriable error here is an
    # HTTP status observed before initialize() and before the first PCM byte.
    s = edit(
        s,
        "        started_at = time.perf_counter()\n",
        """        from agent.wema_speech import matches, speech_slot
        profile = getattr(self._tts, "_wema_profile", None)
        if not matches(profile, payload):
            return await self._post_speech(output_emitter, opts, payload, cached_voice)
        async with speech_slot(profile) as (route, frames):
            request = dict(payload, initial_codec_chunk_frames=frames)
            try:
                return await self._post_speech(output_emitter, opts, request, cached_voice, route=route)
            except APIStatusError as exc:
                if not route or exc.status_code not in {400, 429, 502, 503, 504}:
                    raise
                logger.warning("Wema private route rejected before audio status=%s", exc.status_code)
        await asyncio.sleep(.15)
        return await self._post_speech(output_emitter, opts, payload, cached_voice)

    async def _post_speech(self, output_emitter, opts, payload, cached_voice, *, route=None):
        headers = self._request_headers(opts)
        if route:
            headers["X-Odion-Speech-Route"] = route
        started_at = time.perf_counter()
""",
    )
    s = edit(
        s,
        "                headers=self._request_headers(opts),",
        "                headers=headers,\n                allow_redirects=not bool(route),",
    )
    s = edit(
        s,
        "                if resp.status >= 400:",
        "                if resp.status >= 400 or (route and not 200 <= resp.status < 300):",
    )
    return edit(
        s,
        "                        resp.status == 400\n",
        "                        not route and resp.status == 400\n",
    )


PATCH = {
    "/app/main.py": patch_main,
    "/app/agent/odion_stt.py": patch_stt,
    "/app/agent/odion_tts.py": patch_tts,
    "/app/agent/pre_rvc_features.py": patch_capture,
}


def stage(sources):
    staged = {}
    for name, fn in PATCH.items():
        source = sources[name]
        fingerprint = sha256(source.encode()).hexdigest()
        if fingerprint == BEFORE[name]:
            source = fn(source)
        expected = AFTER[name]
        if name == "/app/agent/pre_rvc_features.py":
            # A check-in itself generates a thinking event. Only new activity
            # should arm the next check-in, never a pause for that generation.
            if sha256(source.encode()).hexdigest() == expected:
                hold = ('            if hold_inactivity(userdata, session):\n'
                        '                state["last_activity"] = time.monotonic()\n')
                source = edit(source, hold + '                state["checked_in"] = False\n', hold)
            expected = "12fa0fc77d5ae1af254b41566f80575fdcd0725e87e43a60f866b701d0d08132"
        if name == "/app/main.py":
            if sha256(source.encode()).hexdigest() == expected:
                source = edit(source, "from agent.salon_agent import SalonAgent",
                              "from agent.wema_turns import WemaAgent as SalonAgent")
            expected = "c687f739f1cc068d01540c13a89e0cffbcf920fc0180a04c66ee7cfb186cab4b"
        if sha256(source.encode()).hexdigest() != expected:
            raise ValueError(f"Unverified Wema speech module {name}")
        compile(source, name, "exec")
        staged[name] = source
    return staged


def configure(binds, env, profile, verified):
    if profile == "keep":
        profile = env.get("WEMA_SPEECH_PROFILE", "off")
    elif profile == "dual" and not verified:
        raise ValueError("Verify both dedicated Wema voice routes before opting in")
    if profile == "off":
        env.pop("WEMA_SPEECH_PROFILE", None)
        return {}
    if (
        profile not in ("english", "dual")
        or env.get("AGENT_NAME") != "sales-girl-agent-en-wema-exact"
    ):
        raise ValueError("Only the dedicated Wema pre-RVC worker is supported")
    files = {}
    for name in PATCH:
        (src,) = [Path(m.split(":")[0]) for m in binds if m.split(":")[1] == name]
        files[name] = src.read_text()
    env["WEMA_SPEECH_PROFILE"] = profile
    return stage(files)
