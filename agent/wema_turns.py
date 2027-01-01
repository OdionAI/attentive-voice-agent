"""Dedicated SAW turn routing. Only the application speaks transfer previews."""
import json
import re
import time
import uuid

from livekit.agents import llm, StopResponse
from agent.wema_names import introduction

from agent import wema_beneficiaries as saved
from agent.salon_agent import SalonAgent
from agent.wema_transfer import ASK_AMOUNT


def followup(bridge, text):
    if bridge.flow.awaiting():
        return None
    if saved.list_intent(text) or (getattr(bridge, "list_page", None) and saved.MORE.fullmatch(text.lower().strip(" .,!?"))):
        return saved.LIST, {}
    choice = getattr(bridge, "name_choice", None)
    if choice and saved.YES.fullmatch(text.lower().strip(" .,!?")):
        if (time.monotonic() < choice[4] and saved.customer(bridge) == choice[0]
                and saved.request_turns(bridge) in (choice[1], choice[1] + [text.lower().strip()])):
            return saved.NAME, dict(choice[2])
    request = bridge.saved_request
    if not request or bridge.flow.awaiting():
        return None
    cif, turns, details, expiry = request
    if time.monotonic() >= expiry or saved.customer(bridge) != cif:
        return None
    answer = text.lower().strip(" .,!?")
    # Preemptive generation can see the new message before session.history.
    # Never write state here. The tool rechecks the final, committed caller turn.
    current = saved.request_turns(bridge)
    if current != turns and current != turns + [text.lower().strip()]:
        return None
    if re.fullmatch(r"(?:yes|yeah|okay|ok|confirm|please|go ahead|proceed|do it|send it)(?:[ ,]+(?:please|go ahead|proceed|do it|send it))?", answer):
        op = bridge.saved_confirmation
        if op and op[0] in bridge.operations and op[1] == cif and time.monotonic() < op[2]:
            return "wema_execute_prepared", {"operation_id": op[0]}
        return saved.NAME, dict(details)
    amount = saved.amount_reply(answer)
    if amount:
        return saved.NAME, dict(details, amount=amount)
    if re.search(r"\b(?:euro[s]?|dollars?|pounds?|gbp|usd|eur|cedis?|he said|she said|they said)\b|[$£€]", answer):
        if not re.search(r"\b(?:cancel|stop|send|pay|transfer|buy)\b", answer):
            return saved.NAME, dict(details)
    return None


def tool_chunk(name, args):
    call = llm.FunctionToolCall(type="function", name=name, arguments=json.dumps(args),
                                call_id="call_" + uuid.uuid4().hex)
    return llm.ChatChunk(id=uuid.uuid4().hex, delta=llm.ChoiceDelta(role="assistant", tool_calls=[call]))


class WemaAgent(SalonAgent):
    async def on_user_turn_completed(self, turn_ctx, new_message):
        await super().on_user_turn_completed(turn_ctx, new_message)
        data = self.session.userdata
        bridge = data.get("_wema_passkey_bridge") if isinstance(data, dict) else None
        if bridge and saved.scoped(data) and saved.echoed(bridge, new_message.text_content or ""):
            raise StopResponse()

    async def llm_node(self, chat_ctx, tools, model_settings):
        data = self.session.userdata
        bridge = data.get("_wema_passkey_bridge") if isinstance(data, dict) else None
        active = bridge and saved.scoped(data)
        last = chat_ctx.items[-1] if active and chat_ctx.items else None
        text = (last.text_content or "") if getattr(last, "role", None) == "user" else ""
        if text and getattr(model_settings, "tool_choice", None) != "none":
            if saved.echoed(bridge, text):
                return
            action = followup(bridge, text)
            if not action and not bridge.flow.awaiting() and saved.customer(bridge):
                action = saved.named_request(text)
                if not action and not bridge.saved_request and not bridge.name_choice:
                    suggestion = introduction(text)
                    if suggestion:
                        yield suggestion
                        return
            if action and any(getattr(getattr(t, "info", None), "name", None) == action[0] for t in tools):
                yield tool_chunk(*action)
                return
        guard = active and ((bridge.saved_request and time.monotonic() < bridge.saved_request[3]) or re.search(r"\b(?:send|transfer|pay)\b", text, re.I))
        suppress = False
        pending = []
        async for part in super().llm_node(chat_ctx, tools, model_settings):
            if suppress:
                continue
            if not guard:
                yield part
            elif getattr(getattr(part, "delta", None), "tool_calls", None):
                # Never stream speculative speech alongside a banking tool.
                yield part.model_copy(update={"delta": part.delta.model_copy(update={"content": None})})
                # Drain the provider stream for metrics, without forwarding extra calls.
                pending.clear()
                suppress = True
            else:
                pending.append(part)
        if not pending:
            return
        speech = "".join(p if isinstance(p, str) else getattr(getattr(p, "delta", None), "content", "") or ""
                         for p in pending)
        if re.search(r"\b(?:go ahead|proceed|confirm|approve|face id|shall i|should i|"
                     r"i (?:can|will|could) (?:send|transfer)|ready to (?:send|transfer)|"
                     r"successfully|money sent|transfer (?:complete|successful))\b", speech, re.I):
            yield ASK_AMOUNT if bridge.saved_request and not bridge.saved_confirmation else (
                "I couldn't verify that transfer. Please repeat the recipient and amount in naira.")
            return
        for part in pending:
            yield part
