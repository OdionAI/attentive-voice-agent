# Stanbic private browser test

This is a candidate. No Huawei rollout or production change has occurred.
The December Yinka configuration is version 2, English Odion TTS voice nneka.
No KB or SIP routes were attached. The saved transfer tool is intentionally
excluded. The historical Ava deployment is separate. Never reuse its IDs.
The December worker used 0.55 per verification. Keep the 0.72 guard for
15 seconds after a background mismatch. These thresholds have not been
calibrated for real users.

The issuer maps each unique random invitation to a synthetic tester. Generate
at least 32 random bytes per tester. Keep only comma-separated SHA-256 hex
digests in INVITATION_SHA256. Removing a digest stops future issuance but
does not end an open call. The server issues a 90-second room token on
consent, with one explicit dispatch and microphone publishing. Keep the
issuer accessible only through an authenticated SSH forward. BROWSER_ORIGIN
must equal the local origin, e.g. http://127.0.0.1:18431. Set BROWSER_LIVEKIT_URL
to a browser-reachable private test LiveKit with working ICE. An SSH HTTP
forward alone does not carry WebRTC media.

The worker consumes only private dispatch claims and a mounted configuration.
It skips the shared conversation, billing, recording and tool initialization.
Use distinct new STANBIC_TEST_BUSINESS_ID and STANBIC_VOICE_AGENT_IDS (one
agent UUID) in worker.env and issuer.env. Give both only test LIVEKIT_API_KEY
and LIVEKIT_API_SECRET. Set LIVEKIT_URL and isolated speech and model provider
settings in worker.env. Never copy a shared env file. Supply config.json with
matching business_id, agent_id, instructions, tts_provider, tts_voice_id,
tts_language_scope and tts_language_hint. Confirm the name before creation.
The demo does not support subsequent renaming. Supply only the two ONNX files
in models and the dashboard's livekit-client.umd.js under TEST_DIR.

Build deployment/stanbic/Dockerfile from the exact GitHub revision. The
Compose template requires TEST_DIR and STANBIC_IMAGE pointing to that
immutable build. No existing release workflow targets this project. Do not
invoke shared Lagos, Wema or staging workflows. Before any rollout confirm
the test-only LiveKit, provider credentials, network and tenant assignment.
Use a fresh private-state volume on first deployment. For rollback of a
future test deployment, with the same TEST_DIR and STANBIC_IMAGE, run

```sh
docker compose -p stanbic-yinka-private -f deployment/stanbic/compose.yaml down
```

This preserves the test volume. Never remove shared resources. No cloud
rollback is needed for the local checks.

Browser validation used a local LiveKit server, Chrome synthetic microphone
and a test participant invoking the four tools directly. Three captures,
recognition in a second room, zero balance and exact replay denial passed.
The SQLite write lock serializes competing rooms. A different room can
restart an incomplete enrollment after 15 minutes. Completed profiles lock
after three samples. Exact PCM reuse detection cannot establish liveness.
Real dialogue, interruption, speech providers and cloud deployment remain
unverified. Run python -m unittest discover -s tests from the repo root.
