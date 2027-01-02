# Wema overlay release

`wema-main` is the separate Wema pre-RVC voice worker. Its voice, DeepFilter,
pVAD, speaker-shadow mounts and runtime environment must be retained.
The normal Lagos workflow deploys a different Compose worker.

After promoting reviewed changes through dev, staging and main, manually run
`Deploy Wema voice overlay` from main with `verify_only=false`. The workflow
archives that exact revision, builds on the current Wema image, and patches the
two entrypoint branches to attach the existing two-phase PasskeyFlow and tool
progress hooks. Unknown entrypoints fail before stopping a container.

The release waits for Wema calls to finish, preserves the entire container
configuration, replaces the main-module and inactivity-module binds and image, and retains the
previous container for rollback. Failed health checks restore it automatically.
The private previous-container snapshot contains environment credentials and
stays mode 600 in the server release directory; do not download or commit it.

Passkey requests and proofs use `attentive.fido2.v1`, targeted to the sole caller.
A spoken confirmation only starts the device ceremony. The connector executes
only after the matching caller supplies a proof, under the same session and
operation. The model cannot provide device credential fields. Closing the call
invalidates pending approval. A short acknowledgement starts the tool stage;
one delayed update covers slow tools and stops before the Face ID wait.

The Wema inactivity watcher reads the bridge's real tool, connector and device
approval state, as well as the session's thinking state. Those waits reset its
quiet clock, preventing a check-in or hangup while the caller waits for work.
Slow work gets one progress sentence after 10 seconds. Actual caller inactivity
gets at least 10 seconds before a check-in and 30 more before closure. The model
is told that the application owns the working messages, so it should continue
with the result or required confirmation instead of echoing an acknowledgment.
Number collection, input noise processing and speaker gating are preserved.

For the Wema development demo only, select `dev_transaction_demo=true` in the manual
workflow, or deploy with `--transaction-demo on` (`--airtime-demo` remains an alias).
The release validates that the approved Wema sandbox executor is enabled. After
a matching device proof for a prepared operation, airtime, data and transfers
complete locally. The worker speaks the confirmation and asks “Is there
anything else you’d like me to do for you?” in one utterance. Pending and
unknown results keep their original outcome message. No financial write
is submitted in this mode, and previous bank journals are preserved. Cancelled,
expired or unmatched approval cannot complete a demo operation. The bank currently
exposes Airtime and Transfer ceremonies; the data demo explicitly reuses Airtime.
This does not implement a production data executor or enable real transfers.
An unconfigured worker defaults off. The workflow preserves existing flags. Disable with `--transaction-demo off` before
production. `WEMA_DEV_AIRTIME_DEMO` is retained as a compatibility setting.

The initial acknowledgment plays concurrently with preparation instead of
delaying the HTTP request. The approval-setup request also gets a progress
update after 10 seconds, and logs its HTTP duration. Once the native sheet is
open, the model waits for the application outcome rather than speaking a stale
approval instruction over the device response.

Caller context is taken from the job, job-room, room and participant metadata,
with customer binding preserved. The SDK's targeted session-context phone fills
a missing phone; it cannot change the server-bound customer. Operator customer,
phone, alternate-line and account defaults are no longer used by this Wema path.
A per-call read-only balance preload runs alongside the greeting. All owned
accounts and balances update the agent's prompt; the preferred source is the
SDK-selected owned NGN account, or the highest available NGN balance when no
eligible account was supplied. Foreign-currency accounts remain
available as context but are not eligible for NGN purchases or transfers. Stale
or unowned profile accounts are discarded. Tool execution still checks ownership
and funds. Nothing is cached between customers.
Preparation automatically supplies the preferred NGN account when the model
omits a source account, preserving any explicit selection. This prevents the
connector's all-currency numeric-balance default from selecting a foreign account.

Wema has a scripted opening, avoiding first-turn LLM generation. Completed audio
is cached in the container under a key containing text, business, agent, voice,
owner, language, seed and runtime voice options. Repeat calls reuse that audio.
Interrupted synthesis is never cached, corrupted cache falls back to synthesis,
and the text is added to chat once so the model does not introduce itself again.
The first call for a voice still synthesizes it. This improves the worker/audio
portion of startup; SDK API bootstrap latency is measured separately.

## Optional English Nneka speech profile

Use **Deploy Wema voice overlay** on a reviewed main revision. Start with
`verify_only=true` and leave `dev_transaction_demo=keep` to preserve both
transaction flags. Preflight fingerprints all four private overlay files for an
enabled profile. Unknown contents stop the release before the idle check.
A real release also runs the offline speech tests in the new image with the
candidate mounts, without restarting a live worker first.

| Speech profile | Behavior |
|---|---|
| `keep` | Preserve the previous mode. An unconfigured worker remains off. |
| `off` | Disable the new session gates. Existing calls drain before deployment. |
| `english` | Use English batch recognition and two local synthesis slots at the existing voice endpoint. Uses no custom routing header. |
| `dual` | Use three fast slots and two base slots. Requires `dual_verified=true` after verifying both routes. |

Only the dedicated Wema dispatch, Wema business, configured agent, English
language, Nneka voice, Qwen3-ASR and Qwen3-TTS Base 24 kHz on the operator's
gateway qualify. Wema's existing account and device approval logic, DeepFilter,
pVAD, speaker checks and greeting cache stay in place. A different voice,
language, model or endpoint keeps its prior behavior.

The speech boundary uses a 0.45 Silero activation threshold and 350 ms silence.
Number capture uses 750 ms silence, a 1.8 s partial-digit flush and a 30 s
capture window. English retains the existing ten-digit threshold. The SDK
endpointing range is 500–1,200 ms. At most one interim recognition runs per
utterance plus an English final. A 2.5 s final timeout or empty final replays
the utterance once via realtime ASR. Audio reaching 25 seconds switches the
stream to realtime. The Wema context vocabulary stays in the request.

TTS uses 40 ms PCM frames, a 200 ms initial buffer, four initial codec frames
on the first fast slot (the first base slot in English mode) and ten on the
rest. File locks in a private container directory serialize concurrent workers.
They do not coordinate multiple hosts. An eight-second queue timeout falls back
to normal synthesis. In dual mode only, the header `X-Odion-Speech-Route`
selects `wema-nneka-v1` or `wema-nneka-base-v1`. A pre-audio 400, 429, 502,
503 or 504 gets one retry on the original route. No private header is forwarded
on redirects. The profile does not add retries for interrupted PCM.

Before dual mode, provision the correct Nneka voice on both engines, restrict
the two header values to the Wema source and route, and prove distinct upstream
destinations in gateway logs plus non-silent 24 kHz audio. An HTTP 200 alone
may be the original backend. Check capacity jointly with every other tenant.
A worker release alone cannot enable the stateful waveform decoder on the NPU.

Run the same profile with `verify_only=false` after reviewing preflight.
Check for the profile activation event, ASR final timings, speech-slot waits,
and actual routes, then test the opening, number pauses, interruption, language
and voice overrides, device approval and hangup using an approved test account.
Select `off` to disable. The existing previous-container backup supports full
restoration. Keep private runtime overlays and credentials out of Git.

## Wema SAW language model

Select `use_maas=true` with `use_gemini=false` to run both languages on
`deepseek-v4.1-flash-1214` at the Huawei Asia Pacific Singapore v2 endpoint.
The worker uses its OpenAI-compatible adapter with thinking off. Deployment
reads the existing Odion Lagos voice MaaS key on the host, validates its
origin and checks streaming in an isolated process before draining calls.
No MoMo container, credential or routing changes are involved. Run first
with `verify_only=true`, then false. Keep speech and demo settings unchanged.
Both model switches off preserve the current provider. Use the Gemini switch
alone to restore Vertex.

Use the manual main workflow with `use_gemini=true` and verify first. The
default preserves the current provider. Gemini uses the pinned worker's native
Google plugin, global Vertex gemini-3.5-flash-lite for both language settings,
and no second model. The dedicated wema-saw-vertex identity has only prediction
permission in odion-momo, which shares billing and quota. Provision its JSON
at /opt/attentive/wema-secrets/vertex.json (root only, mode 600) on the Lagos
app host. Never add it to a release or image. A synthetic streaming check runs
before draining calls. Repeat with verify_only=false to apply. Keep speech and
demo inputs unchanged. Restore the retained previous container after draining
calls for rollback. The December 13 container requires funded DeepSeek access.

## Transfer and device feedback

The Wema tool hooks check caller messages for the destination bank, ten
recipient digits and an explicit matching amount before preparation. Unclear
amounts or currencies need clarification. Airtime and data defaults are
unchanged. SAW can resolve Wema/ALAT directly using the connector's scoped
035 mapping. The connector still verifies the recipient and funds. Optional
directory requests have a two-second budget and stop after a failure for the
call. No transfer is retried automatically.

On a new device ceremony the worker queues the Face ID instruction once and
suppresses the model's automatic post-tool response. The bridge speaks the
actual outcome. Keep the Wema worker's passkey and demo flags unchanged.

The Wema worker's LiveKit 1.9.1 ToolResult keeps the operation ID in history
without requesting a generated readback. Speak the reviewed preview directly,
with the last four recipient and source digits individually. A missing or
mismatched preview must not leave an executable transfer.

## Speech continuity and observation

In the English profile, a trailing incomplete “I want to buy” waits up to
1.8 seconds for the next final. Interpret “time” as airtime only in a purchase
context. A plain clock question never triggers a purchase. Voice activity and
pending final recognition hold the inactivity timer. Transfer checks can
look back across short contact checks and account or bank fragments within
the current request. New amounts, corrections and currency conflicts take
precedence. An explicit amount and a verified preview are still required.

The bridge samples LiveKit audio counters every five seconds. Compare
[WEMA_MEDIA] inbound and outbound packet deltas with input RMS, ASR finals
and LiveKit sender reports. A flat count alone may reflect silence suppression.
These counters cannot measure device speaker playout. Check phone route,
session interruptions and app lifecycle on the device. Never unmute a caller
automatically or use a call recording for this check.

## Saved transfers

On the SAW demo the runtime adds wema_prepare_saved_transfer beside the
configured transfer tool. Only the current SDK participant can supply the
bound CIF through the existing caller context. The worker makes a read-only
GET /api/Beneficiary/GetAllBeneficiaries/{cif} on the connector's documented
development transfer origin. Never use bills B4, a default profile, a model
supplied CIF, or frequent recipients as the saved list. No list is persisted
or returned to the model. Lookup by name is distinct from entering digits.

Ask for clarification on multiple matches and for the account and bank if
unavailable. Prepare a unique saved NGN destination with the existing connector
and check the bank code, account and verified account name before readback.
Require the caller's explicit amount and preserve confirmation, passkey
approval and demo-only completion. The SDK needs no new request fields.

For other banks the general T4 directory can time out. Only in the SAW
sandbox, use the bank code already returned by the saved transfer service,
a fresh connector balance/ownership check, and the transfer service's T3
account enquiry. Compare the name, account, code and NGN currency. This
two-minute preview is local to the call. After spoken confirmation start
the same device ceremony. Never submit its ID to a bank execution route.
Wema Bank uses the normal connector preview, including its 035 mapping.

For RVC rooms, verify the single-use dashboard dispatch during attachment,
before the short bootstrap expires. Match the room, participant, business,
agent, caller subject and customer ID on each lookup. Public web contacts
(email or normalized phone), missing or conflicting identity and defaults
cannot authorize lookup. Direct SDK calls retain their SDK metadata check.

The Wema English worker routes short amount answers and first-person
corrections for a matched payee through the saved-transfer tool. The model
cannot read a substitute confirmation. Currency conflicts and reported
speech require a fresh answer. Repeating an amount renews the verified
preview and invalidates the prior operation. Approval still requires a
fresh affirmative answer, the bound caller and device proof.

## Call safeguards

Use the signed caller context for saved names. List names in groups of
three on explicit request. Do not send the account list to the LLM or use
transaction history to infer recipients. Recheck the list on selection.
Exact matches take precedence. A spelling suggestion is a question only.
Bind approval of the name to the current caller and recipient, expire it
and require separate approval after the independent bank preview.

For airtime and data, speak only the last four digits of each number.
Filter repeats of the agent's questions without discarding corrections.
Keep the 10-second check-in and 30-second post-check-in grace period.
The check-in's own model activity must not reset the check-in flag.

## Full local greeting

Deploy the worker before enabling the iOS resource. The inbound SAW worker
probes the sole caller over attentive.opening.v2. Only a successful full
playback can send ready. The worker adds its own fixed assistant greeting
to both session and model history, sends listening and skips spoken output.
The SDK publishes its recorded track with the pre-connect flag, so the
worker consumes buffered audio before live frames. Keep pre-connect audio
enabled. Older clients and failed playback use the complete server opening.
Opening messages contain no banking data and confer no authority.
