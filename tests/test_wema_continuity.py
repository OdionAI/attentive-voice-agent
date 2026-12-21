from types import SimpleNamespace as Obj
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from livekit import rtc
from livekit.rtc._proto import stats_pb2
from agent.wema_media import delta, sample
from agent.wema_passkey_bridge import WEMA_BUSINESS, hold_inactivity
from agent.wema_transfer import ASK_AMOUNT, ASK_ACCOUNT, missing_detail

DETAILS = ("yeah. uh, six thousand naira is how much i want to send. "
           "the account number is zero one two three four five six seven eight nine, "
           "and the bank is wema bank.")
ARGS = dict(amount="6000.00", bank="Wema Bank", recipient_account="0123456789")


class Continuity(IsolatedAsyncioTestCase):
    def test_contact_check_does_not_erase_amount(self):
        turns = ["i want to do a transfer.", DETAILS, "did you hear the details i sent already?"]
        self.assertIsNone(missing_detail(turns, ARGS))
        self.assertEqual(missing_detail(turns, dict(ARGS, amount="5000")), ASK_AMOUNT)
        turns.extend(["i said six thousand naira. the account number is zero one two three four five six seven.",
                      "it's when my."])
        self.assertIsNone(missing_detail(turns, ARGS))
        self.assertEqual(missing_detail(turns, dict(ARGS, recipient_account="9999999999")), ASK_ACCOUNT)

    def test_no_stale_amount(self):
        for text in ["actually two thousand naira", "another transfer", "no", "cancel",
                     "six thousand euro", "five hundred", "i changed my mind", "buy airtime"]:
            with self.subTest(text=text):
                self.assertEqual(missing_detail([DETAILS, text, "are you there?"], ARGS), ASK_AMOUNT)
        self.assertEqual(missing_detail(["wema", "0123456789", "can you hear me?"], ARGS), ASK_AMOUNT)

    def test_speaking_and_recognition_protect_long_answer(self):
        data = {"business_id": WEMA_BUSINESS, "_wema_activity": {"hold_until": 17}}
        with patch("agent.wema_passkey_bridge.time.monotonic", return_value=16):
            self.assertTrue(hold_inactivity(data, Obj(user_state="listening")))
        with patch("agent.wema_passkey_bridge.time.monotonic", return_value=20):
            self.assertFalse(hold_inactivity(data, Obj(user_state="listening")))
            self.assertTrue(hold_inactivity(data, Obj(user_state="speaking")))
            self.assertFalse(hold_inactivity({}, Obj(user_state="speaking")))

    async def test_packet_tracking(self):
        report = stats_pb2.RtcStats()
        report.inbound_rtp.stream.kind = "audio"
        report.inbound_rtp.stream.ssrc = 42
        report.inbound_rtp.received.packets_received = 100
        track = Obj(kind=rtc.TrackKind.KIND_AUDIO, get_stats=AsyncMock(return_value=[report]))
        publication = Obj(track=track, muted=False)
        participant = Obj(track_publications={"test": publication})
        self.assertEqual(await sample(participant, True), ("live", (42, 100)))
        publication.muted = True
        self.assertEqual(await sample(participant, True), ("muted", None))
        publication.muted = False
        report.outbound_rtp.stream.kind = "audio"
        report.outbound_rtp.stream.ssrc = 41
        report.outbound_rtp.sent.packets_sent = 32
        self.assertEqual(await sample(participant, False), ("live", (41, 32)))
        self.assertEqual(delta((42, 100), (42, 100)), 0)
        self.assertEqual(delta((42, 100), (42, 122)), 22)
        self.assertIsNone(delta((42, 100), (43, 101)))
