import asyncio
import json
import os
import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, patch

from livekit.agents import llm
from agent import wema_beneficiaries as saved
from agent.dynamic_tools import build_dynamic_http_tools
from agent.wema_passkey_bridge import (
    WEMA_BUSINESS, WemaPasskeyBridge, before_tool, after_tool, conversation_instructions,
)

ENV = {"WEMA_DEV_TRANSACTION_DEMO": "1", "WEMA_SAVED_TRANSFER_ORIGIN": "https://test.invalid"}
ROW = dict(destinationAccountNumber="0102345678", destinationAccountName="Ada Musa",
           destinationBankCode="035", destinationBankName="Wema Bank", nickName="Sis", currency="NGN")
ARGS = {"recipient_name": "Ada", "amount": "5000"}
PREVIEW = dict(source_account="0000000001", recipient_account=ROW["destinationAccountNumber"],
               recipient_name="MUSA ADA", bank_code="035", bank_name="Wema Bank", amount="5000.00", currency="NGN")
EXEC = "wema_execute_prepared"
PREP = "wema_prepare_transfer"


class SavedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, ENV)
        env.start()
        self.addCleanup(env.stop)
        self.profile = Obj(kind=0, identity="sdk", metadata=json.dumps(
            dict(identity_type="sdk", wema_context={"customer_id": "Rtest"})))
        self.history = llm.ChatContext()
        self.data = dict(business_id=WEMA_BUSINESS, agent_config_id=saved.SAW, wema_customer_id="Rtest",
                         enabled_tool_names=[EXEC, PREP], wema_preferred_account="0000000001")
        self.session = Obj(history=self.history, userdata=self.data, say=AsyncMock())
        self.ctx = Obj(session=self.session, room=Obj(remote_participants={"sdk": self.profile}))
        self.bridge = WemaPasskeyBridge(self.ctx, self.session, self.data, {})
        self.data["_wema_passkey_bridge"] = self.bridge
        self.config = {"_saw_saved_transfer": True, "tools": [
            dict(name=PREP, url="https://test.invalid/v1/tools/"+PREP, description="Prepare transfer")]}
        tools = build_dynamic_http_tools(self.config, pre_hook=before_tool, result_hook=after_tool)
        self.tool = tools[1]
        fetch = patch.object(saved, "fetch", new_callable=AsyncMock, return_value=[ROW])
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)
        self.preview = dict(PREVIEW)
        self.bridge.post = AsyncMock(return_value={"status": "prepared", "data": {
            "preview": self.preview, "operation_id": "op"}})
        output = patch.object(llm, "ToolResult", create=True, side_effect=lambda x, **kwargs: x)
        output.start()
        self.addCleanup(output.stop)

    async def asyncTearDown(self):
        await self.bridge.close()

    def say(self, text):
        self.history.add_message(role="user", content=text)

    async def call(self, **args):
        return await self.tool(ctx=self.ctx, raw_arguments=args or dict(ARGS))

    async def confirm(self):
        return await before_tool(self.ctx, EXEC, {"operation_id": "op"})

    async def test_named_recipient_is_verified_and_still_requires_confirmation(self):
        self.say("Send five thousand naira to Ada")
        result = await self.call()
        self.fetch.assert_awaited_once_with("Rtest")
        self.assertEqual(result, {"status": "prepared", "data": {"operation_id": "op"}})
        self.bridge.post.assert_awaited_once_with("/v1/tools/"+PREP, {
            "bank": "035", "recipient_account": ROW["destinationAccountNumber"],
            "amount": "5000", "source_account": "0000000001"}, silent=True)
        preview = self.session.say.call_args.args[0]
        self.assertIn("MUSA ADA", preview)
        self.assertNotIn(ROW["destinationAccountNumber"], preview)
        self.assertEqual((await self.confirm())["status"], "blocked")
        self.say("yes")
        self.assertIsNone(await self.confirm())

    async def test_exact_nickname_and_followup_amount(self):
        self.say("Buy airtime for five thousand naira")
        self.say("Please send money to Sis")
        await self.call(recipient_name="Sis", amount="5000")
        self.assertEqual(self.session.say.call_args.args[0], saved.ASK_AMOUNT)
        self.bridge.post.assert_not_called()
        self.say("5000")
        self.assertEqual((await self.call(recipient_name="Sis", amount="5000"))["status"], "prepared")

    async def test_two_matches_never_guess(self):
        self.fetch.return_value = [ROW, dict(ROW, destinationAccountName="Ada James",
            destinationBankName="Other Bank", destinationBankCode="000003", destinationAccountNumber="0000000033")]
        self.say("Transfer 5000 to Ada")
        await self.call()
        self.assertEqual(self.session.say.call_args.args[0], saved.AMBIGUOUS)
        self.bridge.post.assert_not_called()
        self.say("Ada Musa at Wema Bank")
        result = await self.call(recipient_name="Ada Musa", bank="Wema Bank", amount="5000")
        self.assertEqual(result["status"], "prepared")

    async def test_unbound_or_injected_customer_never_queried(self):
        self.say("Send 5000 to Ada")
        await self.call(**ARGS, cif="another")
        self.profile.metadata = "{}"
        await self.call()
        self.data["wema_customer_id"] = ""
        await self.call()
        self.fetch.assert_not_called()

    async def test_untrusted_recipient_amount_or_bank(self):
        self.say("Send 5000 to Ada")
        await self.call(**ARGS, bank="wema")
        await self.call(recipient_name="Someone", amount="5000")
        await self.call(recipient_name="Ada", amount="6000")
        self.say("cancel that")
        await self.call()
        self.bridge.post.assert_not_called()

    async def test_fail_closed_for_stale_preview(self):
        self.say("Send 5000 to Ada")
        for key, value in (("recipient_name", "Ada James"), ("bank_code", "005"),
                           ("amount", "50"), ("recipient_account", "1111111111")):
            self.preview.update(PREVIEW)
            self.preview[key] = value
            await self.call()
            self.assertFalse(self.bridge.operations)

    async def test_no_match_failure_and_empty_list(self):
        self.say("Send 5000 to Ada")
        for rows in ([], [dict(ROW, currency="USD")], [dict(ROW, destinationAccountNumber="123")],
                     [dict(ROW, destinationAccountName="Adanna")]):
            self.fetch.return_value = rows
            await self.call()
        self.fetch.side_effect = asyncio.TimeoutError
        self.assertEqual((await self.call())["status"], "blocked")
        self.bridge.post.assert_not_called()

    async def test_customer_switch_after_preview(self):
        self.say("Send 5000 to Ada")
        await self.call()
        self.data["wema_customer_id"] = "other"
        self.say("yes")
        self.assertEqual((await self.confirm())["status"], "blocked")
        self.assertFalse(self.bridge.operations)

    async def test_change_during_lookup(self):
        self.say("Send 5000 to Ada")
        async def change(_):
            self.say("No, cancel")
            return [ROW]
        self.fetch.side_effect = change
        await self.call()
        self.bridge.post.assert_not_called()

    async def test_scope_and_tool_gating(self):
        self.assertIn(saved.NAME, conversation_instructions("", self.data))
        self.assertNotIn(saved.NAME, conversation_instructions("", dict(self.data, agent_config_id="other")))
        self.data["enabled_tool_names"] = []
        self.say("Send 5000 to Ada")
        await self.call()
        self.fetch.assert_not_called()
        self.config.pop("_saw_saved_transfer")
        self.assertEqual(len(build_dynamic_http_tools(self.config, pre_hook=before_tool)), 1)

    async def test_do_not_shorten_or_reuse_a_recipient(self):
        self.say("Send 5000 to Ada James")
        await self.call()
        self.say("Transfer 5000 to Chioma")
        await self.call()
        self.fetch.assert_not_called()

    async def test_no_duplicate_lookup_in_flight(self):
        self.say("Send 5000 to Ada")
        async with self.bridge.saved_lock:
            await self.call()
        self.fetch.assert_not_called()

    async def test_interbank_code_and_name_verification(self):
        self.fetch.return_value = [dict(ROW, destinationBankCode="000003", destinationBankName="Example Bank")]
        account = dict(account_number="0000000001", currency="NGN", available_balance="9000")
        self.bridge.post.return_value = {"status": "ok", "data": {"accounts": [account]}}
        verified = dict(accountNumber=ROW["destinationAccountNumber"], bankCode="000003",
                        accountName="MUSA ADA", currency="NGN")
        self.say("Transfer five thousand naira to Ada at Example Bank")
        with patch.object(saved, "_get", new_callable=AsyncMock) as enquiry:
            for change in (dict(bankCode="035"), dict(accountName="Ada James"), dict(currency="USD"),
                           dict(accountNumber="1111111111")):
                enquiry.return_value = dict(verified, **change)
                self.assertEqual((await self.call(**ARGS, bank="Example Bank"))["status"], "blocked")
                self.assertFalse(self.bridge.operations)
            enquiry.return_value = verified
            account["available_balance"] = "1"
            self.assertEqual((await self.call(**ARGS, bank="Example Bank"))["status"], "blocked")
            account["available_balance"] = "9000"
            result = await self.call(**ARGS, bank="Example Bank")
            enquiry.assert_awaited_with("/api/Shared/AccountNameEnquiry/000003/0102345678")
        self.assertEqual(result["status"], "prepared")
        operation = result["data"]
        self.assertTrue(operation["operation_id"].startswith(saved.DEMO_PREFIX))
        self.say("No, cancel it")
        self.assertEqual((await before_tool(self.ctx, EXEC, operation))["status"], "blocked")
        self.assertFalse(self.bridge.operations)

    async def test_local_approval_and_expiry(self):
        from livekit.agents import StopResponse
        import time
        op = saved.DEMO_PREFIX + 'test'
        self.bridge.operations[op] = "transfer"
        self.bridge.saved_confirmation = op, "Rtest", time.monotonic() + 120
        self.bridge.transfer_preview_end = 0
        self.say("yes")
        with patch.object(self.bridge, "start_approval", new_callable=AsyncMock,
                          return_value={"status": "ceremony_started"}) as approve:
            with self.assertRaises(StopResponse):
                await before_tool(self.ctx, EXEC, {"operation_id": op})
            approve.assert_awaited_once_with("transfer", op)
            self.bridge.saved_confirmation = op, "Rtest", time.monotonic() - 1
            self.assertEqual((await before_tool(self.ctx, EXEC, {"operation_id": op}))["status"], "blocked")
            self.assertFalse(self.bridge.operations)
        self.bridge.post.assert_not_called()

    def rvc(self, **changes):
        import base64
        import hmac
        import time
        import uuid

        def encode(data):
            return base64.urlsafe_b64encode(data).decode().rstrip("=")

        bootstrap = dict(aud="odion-rvc-tools", exp=time.time() + 120, nonce=str(uuid.uuid4()))
        room = self.ctx.room
        room.name = "rvc-livekit-test"
        self.profile.identity = "voice_assistant_user_test"
        meta = dict(end_user_id="sdk_caller", business_id=WEMA_BUSINESS, config_agent_id=saved.SAW,
                    wema_context={"customer_id": "Rtest"})
        self.profile.metadata = json.dumps(meta)
        claims = {**bootstrap, **meta, "voice_auth_owner": meta["end_user_id"],
                  "room_name": room.name, "participant_identity": self.profile.identity, **changes}
        key = hmac.digest(b"test-service-token", b"odion-rvc-session-v1", "sha256")
        body = encode(json.dumps(claims).encode())
        signature = encode(hmac.digest(key, body.encode(), "sha256"))
        self.ctx.job = Obj(metadata=json.dumps({"session_token": body + "." + signature}))
        with patch.dict(os.environ, AGENT_CONFIG_SERVICE_TOKEN="test-service-token"):
            saved.bind_dispatch(self.bridge)

    async def test_rvc_david(self):
        self.rvc()
        self.fetch.return_value = [dict(ROW, destinationAccountName="David Example")]
        self.preview.update(recipient_name="David Example")
        self.say("I want to send money to David")
        await self.call(recipient_name="David")
        self.fetch.assert_awaited_once_with("Rtest")
        self.assertEqual(self.session.say.call_args.args[0], saved.ASK_AMOUNT)
        self.say("Two thousand naira")
        self.preview.update(amount="2000")
        self.assertEqual((await self.call(recipient_name="David", amount="2000"))["status"], "prepared")
        self.profile.identity = "another"
        self.say("Yes")
        self.assertEqual((await self.confirm())["status"], "blocked")

    async def test_wrong_dispatch_or_web_contact(self):
        self.say("Send 5000 to Ada")
        for change in (dict(room_name="other"), dict(participant_identity="other"), dict(exp=0),
                       dict(wema_context={"customer_id":"different"}), dict(business_id="other"),
                       dict(config_agent_id="other"), dict(voice_auth_owner="other")):
            self.rvc(**change)
            await self.call()
        for subject in ("visitor@example.test", "+12345678901"):
            self.rvc(end_user_id=subject, voice_auth_owner=subject)
            self.profile.metadata = json.dumps(dict(json.loads(self.profile.metadata), end_user_id=subject))
            await self.call()
        self.rvc()
        self.assertEqual(saved.customer(self.bridge), "Rtest")
        with patch.dict(os.environ, AGENT_CONFIG_SERVICE_TOKEN="test-service-token"):
            saved.bind_dispatch(self.bridge)
        await self.call()
        self.fetch.assert_not_called()

    async def test_six_turn_replay_through_approval(self):
        from agent.wema_turns import WemaAgent, tool_chunk
        from agent.salon_agent import SalonAgent
        self.rvc()
        self.fetch.return_value = [dict(ROW, destinationAccountName="David Example")]
        self.preview.update(recipient_name="David Example", amount="2000")
        turns = ["Yeah, I want to send money to David.", "That's two thousand euro.",
                 "He said two thousand.", "I said two thousand.", "Two thousand.", "Yeah, go ahead."]
        async def first(*args):
            yield tool_chunk(saved.NAME, {"recipient_name": "David"})
        a = WemaAgent(instructions="Test", tools=[self.tool])
        tools = [self.tool, Obj(info=Obj(name=EXEC))]
        with patch.object(WemaAgent, 'session', self.session), patch.object(SalonAgent, "llm_node", first):
            for idx, text in enumerate(turns):
                self.say(text)
                chunks = [c async for c in a.llm_node(self.history, tools, None)]
                self.assertEqual(len(chunks), 1)
                call, = chunks[0].delta.tool_calls
                args = json.loads(call.arguments)
                if idx == 5:
                    self.assertEqual((call.name, args), (EXEC, {"operation_id":"op4"}))
                    break
                self.assertEqual(call.name, saved.NAME)
                self.bridge.post.return_value["data"]["operation_id"] = f"op{idx}"
                await self.call(**args)
                message = self.session.say.call_args.args[0]
                if idx < 3:
                    self.assertEqual(message, saved.ASK_AMOUNT)
                    self.bridge.post.assert_not_called()
                else:
                    self.assertEqual(list(self.bridge.operations), [f"op{idx}"])
                    self.assertIn("two thousand naira to David Example", message)
                    self.assertIn("Should I go ahead?", message)
                    self.assertEqual((await before_tool(self.ctx, EXEC, {"operation_id": f"op{idx}"}))["status"], "blocked")
                self.history.add_message(role="assistant", content=message)
        self.assertEqual((await before_tool(self.ctx, EXEC, {"operation_id":"op3"}))["status"], "blocked")
        self.assertIsNone(await before_tool(self.ctx, EXEC, args))
        self.bridge.flow.post_json = AsyncMock(return_value={"status":"ok", "data":{
            "authentication_id":"test", "options":{}}})
        self.bridge.flow.send = AsyncMock()
        await after_tool(self.ctx, EXEC, {"status":"blocked","data":{"reason":"passkey_required"}}, args)
        self.assertTrue(self.bridge.flow.awaiting())
        self.assertIn("Face ID", self.session.say.call_args.args[0])
        pending = self.bridge.flow.pending
        self.bridge.flow.post_json.return_value = {"status":"ok"}
        await self.bridge.flow.receive(json.dumps(dict(type="fido2_proof",authenticationId="test",
            correlationId=pending.correlation_id,proof={"synthetic":True})).encode())
        self.assertFalse(self.bridge.operations)
        self.assertIsNone(self.bridge.saved_request)

    async def test_never_stream_unverified_confirmation(self):
        from agent.wema_turns import WemaAgent
        from agent.salon_agent import SalonAgent
        async def speculative(*args):
            yield "I can send two thousand naira to David."
            yield "Should I go ahead?"
        a = WemaAgent(instructions="Test")
        self.say("Could you send 2000 to David")
        with patch.object(WemaAgent, 'session', self.session), patch.object(SalonAgent, "llm_node", speculative):
            reply = [c async for c in a.llm_node(self.history, [self.tool], None)]
        self.assertEqual(len(reply), 1)
        self.assertIn("couldn't verify", reply[0])
        self.assertFalse(self.bridge.operations)

    def test_amount_reply_safety(self):
        for text in ["He said two thousand", "That's two thousand euro.", "2,00", "-2000",
                     "I said 2000 or 3000", "two oh oh oh", "two thousand dollars",
                     "not 2000", "cancel", "2000000000", "zero", "2000 kobo"]:
            self.assertIsNone(saved.amount_reply(text), text)
        for text in ["I said two thousand.", "2,000", "I meant 2000 naira", "Two thousand", "₦2,000"]:
            self.assertEqual(saved.amount_reply(text), "2000", text)
        self.assertIsNone(saved.money(["send to ada", "i said two thousand"], "5000", True, "Ada", ""))

    async def test_corrected_amount_requires_new_preview_and_yes(self):
        from agent.wema_turns import followup
        self.say("send 5000 to Ada")
        await self.call()
        self.say("I meant 2000 naira")
        name, args = followup(self.bridge, "I meant 2000 naira")
        self.assertEqual((name, args["amount"]), (saved.NAME, "2000"))
        self.preview["amount"] = "2000"
        self.bridge.post.return_value["data"]["operation_id"] = "new"
        await self.call(**args)
        self.assertNotIn("op", self.bridge.operations)
        self.say("No, cancel")
        self.assertEqual((await before_tool(self.ctx, EXEC, {"operation_id":"new"}))["status"], "blocked")
        self.assertFalse(self.bridge.operations)
        self.assertIsNone(followup(self.bridge, "yes"))

    async def test_name_yes_is_never_transfer_consent(self):
        from agent.wema_turns import followup
        self.fetch.return_value = [dict(ROW, destinationAccountName="Chisom Example")]
        self.preview.update(recipient_name="Chisom Example", amount="100")
        text = "Send 100 naira to Chishom at Wima Bank."
        self.say(text)
        _, args = saved.named_request(text)
        await self.call(**args)
        self.assertIn("Did you mean Chisom Example at Wema Bank?", self.session.say.call_args.args[0])
        self.bridge.post.assert_not_called()
        self.say("Yes.")
        await self.call(**followup(self.bridge, "Yes.")[1])
        self.assertEqual(self.bridge.operations, {"op": "transfer"})
        self.assertEqual((await self.confirm())["status"], "blocked")
        self.say("yes")
        self.assertIsNone(await self.confirm())

    async def test_suggestion_then_amount(self):
        self.fetch.return_value = [dict(ROW, destinationAccountName="Chukwudi Example")]
        self.preview.update(recipient_name="Chukwudi Example")
        self.say("Send to Chukudi")
        await self.call(recipient_name="Chukudi")
        self.say("yes")
        await self.call(recipient_name="Chukudi")
        self.assertEqual(self.session.say.call_args.args[0], saved.ASK_AMOUNT)
        self.say("Five thousand")
        await self.call(recipient_name="Chukudi", amount="5000")
        self.assertEqual(self.bridge.operations, {"op": "transfer"})

    async def test_ambiguous_changed_and_rejected(self):
        a = dict(ROW, destinationAccountName="Chisom Example")
        b = dict(a, destinationAccountNumber="0000000009")
        self.assertEqual(saved.suggest([a,b], "Chishom", ""), (None, saved.AMBIGUOUS))
        self.assertEqual(saved.suggest([a], "Chishom", "Zenith"), (None, None))
        self.fetch.return_value = [a]
        self.say("Send 5000 to Chishom")
        await self.call(recipient_name="Chishom", amount="5000")
        self.fetch.return_value = [b]
        self.say("yes")
        await self.call(recipient_name="Chishom", amount="5000")
        self.bridge.post.assert_not_called()
        self.assertFalse(self.bridge.operations)
        self.say("Send 5000 to Chishom")
        await self.call(recipient_name="Chishom", amount="5000")
        self.say("no")
        await self.call(recipient_name="Chishom", amount="5000")
        self.bridge.post.assert_not_called()

    async def test_list_transcript(self):
        from agent.wema_passkey_bridge import list_saved
        self.fetch.return_value = [dict(ROW, destinationAccountName=name) for name in
                                   ("Ada Musa", "Paul Example", "Chisom Example", "Chukwudi Example")]
        self.say("Can I see my list of beneficiaries?")
        await list_saved(self.ctx)
        text = self.session.say.call_args.args[0]
        self.assertIn("Ada Musa, Paul Example, Chisom Example", text)
        self.assertNotIn("Chukwudi", text)
        self.assertNotRegex(text, r"\d")
        self.say("Next")
        await list_saved(self.ctx)
        self.assertIn("Chukwudi", self.session.say.call_args.args[0])
        self.say("Send to Paul")
        await list_saved(self.ctx)
        self.assertEqual(self.fetch.await_count, 2)
        self.bridge.post.assert_not_called()

    async def test_paul_echo_transcript(self):
        for line in ("Send to Paul.", "Andre now.", "Hundred naira.", "So that is super great.",
                     "Hundred.", "One hundred.", "Saying no, this shit's gone.",
                     "I used to. We have a chance. Yes. Yes. Continue."):
            self.say(line)
        self.history.add_message(role="assistant", content=saved.ASK_AMOUNT)
        echo = "How much would you like to transfer now?"
        self.assertTrue(saved.echoed(self.bridge, echo))
        self.assertFalse(saved.echoed(self.bridge, "No, send one hundred."))
        self.say(echo)
        self.say("One hundred.")
        self.say("One hundred.")
        self.assertEqual(saved.request_turns(self.bridge)[0], "send to paul.")
        self.assertEqual(saved.amount_reply("Hundred naira."), "100")
        self.fetch.return_value = [dict(ROW, destinationAccountName="Paul Example")]
        self.preview.update(recipient_name="Paul Example", amount="100")
        await self.call(recipient_name="Paul", amount="100")
        self.assertFalse(self.bridge.flow.awaiting())

    async def test_purchases(self):
        for kind in ("airtime", "data"):
            args = dict(network="MTN", phone_number="08012345678", source_account="0000000001")
            args.update(dict(amount="500") if kind == "airtime" else dict(package_id="test"))
            preview = dict(args, amount="500.00", currency="NGN", package_name="1GB daily")
            reply = dict(status="prepared", data=dict(operation_id="op", preview=preview))
            name = f"wema_prepare_{kind}_purchase"
            self.say("By a time for my number.")
            result = await after_tool(self.ctx, name, reply, args)
            self.assertEqual(result["data"], {"operation_id": "op"})
            text = self.session.say.call_args.args[0]
            self.assertIn("line ending in five six seven eight,", text)
            self.assertIn("account ending in zero zero zero one.", text)
            self.assertNotIn("zero eight zero", text)
            preview["phone_number"] = "08000000000"
            self.assertEqual((await after_tool(self.ctx, name, reply, args))["status"], "blocked")
            self.assertFalse(self.bridge.operations)
