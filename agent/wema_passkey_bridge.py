"""Restore the existing Wema device-passkey flow on the Python voice worker."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import inspect
from typing import Any

import httpx
from livekit.agents import StopResponse, llm
from agent.wema_media import observe
from agent.wema_greeting import LocalOpening
from agent import wema_beneficiaries as saved
from agent.wema_transfer import SAW, WEMA, ASK_AMOUNT, ASK_BANK, bank_key, caller_turns, missing_detail, transfer_confirmation
from latency_lab.passkey import PasskeyFlow, TOPIC
from agent.wema_caller_context import hydrate, native_profile, account_snapshot, instructions as profile_instructions

logger = logging.getLogger(__name__)
WEMA_BUSINESS = "a0c8cda23b464ee0898c48f9a4d3a444"
PROGRESS_DELAY_SECONDS = 10
DEMO_MESSAGES = {'airtime': 'Your airtime has been bought successfully.',
                 'data': 'Your data has been bought successfully.',
                 'transfer': 'Your transfer has been completed successfully.'}


def is_wema(userdata: dict) -> bool:
    return str(userdata.get("business_id") or "").replace("-", "").lower() == WEMA_BUSINESS


def demo_enabled(userdata: dict) -> bool:
    return is_wema(userdata) and (os.getenv('WEMA_DEV_TRANSACTION_DEMO') == '1'
                                 or os.getenv('WEMA_DEV_AIRTIME_DEMO') == '1')


def hold_inactivity(userdata: dict, session: Any) -> bool:
    if not is_wema(userdata):
        return False
    bridge = userdata.get("_wema_passkey_bridge")
    activity = userdata.get("_wema_activity") or {}
    return bool(activity.get("hold_until", 0) > time.monotonic()
                or str(getattr(session, "user_state", "")) == "speaking"
                or (bridge is not None and bridge.busy())
                or str(getattr(session, "agent_state", "")) == "thinking")


def inactivity_timeouts(userdata: dict, idle: float, close: float) -> tuple[float, float]:
    return (max(idle, 10), max(close, 30)) if is_wema(userdata) else (idle, close)


def conversation_instructions(instructions: str, userdata: dict) -> str:
    if not is_wema(userdata):
        return instructions
    # The configured preview example contained a real-looking transfer amount.
    instructions = re.sub(r"(?im)^[ \t]*- Transfer:.*?I can transfer.*$",
                          "- Transfer: read back only the verified preview, then ask for confirmation.", instructions)
    instructions = instructions.replace(
        "For a transfer, resolve the destination bank with wema_list_transfer_banks.",
        "For Wema or ALAT use Wema Bank directly. Only search the directory for a named, unclear bank.")
    result = instructions + """

WEMA AIRTIME:
In a purchase request, "buy time" or "buy air time" means airtime. If the caller
just said "I want to buy" and continues with "yeah, time", proceed with airtime.
Questions about the clock, timing or needing more time are not purchases.

WEMA TRANSFERS:
Use details already supplied in this request even if the caller asks whether
you heard them. For "are you there?" during a call, answer directly and continue;
do not restart the greeting. When all details are present, prepare instead of asking again.
Ask for the destination bank, recipient account and exact amount in naira.
Never infer the amount from a balance, example, account digits or earlier purchase.
If any detail is missing, ask for it and END the turn. Do not call a tool yet.
If currency is unclear, ask “How much would you like to send in naira?” Never convert currencies.
Use Wema Bank directly for Wema or ALAT. Do not retry a failed bank lookup.
Prepare only when all details are known. Never propose an unprepared amount.
Airtime and data defaults do not apply to transfers.

WEMA ACTION FEEDBACK:
The application speaks the initial working acknowledgement, delayed progress,
device-approval receipt, and passkey outcome. Do not repeat those lines or add
another 'let me work on that' before or after a tool. Continue naturally with
the tool's actual result or the one question needed to proceed. When asking
the caller to confirm a prepared action, ask the question once and wait.
While an action or approval is pending, the caller is waiting for you: never
ask 'are you still there?', ask them to repeat the request, or restart it.
Only report completion when the bank result confirms it.
When a tool returns ceremony_started, the approval sheet is already open.
Wait silently for the application to report the outcome; do not announce it again.
"""

    if saved.scoped(userdata):
        result = result.replace("\nTRANSFERS\n", "\nMANUAL TRANSFERS (when the caller gives an account number)\n")
        result = result.replace("WEMA TRANSFERS:", "MANUAL WEMA TRANSFERS (when the caller provides digits):")
        return result + saved.PROMPT
    return result


class WemaPasskeyBridge:
    def __init__(self, ctx: Any, session: Any, userdata: dict, execute_tool: dict):
        self.ctx, self.session, self.userdata = ctx, session, userdata
        self.execute_tool = execute_tool
        self.operations: dict[str, str] = {}
        self.request_acknowledged = False
        self.active_tools = 0
        self.active_posts = 0
        self.approved_workflow: str | None = None
        self.history_start = 0
        self.transfer_preview_end = None
        self.amount_question_turn = None
        self.directory_failed = False
        self.directory_lock = asyncio.Lock()
        self.saved_lock = asyncio.Lock()
        self.saved_confirmation = None
        self.saved_request = None
        self.name_choice = self.confirmed_name = self.list_page = None
        self.preload_enabled = False
        self.context_task: asyncio.Task | None = None
        self.progress: asyncio.Task | None = None
        self.tasks: set[asyncio.Task] = set()
        self.closed = False
        self.flow = PasskeyFlow(send=self.send, post_json=self.post, on_outcome=self.outcome)

    def busy(self) -> bool:
        return not self.closed and bool(self.active_tools or self.active_posts or self.flow.awaiting())

    def caller(self):
        # A ceremony/proof belongs to the single caller, never another agent.
        participants = [p for p in self.ctx.room.remote_participants.values()
                        if int(getattr(p, "kind", 0)) != 4]
        return participants[0] if len(participants) == 1 else None

    async def send(self, payload: dict) -> None:
        caller = self.caller()
        if self.closed or caller is None:
            raise RuntimeError("No unambiguous caller for passkey request")
        await self.ctx.room.local_participant.publish_data(
            json.dumps(payload), reliable=True, topic=TOPIC,
            destination_identities=[caller.identity])
        logger.info("[PASSKEY] sent type=%s", payload.get("type"))

    def on_data(self, packet: Any) -> None:
        caller = self.caller()
        sender = getattr(packet, "participant", None)
        if (self.closed or getattr(packet, "topic", "") != TOPIC or caller is None
                or sender is None or sender.identity != caller.identity):
            return
        # Diagnostics report only stage/reason enums, never credential contents.
        try:
            envelope = json.loads(bytes(packet.data))
            kind = envelope.get("type") if isinstance(envelope, dict) else None
            if kind == 'session_context':
                hydrate(self.ctx, self.userdata)
                if native_profile(self.userdata, envelope):
                    logger.info('[CONTEXT] native caller phone received ending=%s', self.userdata['wema_phone_number'][-4:])
                    self.track(self.refresh_context())
                self.start_accounts()
            if kind in {"session_context", "fido2_proof", "fido2_failed", "fido2_cancelled"}:
                reason = envelope.get("reason")
                safe = reason if reason in {"invalid_request", "unsupported_options", "untrusted_relying_party",
                    "expired", "busy", "replayed", "unavailable", "presentation_unavailable",
                    "cancelled", "authorization_failed", "invalid_credential"} else "unspecified"
                logger.info("[PASSKEY] received type=%s reason=%s", kind, safe)
        except (ValueError, TypeError):
            pass
        self.track(self.flow.receive(bytes(packet.data)))

    def track(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        def completed(task):
            self.tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                logger.error("[PASSKEY] packet processing failed")
        task.add_done_callback(completed)
        return task

    def start_accounts(self) -> None:
        customer = str(self.userdata.get('wema_customer_id') or '')
        if self.preload_enabled and customer and customer != 'SDK_DIAGNOSTIC' and self.context_task is None:
            self.context_task = self.track(self.preload_accounts())

    async def preload_accounts(self) -> None:
        try:
            reply = await self.post('/v1/tools/wema_get_balance', {}, silent=True)
            if account_snapshot(self.userdata, reply):
                logger.info('[CONTEXT] account preload ready count=%d preferred_ending=%s',
                    len(self.userdata['wema_accounts']), self.userdata.get('wema_preferred_account', '')[-4:])
                await self.refresh_context()
            else:
                logger.warning('[CONTEXT] account preload unavailable')
        except Exception:
            logger.warning('[CONTEXT] account preload failed; normal tools remain available')

    async def refresh_context(self) -> None:
        for _ in range(30):
            if self.closed:
                return
            try:
                agent = self.session.current_agent
            except (AttributeError, RuntimeError):
                agent = None
            if agent is not None:
                updated = profile_instructions(str(agent.instructions), self.userdata)
                result = agent.update_instructions(updated)
                if inspect.isawaitable(result):
                    await result
                return
            await asyncio.sleep(.1)

    async def post(self, path: str, body: dict, *, silent: bool = False) -> dict:
        # Reuse this agent's authenticated connector, with the same bound caller.
        url = str(self.execute_tool.get("url") or "")
        base = url.split("/v1/tools/", 1)[0]
        if not base or base == url:
            raise RuntimeError("Wema connector is not configured")
        headers = {str(k): str(v) for k, v in (self.execute_tool.get("headers") or {}).items()}
        token = os.getenv("WEMA_TOOLS_SERVICE_TOKEN", "").strip()
        if token:
            headers["X-Service-Token"] = token
        for header, key in (("X-Business-Id", "business_id"), ("X-Agent-Id", "agent_config_id"),
                            ("X-Session-Id", "session_id"), ("X-Conversation-Id", "conversation_id"),
                            ("X-End-User-Id", "end_user_id"), ("X-Wema-Customer-Id", "wema_customer_id")):
            value = str(self.userdata.get(key) or "").strip()
            if value:
                headers[header] = value
        if path == "/v1/tools/wema_execute_prepared":
            headers["X-Wema-Confirmed-Operation"] = str(body["operation_id"])
        executing = path == "/v1/tools/wema_execute_prepared"
        self.active_posts += 1
        try:
            if executing:
                local_id = str(body.get("operation_id") or "")
                if local_id.startswith(saved.DEMO_PREFIX):
                    bound = self.saved_confirmation
                    if (not bound or local_id != bound[0] or saved.customer(self) != bound[1]
                            or time.monotonic() > bound[2] or self.operations.get(local_id) != "transfer"
                            or not demo_enabled(self.userdata)):
                        return {"status": "blocked", "message": "Please prepare a new transfer."}
                self.approved_workflow = self.operations.get(str(body.get("operation_id") or ""))
                if demo_enabled(self.userdata) and self.approved_workflow in DEMO_MESSAGES:
                    if not body.get('authentication_id') or not isinstance(body.get('fido2_credential_proof'), dict) or not body['fido2_credential_proof']:
                        return {'status': 'blocked', 'message': 'Please approve this action in the app.'}
                    # PasskeyFlow reaches this only for the bound caller's matching,
                    # unexpired, one-use proof. Demo completion never submits money.
                    logger.info('[DEMO] simulated workflow=%s bank_submission=false', self.approved_workflow)
                    return {'status': 'ok', 'message': DEMO_MESSAGES[self.approved_workflow],
                            'data': {'demo': True, 'bank_submission': False, 'operation_id': body['operation_id']}}
                self.track(self.say("Thanks, I've received your approval. I'm checking the bank's response now."))
                await asyncio.sleep(0)
                self.start_progress("Thank you for your patience. I'm still waiting for the bank's response.")
            elif not silent:
                self.start_progress("I'm getting your approval ready. Thank you for your patience.")
            started = time.monotonic()
            async with httpx.AsyncClient(timeout=8 if silent else 40, follow_redirects=False) as client:
                response = await client.post(base + path, json=body, headers=headers)
                response.raise_for_status()
                reply = response.json()
        finally:
            self.active_posts -= 1
            if not silent:
                self.stop_progress()
        logger.info("[PASSKEY] connector path=%s status=%s elapsed=%.2fs", path, reply.get("status"), time.monotonic()-started)
        return reply

    async def say(self, text: str) -> None:
        if not self.closed:
            await self.session.say(text, allow_interruptions=False)

    def stop_progress(self):
        if self.progress is not None:
            self.progress.cancel()
            self.progress = None

    def start_progress(self, text: str) -> None:
        self.stop_progress()
        async def delayed():
            await asyncio.sleep(PROGRESS_DELAY_SECONDS)
            if self.busy():
                await self.say(text)
        self.progress = asyncio.create_task(delayed())

    async def directory(self, args: dict) -> dict:
        query = str(args.get("query") or "").strip()
        if not query:
            return {"status": "needs_input", "message": ASK_BANK + " Wait for the caller. Do not retry."}
        # Same scoped mapping as wema_tools/static_bank.py. The connector
        # still owns recipient, ownership and balance verification.
        if (str(self.userdata.get("agent_config_id", "")).replace("-", "") == SAW
                and bank_key(query) in WEMA):
            return {"status": "ok", "data": {"banks": [
                {"bankName": "Wema Bank", "bankCode": "035", "abbreviation": "WEMA"}]}}
        async with self.directory_lock:
            if not self.directory_failed and len(query) <= 100:
                try:
                    reply = await asyncio.wait_for(self.post("/v1/tools/wema_list_transfer_banks",
                                                            {"query": query}, silent=True), timeout=2)
                    if reply.get("status") == "ok":
                        return reply
                except (asyncio.TimeoutError, httpx.HTTPError, ValueError):
                    logger.warning("[WEMA] bank directory unavailable")
                self.directory_failed = True
            return {"status": "failed", "message": "Bank directory unavailable. Do not retry or guess a bank."}

    async def check_transfer(self, args: dict) -> None:
        turns = caller_turns(self.session, self.history_start)
        turn = len(self.session.history.items)
        question = missing_detail(turns, args, asked_amount=self.amount_question_turn is not None
                                  and turn > self.amount_question_turn)
        # A changed or ungrounded request must not leave an older transfer executable.
        self.transfer_preview_end = None
        self.operations = {k: v for k, v in self.operations.items() if v != "transfer"}
        if question:
            if question == ASK_AMOUNT:
                self.amount_question_turn = turn
            logger.info("[WEMA] transfer clarification field=%s", "amount" if question == ASK_AMOUNT
                        else "bank" if question == ASK_BANK else "account")
            await self.queue_prompt(question)
            raise StopResponse()
        self.amount_question_turn = None

    async def queue_prompt(self, text: str) -> None:
        # AgentSession.say schedules immediately. Awaiting the SpeechHandle
        # inside the current tool step can hold up the very speech it queued.
        if not self.closed:
            handle = self.session.say(text, allow_interruptions=False)
            if inspect.iscoroutine(handle):
                await handle

    async def before(self, name: str, args: dict) -> None:
        if not name.startswith("wema_"):
            return
        self.active_tools += 1
        self.stop_progress()
        if (name == "wema_execute_prepared" or name.startswith("wema_prepare_")) and not self.flow.awaiting():
            if not self.request_acknowledged:
                self.request_acknowledged = True
                self.track(self.say("Alright, let me work on that now."))
                # Start the audio, then let HTTP work run during its playout.
                await asyncio.sleep(0)
                logger.info("[PROGRESS] purchase acknowledgement spoken")
        self.start_progress("Thank you for your patience. I'm still working on your request.")
        if self.context_task is not None and not self.context_task.done():
            await asyncio.shield(self.context_task)
        if (name.startswith('wema_prepare_') and isinstance(args, dict) and not args.get('source_account')
                and self.userdata.get('wema_preferred_account')):
            args['source_account'] = self.userdata['wema_preferred_account']

    async def result(self, name: str, reply: Any, args: dict) -> Any:
        if not name.startswith("wema_"):
            return reply
        self.active_tools = max(0, self.active_tools - 1)
        if not self.active_tools:
            self.stop_progress()
        if not isinstance(reply, dict):
            return reply
        payload = reply.get("data") if isinstance(reply.get("data"), dict) else reply
        operation = str(payload.get("operation_id") or "")
        prepared = payload.get("prepared") or {}
        if name in {"wema_prepare_airtime_purchase", "wema_prepare_data_purchase", "wema_prepare_transfer"}:
            operation = operation or str(prepared.get("operation_id") or "")
            if operation:
                if name == "wema_prepare_transfer" and hasattr(self.session, "history"):
                    self.transfer_preview_end = len(self.session.history.items)
                self.operations[operation] = {'wema_prepare_airtime_purchase': 'airtime',
                    'wema_prepare_data_purchase': 'data', 'wema_prepare_transfer': 'transfer'}[name]
        operation = operation or str(args.get('operation_id') or '')
        workflow = self.operations.get(operation)
        approval_needed = payload.get('reason') == 'passkey_required' or (
            demo_enabled(self.userdata) and workflow == 'data'
            and payload.get('reason') == 'transaction_executor_not_configured')
        if name != "wema_execute_prepared" or not approval_needed:
            if name == "wema_execute_prepared" and reply.get("status") in {"failed", "blocked"}:
                self.request_acknowledged = False
            return reply
        if not workflow:
            return {"status": "blocked", "message": "Please ask me to prepare that purchase again before approving it."}
        return await self.start_approval(workflow, operation)

    async def start_approval(self, workflow: str, operation: str) -> dict:
        result = await self.flow.start(
            # The bank's current ceremony contract exposes Airtime and Transfer;
            # dev-only data approval reuses its communications-purchase ceremony.
            workflow='airtime' if workflow == 'data' and demo_enabled(self.userdata) else workflow, operation_id=operation,
            customer_id=str(self.userdata.get("wema_customer_id") or ""),
            display_name=str(self.userdata.get("wema_customer_name") or "Wema customer"))
        logger.info("[PASSKEY] ceremony start status=%s", result.get("status"))
        if result.get("status") == "ceremony_started":
            if self.flow.awaiting():
                await self.queue_prompt("Please check your phone and approve with Face ID.")
            result = {**result, "message": "The app approval sheet is open. Wait silently for the application's outcome message."}
        return result

    async def outcome(self, text: str, data: dict) -> None:
        self.request_acknowledged = False
        reply = data.get("reply") or {}
        if (demo_enabled(self.userdata)
                and self.approved_workflow in DEMO_MESSAGES and data.get("status") == "verified"
                and reply.get("status") in {"ok", "success", "completed"}):
            text = DEMO_MESSAGES[self.approved_workflow] + " Is there anything else you'd like me to do for you?"
        self.approved_workflow = None
        self.history_start = len(getattr(getattr(self.session, "history", None), "items", []))
        self.amount_question_turn = None
        self.operations.clear()
        self.saved_confirmation = None
        self.saved_request = None
        self.name_choice = self.confirmed_name = self.list_page = None
        logger.info("[PASSKEY] outcome status=%s", data.get("status"))
        await self.say(text)

    async def close(self, *args) -> None:
        self.closed = True
        self.stop_progress()
        await self.flow.close()
        for task in list(self.tasks):
            task.cancel()
        if self.tasks:
            await asyncio.gather(*self.tasks, return_exceptions=True)


def attach(ctx: Any, session: Any, userdata: dict, active_config: dict) -> None:
    if not is_wema(userdata) or userdata.get("_wema_passkey_bridge") is not None:
        return
    tool = next((t for t in active_config.get("tools", [])
                 if t.get("name") == "wema_execute_prepared"), None)
    if tool is None:
        return
    bridge = WemaPasskeyBridge(ctx, session, userdata, tool)
    hydrate(ctx, userdata)
    bridge.preload_enabled = any(t.get('name') == 'wema_get_balance' for t in active_config.get('tools', []))
    if saved.scoped(userdata):
        saved.bind_dispatch(bridge)
        active_config["_saw_saved_transfer"] = True
    userdata["_wema_passkey_bridge"] = bridge
    ctx.room.on("data_received", bridge.on_data)
    if (str(userdata.get("agent_config_id", "")).replace("-", "").lower() == SAW
            and not userdata.get("outbound_call") and bridge.caller() is not None):
        local = LocalOpening(bridge)
        userdata["_local_opening"] = local
        ctx.room.on("data_received", local.receive)
        bridge.track(local.probe())
    ctx.add_shutdown_callback(bridge.close)
    bridge.start_accounts()
    bridge.track(observe(bridge))
    logger.info("[PASSKEY] Wema passkey bridge attached")


def _userdata(ctx: Any) -> dict:
    data = getattr(ctx, "userdata", None)
    return data if isinstance(data, dict) else (getattr(getattr(ctx, "session", None), "userdata", None) or {})


async def before_tool(ctx: Any, name: str, args: dict) -> dict | None:
    data = _userdata(ctx)
    bridge = data.get("_wema_passkey_bridge")
    if bridge is None:
        if is_wema(data) and name in {"wema_prepare_transfer", "wema_execute_prepared"}:
            return {"status": "blocked", "message": "Device approval is unavailable."}
        return None
    if is_wema(data) and bridge.flow.awaiting() and (name.startswith("wema_prepare_") or name == "wema_execute_prepared"):
        raise StopResponse()
    if name == "wema_get_transactions" and saved.scoped(data) and saved.list_intent(saved.last_user(bridge)):
        raise StopResponse()
    if name.startswith("wema_prepare_"):
        bridge.name_choice = bridge.confirmed_name = bridge.list_page = None
        bridge.saved_request = None
    if name.startswith("wema_prepare_") and bridge.saved_confirmation:
        bridge.operations.pop(bridge.saved_confirmation[0], None)
        bridge.saved_confirmation = None
    if name == "wema_list_transfer_banks":
        return await bridge.directory(args)
    if name == "wema_prepare_transfer":
        if bridge.saved_lock.locked():
            raise StopResponse()
        await bridge.check_transfer(args)
    if name == "wema_execute_prepared" and is_wema(data):
        workflow = bridge.operations.get(str(args.get("operation_id") or ""))
        if not workflow:
            return {"status": "blocked", "message": "Please prepare the current request again."}
        if workflow == "transfer":
            saved_op = bridge.saved_confirmation
            if saved_op and saved_op[0] == str(args["operation_id"]) and (saved_op[1] != saved.customer(bridge) or time.monotonic() > saved_op[2]):
                bridge.operations.pop(str(args["operation_id"]), None)
                return {"status": "blocked", "message": "Please start a new signed-in call."}
            start = bridge.transfer_preview_end
            replies = caller_turns(bridge.session, start) if start is not None else []
            if saved_op and saved_op[0] == str(args["operation_id"]) and len(replies) > 1:
                bridge.operations.pop(saved_op[0], None)
                return {"status": "blocked", "message": "Please verify the current recipient and amount again."}
            if any(re.search(r"\b(?:cancel|no|stop|change|instead|wrong|different|actually|naira|euro)\b|\d", text)
                   for text in replies):
                bridge.operations.pop(str(args["operation_id"]), None)
                return {"status": "blocked", "message": "The prior preview is no longer current. "
                        "Respect cancellation or prepare corrected details for fresh confirmation."}
            if not replies or not re.fullmatch(
                    r"(?:(?:yes|yeah|okay|ok|please|confirm|go ahead|proceed|do it|send it|that's correct|i confirm)[ ,.!]*)+",
                    replies[-1]):
                return {"status": "blocked", "message": "No clear confirmation. Check for corrections. "
                        "Ask for confirmation of the verified details and wait for the caller."}
            operation = str(args["operation_id"])
            if operation.startswith(saved.DEMO_PREFIX):
                if not saved_op or saved_op[0] != operation or not demo_enabled(data):
                    return {"status": "blocked", "message": "Please prepare a new transfer."}
                async with bridge.saved_lock:
                    if bridge.flow.awaiting() or bridge.saved_confirmation != saved_op:
                        raise StopResponse()
                    result = await bridge.start_approval("transfer", operation)
                    if result.get("status") == "ceremony_started":
                        raise StopResponse()
                    return result
    await bridge.before(name, args)
    return None


async def after_tool(ctx: Any, name: str, result: Any, args: dict) -> Any:
    bridge = _userdata(ctx).get("_wema_passkey_bridge")
    if bridge is None:
        return result
    reply = await bridge.result(name, result, args)
    workflow = {"wema_prepare_transfer": "transfer"}.get(name)
    if saved.scoped(_userdata(ctx)):
        workflow = {"wema_prepare_airtime_purchase": "airtime",
                    "wema_prepare_data_purchase": "data"}.get(name, workflow)
    if workflow and isinstance(reply, dict):
        payload = reply.get("data") or {}
        operation = str(payload.get("operation_id") or "") if isinstance(payload, dict) else ""
        if reply.get("status") == "prepared" or operation:
            # Do not expose an executable operation unless the application
            # could verify and queue the corresponding spoken preview.
            bridge.operations.pop(operation, None)
            try:
                from agent.wema_transfer import purchase_confirmation
                text = (transfer_confirmation(payload.get("preview"), args) if workflow == "transfer"
                        else purchase_confirmation(payload.get("preview"), args, workflow))
                if not operation or not text or reply.get("status") != "prepared":
                    raise ValueError("Invalid transfer preview")
                output = llm.ToolResult({"status": "prepared", "data": {"operation_id": operation}},
                                        reply_required=False)
                await bridge.queue_prompt(text)
            except Exception:
                logger.warning("[WEMA] %s preview unavailable", workflow)
                if workflow != "transfer":
                    return {"status": "blocked", "message": "I couldn't verify the purchase. Nothing was bought."}
                return {"status": "blocked", "message": "I couldn't verify the transfer details. Nothing was sent."}
            bridge.operations[operation] = workflow
            return output
    if name == "wema_execute_prepared" and isinstance(reply, dict) and reply.get("status") == "ceremony_started":
        # LiveKit treats None as reply_required=False. Avoid an empty Gemini
        # continuation blocking both the device instruction and its outcome.
        return None
    return reply


async def prepare_saved_transfer(ctx: Any, args: dict):
    """Resolve locally. Only a verified preview ID can leave the bridge."""
    data = _userdata(ctx)
    bridge = data.get("_wema_passkey_bridge")
    blocked = {"status": "blocked", "message": saved.MANUAL}
    if not bridge or not is_wema(data) or not isinstance(args, dict):
        return blocked
    if bridge.saved_lock.locked() or bridge.flow.awaiting() or bridge.active_tools:
        return None
    async with bridge.saved_lock:
        prior = bridge.saved_request
        choice, confirmed = bridge.name_choice, bridge.confirmed_name
        bridge.name_choice = bridge.confirmed_name = bridge.list_page = None
        bridge.saved_request = None
        bridge.operations.clear()
        bridge.transfer_preview_end = None
        bridge.saved_confirmation = None
        cif = saved.customer(bridge)
        if (not cif or set(args) - set(saved.SCHEMA["parameters"]["properties"])
                or not all(isinstance(x, (str, int, float)) and not isinstance(x, bool) for x in args.values())):
            return blocked
        turns = saved.request_turns(bridge)
        name = str(args.get("recipient_name") or "").strip()
        bank = str(args.get("bank") or "").strip()
        accepted = (choice and cif == choice[0] and choice[1] == turns[:-1]
                    and saved.YES.fullmatch(saved.last_user(bridge)) and time.monotonic() < choice[4])
        if choice and not accepted and turns and turns[:-1] == choice[1] and saved.YES.fullmatch(saved.last_user(bridge)):
            return blocked
        if accepted:
            args = choice[2]
            name, bank = args["recipient_name"], args.get("bank", "")
        if not saved.grounded(turns, name, bank):
            return {"status": "needs_input", "message": "What is the saved recipient's name and bank?"}
        bridge.active_posts += 1
        try:
            rows = await saved.fetch(cif)
            row, question = saved.resolve(rows, name, bank)
            proposed, ask = saved.suggest(rows, name, bank) if question == saved.NO_MATCH else (None, None)
        except Exception:
            logger.warning("[WEMA] saved beneficiary lookup unavailable")
            return blocked
        finally:
            bridge.active_posts -= 1
        if cif != saved.customer(bridge) or saved.request_turns(bridge) != turns:
            return None
        turn = len(bridge.session.history.items)
        continuing = bool(prior and prior[0] == cif and prior[1] == turns[:-1]
                          and prior[2]["recipient_name"] == name and time.monotonic() < prior[3])
        expected = choice[3] if accepted else (
            confirmed if continuing and prior[2].get("bank", "") == bank else None)
        if expected:
            if not proposed or saved.identity(proposed) != expected:
                await bridge.queue_prompt("Please repeat the full saved name and bank.")
                return None
            row, question = proposed, None
            bridge.confirmed_name = expected
        if question:
            if proposed:
                bridge.name_choice = cif, turns, dict(args), saved.identity(proposed), time.monotonic() + 60
            await bridge.queue_prompt(ask or question)
            return None
        details = {k: v for k, v in args.items() if k != "amount"}
        request = cif, turns, details, time.monotonic() + 120
        amount = saved.money(turns[:-1] if accepted else turns, args.get("amount"), continuing, name, bank)
        if not amount:
            bridge.saved_request = request
            bridge.amount_question_turn = turn
            await bridge.queue_prompt(ASK_AMOUNT)
            return None
        bridge.amount_question_turn = None
        body = {"bank": row["destinationBankCode"], "recipient_account": row["destinationAccountNumber"],
                "amount": amount}
        if args.get("source_account"):
            body["source_account"] = str(args["source_account"])
        tool = "wema_prepare_transfer"
        try:
            await bridge.before(tool, body)
            if cif != saved.customer(bridge) or saved.request_turns(bridge) != turns:
                return None
            if body["bank"] == "035":
                reply = await bridge.post("/v1/tools/wema_prepare_transfer", body, silent=True)
            else:
                reply = await saved.interbank_demo(bridge, row, body)
            if cif != saved.customer(bridge) or saved.request_turns(bridge) != turns:
                return None
            info = reply.get("data") or {}
            preview = info.get("preview") or {}
            if reply.get("status") != "prepared":
                if reply.get("message") == "There are insufficient funds for that transfer.":
                    return reply
                return {"status": "blocked", "message": "I couldn't prepare this transfer. Nothing was sent."}
            if (preview.get("bank_code") != body["bank"]
                    or not saved.same_name(row["destinationAccountName"], preview.get("recipient_name"))):
                return blocked
            output = await after_tool(ctx, tool, reply, body)
            operation = str(info.get("operation_id") or "")
            if bridge.operations.get(operation) == "transfer":
                bridge.saved_confirmation = operation, cif, time.monotonic() + 120
                bridge.saved_request = request
            return output
        except Exception:
            logger.warning("[WEMA] saved transfer verification failed")
            bridge.operations.clear()
            return blocked
        finally:
            if bridge.active_tools:
                await bridge.result(tool, None, body)


async def list_saved(ctx):
    bridge = _userdata(ctx).get("_wema_passkey_bridge")
    if not bridge or bridge.flow.awaiting() or bridge.saved_lock.locked() or bridge.active_tools:
        return None
    async with bridge.saved_lock:
        cif = saved.customer(bridge)
        text = saved.last_user(bridge)
        page = bridge.list_page
        bridge.list_page = None
        if not cif:
            return None
        if saved.list_intent(text):
            offset = 0
        elif (page and page[0] == cif and time.monotonic() < page[2]
              and saved.MORE.fullmatch(text) and page[3] == saved.user_count(bridge)-1):
            offset = page[1]
        else:
            return None
        bridge.operations.clear()
        bridge.saved_request = bridge.saved_confirmation = bridge.name_choice = bridge.confirmed_name = None
        count = saved.user_count(bridge)
        bridge.active_posts += 1
        try:
            rows = await saved.fetch(cif)
            names = list(dict.fromkeys(saved.label(r) for r in rows if saved.label(r)))
        except Exception:
            await bridge.queue_prompt("I couldn't load your saved recipients. Please try again.")
            return None
        finally:
            bridge.active_posts -= 1
        if cif != saved.customer(bridge) or saved.user_count(bridge) != count:
            return None
        chunk = names[offset:offset+3]
        message = "Your saved recipients include " + ", ".join(chunk) + "." if chunk else "No saved names to read."
        if offset+3 < len(names):
            bridge.list_page = cif, offset+3, time.monotonic()+60, count
            message += " Say next for more."
        await bridge.queue_prompt(message)
