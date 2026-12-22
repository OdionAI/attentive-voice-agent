import sqlite3
import unittest
from deployment.access_cases import adapter as m


class Mock:
    def __init__(self, cfg):
        self.info = {}
        self.calls = []
        self.trace = []

    def call(self, path, body=None):
        self.calls.append(path)
        if path == "case":
            self.submitted = body["caseInfo"].copy()
            self.info = dict(
                body["caseInfo"], ownerId="auto_team", id="X1", caseNo="000000000000042", status="Open"
            )
            return {"caseId": "X1"}
        if path == "case/X1":
            return {"caseInfo": self.info.copy(), "caseTrace": self.trace}
        if path == "case/modify":
            self.info.update(body["caseInfo"])
        elif path == "status/update":
            self.info.update(status="Completed", closedReason="safe")
        else:
            raise ValueError(path)
        return {}


class TestCases(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(
            business=m.BUSINESS,
            agent=m.AGENT,
            lines=["fixture-A", "fixture-B"],
            test_only=True,
            non_dialable_contacts=True,
            domain="https://example.invalid",
            owner="test",
            creator="test",
            types={"failed_transaction": "mock"},
            registry_key="a" * 32,
            approved_comments={"approved": "Review underway."},
            approved_reasons={"safe": "Corrected."},
        )
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.fake = Mock(self.cfg)
        self.service = m.Cases(self.db, self.cfg, lambda _: self.fake)
        self.req = dict(business=m.BUSINESS, agent=m.AGENT, caller="fixture-A")
        self.args = dict(
            amount="25",
            account_number="fixture",
            incident_time="yesterday at 2pm",
            reason="failed transaction",
        )
        self.ref = dict(case_number="0042")

    def action(self, name, args=None, key="1", **kw):
        return self.service.invoke(
            dict(
                self.req,
                name=name,
                args=self.ref if args is None else args,
                request=key * 64,
                **kw
            )
        )

    def create(self):
        x = self.action("create_complaint_case", self.args)
        self.assertIn("0, 0, 4, 2", x["message"])
        self.assertTrue(self.fake.info["contactPhone"].startswith("000"))
        return x

    def test_auto_assignment_survives_restart(self):
        self.create()
        self.assertIs(self.fake.submitted["isAutoAssigned"], True)
        self.assertFalse({"ownerId","ownerType"} & self.fake.submitted.keys())
        self.service = m.Cases(self.db,self.cfg,lambda _:self.fake)
        self.assertEqual(self.action("case_status")["status"], "success")
        self.fake.info["ownerId"] = self.cfg["owner"]
        self.assertNotEqual(self.action("case_status")["status"], "success")
        self.db.execute("DELETE FROM assigned_owners")
        self.assertEqual(self.action("case_status")["status"], "success")

    def test_spoken_type(self):
        self.cfg["types"]["failed_transfer"] = "transfer"
        for name in (
            "Failed transfer",
            "failed-transfer",
            "Failed Transfer",
            "failed_transfer",
        ):
            self.assertEqual(m.complaint_kind(name, ""), "failed_transfer")
        self.assertEqual(m.complaint_kind("Unauthorised transfer", ""), "unauthorized")
        self.assertEqual(
            m.complaint_kind("", "The beneficiary did not receive the funds"),
            "failed_transfer",
        )
        invalid = dict(self.args, complaint_type="unknown", reason="unclear")
        self.assertEqual(
            self.action("create_complaint_case", invalid)["status"], "needs_details"
        )
        self.assertFalse(self.fake.calls)
        self.args.update(complaint_type="Failed transfer",reason="transfer failed")
        self.create()
        self.assertEqual(self.fake.info["type"], "transfer")

    def test_cycle(self):
        self.assertEqual(self.action("get_current_time", {})["status"], "success")
        self.assertEqual(
            self.action("create_complaint_case", {})["status"], "needs_details"
        )
        self.assertEqual(self.create(), self.create())
        self.assertEqual(self.fake.calls.count("case"), 1)
        self.service = m.Cases(self.db, self.cfg, lambda _: self.fake)
        self.assertIn("open", self.action("case_status")["message"])
        self.fake.trace = [
            dict(type="Internal", description="private"),
            dict(type="CustomerUpdate", caseId="X1", description="approved"),
        ]
        self.assertEqual(
            self.action("get_case_comments")["message"], "Your case is open. Review underway."
        )
        self.assertEqual(
            self.action("update_complaint_case", dict(self.ref, amount="35"), "2")[
                "status"
            ],
            "success",
        )
        self.assertIn("amount: 35", self.fake.info["description"])
        self.assertIn("closed", self.action("close_complaint_case", key="3")["message"])
        self.assertIn("Corrected", self.action("get_case_closure")["message"])
        self.assertEqual(
            self.action("update_complaint_case", dict(self.ref, amount="40"), "4")[
                "status"
            ],
            "closed",
        )

    def test_summary(self):
        self.create()
        self.fake.info.update(status="Pending", lastModifiedDate="2026-12-21 17:17:16")
        self.fake.trace = [dict(type="CustomerUpdate", caseId="foreign", description="approved")]
        update = self.action("case_status")["message"]
        self.assertIn("pending", update)
        self.assertIn("21 December 2026", update)
        self.assertNotIn("Review", update)
        self.fake.info.update(status="Resolved")
        self.assertIn("resolved", self.action("case_status")["message"])
        self.fake.info.update(state="Open", closedDate="2026-12-21 17:17:16")
        self.assertEqual(self.action("case_status")["status"], "unavailable")
        self.fake.info.update(status="Completed", state="Completed", closedReason="private")
        update = self.action("case_status")["message"]
        self.assertNotIn("private", update)
        self.assertIn("can't confirm", update)

    def test_order_and_unknown_notes(self):
        self.create()
        self.fake.trace = [
            dict(caseId="X1", type="CustomerUpdate", description="approved",
                 createdDate="2026-12-20 10:00:00"),
            dict(caseId="X1", type="CustomerUpdate", description="private",
                 createdDate="2026-12-21 10:00:00"),
        ]
        for _ in range(2):
            reply = self.action("case_status")["message"]
            self.assertNotIn("Review", reply)
            self.assertNotIn("private", reply)
            self.fake.trace.reverse()
        reply = self.action("case_status", caller="fixture-B")
        self.assertNotIn("human", reply["message"])
        self.assertEqual(reply["status"], "unavailable")

    def test_nigeria_time(self):
        now = m.datetime.fromisoformat("2026-12-31T23:05:00+00:00")
        for raw, expected in [
            ("yesterday at 2pm", "14:00"),
            ("yesterday at 10 in the morning", "10:00"),
            ("2:15 p.m. yesterday", "14:15"),
            ("yesterday 12 am", "00:00"),
            ("yesterday at noon", "12:00"),
        ]:
            self.assertEqual(m.incident_time(raw, now), "2026-12-31 " + expected + " WAT")
        for raw in ["yesterday", "yesterday at 2", "today at 2pm", "yesterday at 25:00"]:
            self.assertIsNone(m.incident_time(raw, now))
        self.create()
        self.assertIn("14:00 WAT", self.fake.info["description"])

    def test_safe_event(self):
        self.create()
        event = dict(type="CaseUpdate", caseId="foreign", description="private")
        self.fake.trace = [event]
        def read():
            return self.action("get_case_comments")["message"]
        self.assertNotIn("updated", read())
        event["caseId"] = "X1"
        self.assertIn("updated", read())
        self.assertNotIn("private", read())
        self.fake.info["status"] = "Completed"
        self.assertIn("closed", read())

    def test_write_timeout(self):
        def timeout(*args):
            raise TimeoutError
        self.fake.call = timeout
        self.assertEqual(self.action("create_complaint_case", self.args)["status"], "unknown")
        self.fake.call = self.fail
        self.assertEqual(self.action("create_complaint_case", self.args)["status"], "unknown")

    def test_negative(self):
        self.create()
        self.fake.calls.clear()
        for kw in [dict(caller="other"), dict(agent="other"), dict(business="other")]:
            self.assertEqual(self.action("case_status", **kw)["status"], "denied")
        for tool in [
            "case_status",
            "get_case_comments",
            "get_case_closure",
            "close_complaint_case",
            "update_complaint_case",
        ]:
            args = (
                dict(self.ref, amount="15") if tool.startswith("update") else self.ref
            )
            self.assertNotEqual(
                self.action(tool, args, key="2", caller="fixture-B")["status"],
                "success",
            )
        self.db.execute("insert into cases select 'X2',party,'10042',suffix from cases")
        for tool in [
            "case_status",
            "get_case_comments",
            "get_case_closure",
            "close_complaint_case",
            "update_complaint_case",
        ]:
            args = (
                dict(self.ref, amount="15") if tool.startswith("update") else self.ref
            )
            self.assertNotEqual(self.action(tool, args, key="3")["status"], "success")
        self.assertFalse(self.fake.calls)

    def test_changed_ownership(self):
        self.create()
        for key in ["id", "contactPhone", "ownerId", "creatorId", "type", "caseNo"]:
            old = self.fake.info[key]
            self.fake.info[key] = "other"
            self.assertEqual(self.action("case_status")["status"], "unknown")
            self.fake.info[key] = old
        self.assertEqual(self.fake.calls.count("status/update"), 0)

    def test_no_notes_or_identity_override(self):
        self.create()
        self.fake.trace = [dict(type="Internal", description="approved")]
        self.assertNotIn("Review underway", self.action("get_case_comments")["message"])
        for args in [
            dict(case_number="42"),
            dict(self.ref, caller="fake"),
            dict(self.ref, phone="fake"),
        ]:
            with self.assertRaises(ValueError):
                self.action("case_status", args)


class ContactTests(unittest.TestCase):
    def setUp(self):
        self.t = TestCases()
        self.t.setUp()
        self.addCleanup(self.t.doCleanups)
        self.line = "+2348000000000"
        self.t.req["caller"] = self.line
        self.t.cfg.update(lines=[self.line])

    def enable(self):
        self.t.cfg.update(contact_mode="verified_or_confirmed", non_dialable_contacts=False)

    def test_preserve_legacy(self):
        self.t.create()
        self.enable()
        self.assertEqual(self.t.action("case_status")["status"], "success")
        self.t.fake.info["contactPhone"] = self.line
        self.assertNotEqual(self.t.action("case_status")["status"], "success")

    def test_new_contact(self):
        self.enable()
        start = m.datetime.now(m.WAT)
        self.t.action("create_complaint_case", self.t.args)
        info = self.t.fake.info
        self.assertEqual((info["contactNumber"], info["contactPhone"]), (self.line, self.line))
        due = m.stamp(info["dueDate"]).replace(tzinfo=m.WAT)
        self.assertAlmostEqual((due - start).total_seconds(), 300, delta=1.1)
        self.assertEqual(self.t.action("case_status")["status"], "success")
        with self.assertRaises(ValueError):
            self.t.action("create_complaint_case", dict(self.t.args, contactNumber="other"))

    def test_chat_denies_other_tools_and_replays(self):
        self.enable()
        req = dict(self.t.req, name="create_complaint_case", args=self.t.args,
                   request="b"*64, chat_key="f"*64)
        invoke = lambda: self.t.service.invoke(req, chat=True)
        self.assertEqual(invoke()["status"], "denied")
        req.update(confirmed=True)
        self.assertEqual(invoke()["status"], "success")
        self.assertEqual(invoke()["status"], "success")
        self.assertEqual(self.t.fake.calls.count("case"), 1)
        self.assertEqual(self.t.fake.info["origin"], "webchat")
        self.assertIs(self.t.fake.submitted["isAutoAssigned"], True)
        self.assertFalse({"ownerId","ownerType"} & self.t.fake.submitted.keys())
        req["name"] = "close_complaint_case"
        self.assertEqual(invoke()["status"], "denied")
        self.assertEqual(self.t.action("case_status")["status"], "unavailable")

    def test_separate_tokens(self):
        import threading
        srv = m.server(self.t.service, "a"*64, 0, chat_token="b"*64)
        self.addCleanup(srv.server_close)
        for path, token in [("/chat-create","a"),("/action","b")]:
            th = threading.Thread(target=srv.handle_request,daemon=True)
            th.start()
            c=m.http.client.HTTPConnection(*srv.server_address, timeout=2)
            c.request("POST",path,"{}",{"Authorization":"Bearer "+token*64})
            self.assertEqual(c.getresponse().status,403)
            c.close()
            th.join(2)

    def test_chat_read(self):
        self.enable()
        req = dict(self.t.req, name="create_complaint_case", args=self.t.args,
                   request="b"*64, chat_key="f"*64,confirmed=True)
        ref = self.t.service.invoke(req,chat=True)["message"].split()[-1]
        self.assertRegex(ref,r"^T[A-F0-9]{20}0042$")
        payload = dict(business=m.BUSINESS,agent=m.AGENT,reference="0042",receipts=[])
        def read(**kw):
            return self.t.service.chat_status(dict(payload,**kw))
        calls = len(self.t.fake.calls)
        for changes in [{},dict(receipts=["c"*64]), dict(reference="T"+"0"*20+"0042"),
                        dict(name="close_complaint_case",reference=ref),dict(agent="wrong",reference=ref)]:
            self.assertEqual(read(**changes)["status"],"unavailable")
        self.assertEqual(len(self.t.fake.calls),calls)
        self.assertIn("open",read(receipts=[req["request"]])["message"])
        self.t.fake.info["status"]="Pending"
        self.assertIn("pending",read(reference=ref)["message"])
        self.t.db.execute("INSERT INTO cases SELECT 'X2',party,'10042',suffix FROM cases")
        self.t.db.execute("INSERT INTO direct_contacts VALUES('X2')")
        self.assertEqual(read(receipts=[req["request"]])["status"],"unavailable")
        self.t.fake.info["origin"]="Voice"
        self.assertNotEqual(read(reference=ref)["status"],"success")
        self.assertEqual(self.t.fake.calls.count("case"),1)


class Classification(unittest.TestCase):
    def test_inbound(self):
        samples={
            "failed_transaction":["I was debited twice at the POS","The ATM did not dispense cash","card payment declined","I made a failed transaction"],
            "failed_transfer":["Beneficiary has not been credited", "I transferred money but it was not received","My bank transfer failed"],
            "unauthorized":["I didn't make this transfer", "unauthorised transaction", "I never approved this payment", "money left without my consent", "I don't recognize this debit", "I did not authorize this failed transfer"],
            "fraud":["Account fraud detected","Someone hacked my account","I was scammed"],
            "loan_request":["I want to apply for a loan","loan request"],
            "validation_request":["I need my identity verified, a validation request", "verify my BVN"]
        }
        for k,examples in samples.items():
            for text in examples:
                self.assertEqual(m.complaint_kind("failed_transaction",text),k,text)
        for text in ["i would like to log a case, an authorized transaction","I have a debit","I approved this transaction","not fraud","unexplained issue"]:
            self.assertIsNone(m.complaint_kind("",text),text)
        self.assertIsNone(m.complaint_kind("failed_transaction","an authorized transaction"))

    def test_no_unknown_write(self):
        t=TestCases()
        t.setUp()
        self.addCleanup(t.doCleanups)
        r=t.action("create_complaint_case",dict(t.args,reason="an authorized transaction"))
        self.assertEqual(r["status"],"needs_details")
        self.assertIn("approve",r["message"])
        self.assertFalse(t.fake.calls)
        self.assertEqual(t.db.execute("select count(*) from writes").fetchone()[0],0)
