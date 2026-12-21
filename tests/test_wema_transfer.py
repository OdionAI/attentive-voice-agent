import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from livekit.agents import llm
from agent.dynamic_tools import build_dynamic_http_tools
from agent.wema_passkey_bridge import (
    WEMA_BUSINESS, WemaPasskeyBridge, before_tool, after_tool, conversation_instructions,
)
from agent.wema_transfer import SAW, ASK_AMOUNT, ASK_BANK, ASK_ACCOUNT, missing_detail, transfer_confirmation

ARGS = {"bank": "Wema Bank", "recipient_account": "0123456789", "amount": "5000"}
PREVIEW = dict(ARGS, source_account="1234560001", recipient_name="Test Customer",
               bank_name="Wema Bank", currency="NGN")
TURNS = ["i want to do a transfer", "the account is wema",
         "the account number is zero one two three four.", "five six seven eight nine."]


class AmountTests(unittest.TestCase):
    def test_exact_readback(self):
        text = transfer_confirmation(PREVIEW, ARGS)
        self.assertIn("five thousand naira", text)
        self.assertIn("account ending six seven eight nine", text)
        self.assertIn("your account ending zero zero zero one", text)
        self.assertNotIn("0123456789", text)
        self.assertIn("and fifty kobo", transfer_confirmation(
            dict(PREVIEW, amount="123.50"), dict(ARGS, amount="123.5")))
        for change in [dict(amount="999"), dict(recipient_account="1234567890"),
                       dict(currency="USD"), dict(source_account=""), dict(bank_name="Other")]:
            self.assertIsNone(transfer_confirmation(dict(PREVIEW, **change), ARGS))

    def test_unstated_or_ambiguous(self):
        for phrase in ("", "five thousand euros", "i didn't say five thousand naira",
                       "one thousand naira", "five or six thousand naira",
                       "the account is 5000", "my balance is five thousand naira",
                       "transfer fifty five thousand naira", "send 5000 dollars",
                       "buy 5000 naira airtime", "go ahead"):
            with self.subTest(phrase=phrase):
                self.assertEqual(missing_detail(TURNS + [phrase], ARGS), ASK_AMOUNT)
        self.assertEqual(missing_detail(TURNS, ARGS), ASK_AMOUNT)

    def test_complete_and_corrected(self):
        for phrase in ("five thousand naira", "transfer 5000", "send ₦5,000.00",
                       "five thousand", "the amount is five thousand"):
            self.assertIsNone(missing_detail(TURNS + [phrase], ARGS), phrase)
        self.assertIsNone(missing_detail(TURNS + ["5000"], ARGS, asked_amount=True))
        self.assertIsNone(missing_detail(["send 5000 naira to wema bank 0123456789"], ARGS))
        self.assertIsNone(missing_detail(["transfer five thousand naira to wema", "0123456789"], ARGS))
        self.assertIsNone(missing_detail(TURNS + ["transfer one thousand naira"], dict(ARGS, amount="1000")))
        self.assertEqual(missing_detail(TURNS + ["transfer one thousand naira"], ARGS), ASK_AMOUNT)

    def test_account_and_bank_required(self):
        turns = TURNS + ["send five thousand naira"]
        self.assertEqual(missing_detail(turns, dict(ARGS, bank="Access Bank")), ASK_BANK)
        self.assertEqual(missing_detail(turns, dict(ARGS, recipient_account="0123456788")), ASK_ACCOUNT)
        self.assertEqual(missing_detail(turns, dict(ARGS, recipient_account="6789")), ASK_ACCOUNT)

    def test_example_removed_only_for_wema(self):
        example = "   - Transfer: “I can transfer five thousand naira to ...”"
        self.assertNotIn("five thousand", conversation_instructions(example, {"business_id": WEMA_BUSINESS}))
        self.assertEqual(conversation_instructions(example, {}), example)


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.spoken = []
        self.history = llm.ChatContext()
        for text in TURNS:
            self.history.add_message(role="user", content=text)
        self.history.add_message(role="assistant", content="Transfer five thousand naira?")
        self.name = "wema_prepare_transfer"
        self.data = {"business_id": WEMA_BUSINESS, "agent_config_id": SAW,
                     "enabled_tool_names": [self.name]}
        self.session = SimpleNamespace(history=self.history, userdata=self.data,
            say=lambda text, **kw: self.spoken.append(text))
        self.ctx = SimpleNamespace(session=self.session)
        self.bridge = WemaPasskeyBridge(self.ctx, self.session, self.data, {})
        self.data["_wema_passkey_bridge"] = self.bridge
        self.tool = build_dynamic_http_tools({"tools": [{
            "name": self.name, "url": "http://connector/v1/tools/" + self.name,
            "description": "Prepare a transfer", "request_schema": {"type": "object",
            "properties": {k: {"type": "string"} for k in ARGS}}}]},
            pre_hook=before_tool, result_hook=after_tool)[0]

    async def asyncTearDown(self):
        await self.bridge.close()

    async def test_split_digits_then_currency_correction(self):
        with patch("agent.dynamic_tools.invoke_dynamic_http_tool", new_callable=AsyncMock) as http:
            self.assertIsNone(await self.tool(ctx=self.ctx, raw_arguments=dict(ARGS)))
            self.assertEqual(self.spoken, [ASK_AMOUNT])
            self.history.add_message(role="user", content="I meant one thousand euro.")
            corrected = dict(ARGS, amount="1000")
            self.assertIsNone(await self.tool(ctx=self.ctx, raw_arguments=corrected))
            http.assert_not_called()
            self.history.add_message(role="user", content="One thousand naira.")
            http.return_value = {"status": "prepared", "data": {"operation_id": "new",
                                 "preview": dict(PREVIEW, amount="1000.00")}}
            self.session.say = AsyncMock()
            with patch.object(llm, "ToolResult", create=True) as result:
                await self.tool(ctx=self.ctx, raw_arguments=corrected)
                self.assertFalse(result.call_args.kwargs["reply_required"])
            http.assert_awaited_once()
            self.assertEqual(http.await_args.kwargs["raw_arguments"]["amount"], "1000")
            self.assertEqual(self.bridge.operations, {"new": "transfer"})

    async def test_transfer_requires_later_confirmation(self):
        await self.bridge.result(self.name, {"status": "prepared", "data": {"operation_id": "op"}}, ARGS)
        execute = "wema_execute_prepared"
        for phrase in ("", "No, change that to one thousand naira"):
            if phrase:
                self.history.add_message(role="user", content=phrase)
            result = await before_tool(self.ctx, execute, {"operation_id": "op"})
            self.assertEqual(result["status"], "blocked")
        self.assertNotIn("op", self.bridge.operations)
        await self.bridge.result(self.name, {"status": "prepared", "data": {"operation_id": "corrected"}}, ARGS)
        self.history.add_message(role="user", content="Yeah, go ahead.")
        self.session.say = AsyncMock()
        self.assertIsNone(await before_tool(self.ctx, execute, {"operation_id": "corrected"}))

    async def test_bad_preview_blocks_execution(self):
        reply = await after_tool(self.ctx, self.name, {"status": "prepared", "data": {
            "operation_id": "bad", "preview": dict(PREVIEW, amount="999")}}, ARGS)
        self.assertEqual(reply["status"], "blocked")
        self.assertNotIn("bad", self.bridge.operations)

    async def test_missing_history_fails_closed(self):
        del self.session.history
        with patch("agent.dynamic_tools.invoke_dynamic_http_tool") as http, self.assertLogs("agent.dynamic_tools"):
            result = await self.tool(ctx=self.ctx, raw_arguments=dict(ARGS))
            self.assertEqual(result["status"], "failed")
            http.assert_not_called()

    async def test_no_speculative_directory_or_duplicate_timeout(self):
        lookup = "wema_list_transfer_banks"
        self.bridge.post = AsyncMock(side_effect=asyncio.TimeoutError)
        self.assertEqual((await before_tool(self.ctx, lookup, {}))["status"], "needs_input")
        for bank in ("Wema", "ALAT", "Wema Bank Plc", "035"):
            result = await before_tool(self.ctx, lookup, {"query": bank})
            self.assertEqual(result["data"]["banks"][0]["bankCode"], "035")
        self.bridge.post.assert_not_called()
        results = await asyncio.gather(*(before_tool(self.ctx, lookup, {"query": "Access"}) for _ in range(5)))
        self.assertTrue(all(r["status"] == "failed" for r in results))
        self.bridge.post.assert_awaited_once()
        self.assertIsNone(self.bridge.progress)

    async def test_device_owns_speech_without_model_followup(self):
        self.bridge.operations["op"] = "transfer"
        self.bridge.flow.start = AsyncMock(return_value={"status": "ceremony_started"})
        self.bridge.flow.awaiting = lambda: True
        response = await after_tool(self.ctx, "wema_execute_prepared", {
            "status": "blocked", "data": {"reason": "passkey_required", "operation_id": "op"}}, {})
        self.assertIsNone(response)
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("Face ID", self.spoken[0])
