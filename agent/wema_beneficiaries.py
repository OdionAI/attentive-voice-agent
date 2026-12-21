"""Call-scoped saved payees for the dedicated SAW development worker."""
import asyncio
import os
import uuid
import re
import unicodedata
from decimal import Decimal
from urllib.parse import urlsplit

import aiohttp

from agent.wema_caller_context import payload, account_snapshot
from agent.wema_transfer import ONES, TENS, words, SAW, WEMA, amount_evidence, bank_key, caller_turns, ASK_AMOUNT

NAME = "wema_prepare_saved_transfer"
SCHEMA = {
    "name": NAME,
    "description": "Prepare by saved recipient name or nickname instead of asking for account digits. "
                   "Use the caller's exact words. Never invent an amount, bank or name.",
    "parameters": {"type": "object", "required": ["recipient_name"], "properties": {
        "recipient_name": {"type": "string", "description": "Full name or nickname as spoken by the caller."},
        "amount": {"type": "string", "description": "Explicit transfer amount in NGN digits. Omit if unknown."},
        "bank": {"type": "string", "description": "Only if explicitly spoken for this recipient."},
        "source_account": {"type": "string", "description": "Optional selected debit account or its last four."},
    }},
}
PROMPT = """
SAVED TRANSFER RECIPIENTS (takes priority over manual transfer instructions):
For a transfer to a person named by the caller without account digits, call
wema_prepare_saved_transfer immediately with recipient_name (their spoken name
or nickname), the exact amount if stated and bank only if the caller named it.
Do not request account digits or list banks first. Never infer the amount.
On follow-up, retain the name and explicitly provided amount. Use the same saved
transfer tool. Ask only the clarification returned. Never guess between matches.
If no match or unavailable, offer manual bank and account entry. For explicit
account numbers use wema_prepare_transfer as before. Wait for the application
to read the verified preview. Never narrate your own preview or ask for
confirmation yourself. Always prepare again for a corrected or repeated amount.
Never convert foreign currency. Ask for a new amount in naira. Only after a fresh yes use wema_execute_prepared
with that operation_id, then wait for device approval. Never claim success early.
"""
MANUAL = "I couldn't verify a saved recipient. Which bank and account number should I use?"
AMBIGUOUS = "I found multiple saved recipients. Please say the full name and bank."
NO_MATCH = "I couldn't find that saved recipient. What's the full saved name or nickname?"


def scoped(data):
    return (str(data.get("agent_config_id") or "").replace("-", "").lower() == SAW
            and os.getenv("WEMA_DEV_TRANSACTION_DEMO") == "1"
            and bool(os.getenv("WEMA_SAVED_TRANSFER_ORIGIN")))


def bind_dispatch(bridge):
    """Consume the dashboard bootstrap once, never from caller-supplied data."""
    ctx = bridge.ctx
    room = str(getattr(ctx.room, "name", "") or "")
    job = payload(getattr(getattr(ctx, "job", None), "metadata", ""))
    if not room.startswith("rvc-livekit-") and "session_token" not in job:
        return
    bridge.saved_dispatch = None
    try:
        from latency_lab.session_identity import verify_session_token
        claims = verify_session_token(str(job.get("session_token") or ""),
                                      os.getenv("AGENT_CONFIG_SERVICE_TOKEN", ""))
        subject = claims["end_user_id"]
        # The public route supplies only an email or normalized +phone.
        if ("@" in subject or subject.startswith("+") or subject != claims.get("voice_auth_owner")
                or claims["room_name"] != room or not claims["participant_identity"]):
            return
        bridge.saved_dispatch = (room, claims["participant_identity"], subject,
                                 claims["business_id"], claims["config_agent_id"],
                                 claims["wema_context"]["customer_id"])
    except (KeyError, ValueError, TypeError, AttributeError):
        return


def customer(bridge):
    caller = bridge.caller()
    data = bridge.userdata
    if bridge.closed or caller is None or not scoped(data):
        return None
    meta = payload(getattr(caller, "metadata", ""))
    context = meta.get("wema_context") or {}
    if not isinstance(context, dict):
        return None
    cif = str(context.get("customer_id") or "").strip()
    room = str(getattr(bridge.ctx.room, "name", "") or "")
    if room.startswith("rvc-livekit-") or hasattr(bridge, "saved_dispatch"):
        bound = getattr(bridge, "saved_dispatch", None)
        business, agent = meta.get("business_id"), meta.get("config_agent_id")
        if (not bound or bound != (room, caller.identity, meta.get("end_user_id"), business, agent, cif)
                or meta.get("identity_type") not in (None, "sdk")
                or str(business).replace("-", "").lower() != str(data.get("business_id")).replace("-", "").lower()
                or str(agent).replace("-", "").lower() != SAW):
            return None
    elif meta.get("identity_type") != "sdk":
        return None
    if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", cif) and cif != "SDK_DIAGNOSTIC" and cif == data.get("wema_customer_id"):
        return cif
    return None


async def _get(path):
    origin = os.environ["WEMA_SAVED_TRANSFER_ORIGIN"]
    url = urlsplit(origin)
    if url.scheme != "https" or not url.netloc.endswith(".apps.alatarodev.westeurope.aroapp.io") or url.path or url.query or url.fragment:
        raise ValueError("Invalid transfer origin")
    # Keep the caller ID out of HTTP request logs and never forward connector credentials.
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4)) as client:
        async with client.get(origin + path,
                              allow_redirects=False, headers={"Accept": "application/json"}) as response:
            if response.status != 200:
                raise ValueError("Lookup unavailable")
            raw = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                raw.extend(chunk)
                if len(raw) > 2_000_000:
                    raise ValueError("Response too large")
            result = payload(raw.decode())
    if result.get("hasError") is not False:
        raise ValueError("Bank read failed")
    return result.get("result")


async def fetch(cif):
    rows = await _get("/api/Beneficiary/GetAllBeneficiaries/" + cif)
    if not isinstance(rows, list):
        raise ValueError("Invalid saved recipients")
    return rows


def tokens(value):
    text = unicodedata.normalize("NFKD", str(value or "").casefold())
    return re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c)))


def same_name(a, b):
    return bool(tokens(a)) and sorted(tokens(a)) == sorted(tokens(b))


def request_turns(bridge):
    turns = caller_turns(bridge.session, bridge.history_start)
    for i in range(len(turns)-1, -1, -1):
        if re.search(r"\b(?:send|transfer|pay)\b", turns[i]):
            return turns[i:]
    return []


def spoken(query, turns):
    phrase = " ".join(tokens(query))
    return bool(phrase) and any(" " + phrase + " " in " " + " ".join(tokens(t)) + " " for t in turns)


def resolve(rows, name, bank):
    words = tokens(name)
    matches = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Invalid beneficiary")
        official = tokens(row.get("destinationAccountName"))
        nick = tokens(row.get("nickName"))
        if not words or not (words == nick or (len(set(words)) == len(words) and set(words) <= set(official))):
            continue
        code = str(row.get("destinationBankCode") or "")
        account = str(row.get("destinationAccountNumber") or "")
        label = bank_key(row.get("destinationBankName"))
        if bank and not ((bank_key(bank) in WEMA and code == "035") or
                         bank_key(bank).removesuffix("bank") == label.removesuffix("plc").removesuffix("bank")):
            continue
        if (row.get("currency") != "NGN" or not official or not re.fullmatch(r"\d{10}", account)
                or not re.fullmatch(r"\d{3}(?:\d{3})?", code)):
            return None, MANUAL
        matches[code, account] = row
    if len(matches) != 1:
        return None, AMBIGUOUS if matches else NO_MATCH
    return next(iter(matches.values())), None


def amount_reply(text):
    """A complete reply to the NGN question, never a substring or a conversion."""
    text = text.lower().strip(" .,!?")
    text = re.sub(r"^(?:i said|i mean|i meant|that's|that is|it's|make it)[ ,]+", "", text)
    text = re.sub(r"^(?:₦|ngn\s*)\s*", "", text)
    text = re.sub(r"(?:\s+naira)?(?:,?\s+please)?$", "", text).strip()
    if re.fullmatch(r"(?:\d{1,9}|\d{1,3}(?:,\d{3}){1,2})(?:\.\d{1,2})?", text):
        value = text.replace(",", "")
        return value if Decimal(value) > 0 else None
    text = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text).replace(" and ", " ")
    numbers = {word: n for n, word in enumerate(ONES)}
    numbers.update({word: n * 10 for n, word in enumerate(TENS) if word})
    total = group = 0
    for word in text.split():
        if word in numbers:
            group += numbers[word]
        elif word == "hundred":
            group *= 100
        elif word in ("thousand", "million"):
            total += group * (1000 if word == "thousand" else 1000000)
            group = 0
        else:
            return None
    value = total + group
    if 0 < value < 10**9 and words(value) == text:
        return str(value)
    return None


def money(turns, amount, asked, name, bank):
    value = str(amount or "").replace(",", "")
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", value) or Decimal(value) <= 0:
        return None
    if turns and re.search(r"\b(?:he|she|they) said\b", turns[-1]):
        return None
    if asked and turns:
        explicit = amount_reply(turns[-1])
        if explicit:
            return value if Decimal(explicit) == Decimal(value) else None
    # A name/bank-only clarification can follow an explicit transfer amount.
    # Never skip an intervening number, correction or change of currency.
    details = tokens(name) + tokens(bank)
    if bank:
        details += ["at", "bank", "with"]
    while len(turns) > 1 and set(tokens(turns[-1])) <= set(details):
        turns = turns[:-1]
        asked = False
    if amount_evidence(turns, Decimal(value), asked):
        return value
    return None


def grounded(turns, name, bank):
    if not turns or len(name) > 100 or len(bank) > 100 or not re.search(r"[^\W\d_]{2}", name):
        return False
    if re.search(r"\b(?:cancel|stop|instead|not|wrong|don't|never mind|airtime|data bundle)\b|\d{10}", " ".join(turns)):
        return False
    if bank and not spoken(bank, turns):
        return False
    if not spoken(name, turns) or bank_key(name) in {"money", "transfer", "send", "someone", "somebody", "beneficiary"}:
        return False
    # A model must not shorten a full spoken name to a different saved first
    # name. Ask for clarification when a name immediately follows the query.
    for text in reversed(turns):
        phrase = " ".join(tokens(name))
        words = " ".join(tokens(text))
        if not spoken(name, [text]):
            continue
        tail = (" " + words + " ").split(" " + phrase + " ", 1)[1].strip().split()
        if tail and tail[0].isalpha() and tail[0] not in {
                "at", "with", "please", "in", "on", "using", "from", "for", "the", "to", "now",
                "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"}:
            if not bank or not tokens(bank) or tail[0] != tokens(bank)[0]:
                return False
        return True
    return False


DEMO_PREFIX = "saved-demo-"


async def interbank_demo(bridge, row, body):
    """Read-only simulation. The directory is redundant for a saved, verified code."""
    code, account = body["bank"], body["recipient_account"]
    if not scoped(bridge.userdata) or not (re.fullmatch(r"\d{3}(?:\d{3})?", code)
                                           and re.fullmatch(r"\d{10}", account)):
        raise ValueError("Invalid saved destination")
    funds, recipient = await asyncio.gather(
        bridge.post("/v1/tools/wema_get_balance", {}, silent=True),
        _get(f"/api/Shared/AccountNameEnquiry/{code}/{account}"))
    snapshot = {}
    if not account_snapshot(snapshot, funds):
        raise ValueError("Cannot verify debit account")
    selected = body.get("source_account") or snapshot["wema_preferred_account"]
    if not re.fullmatch(r"\d{4}|\d{10}", selected):
        raise ValueError("Invalid source account")
    sources = [a for a in snapshot["wema_accounts"] if a["account_number"].endswith(selected)]
    if len(sources) != 1 or sources[0]["currency"] != "NGN":
        raise ValueError("Ambiguous debit account")
    if Decimal(sources[0]["available_balance"]) < Decimal(body["amount"]):
        return {"status": "blocked", "message": "There are insufficient funds for that transfer."}
    if (not isinstance(recipient, dict) or recipient.get("bankCode") != code
            or recipient.get("accountNumber") != account or recipient.get("currency") != "NGN"
            or not same_name(row["destinationAccountName"], recipient.get("accountName"))):
        raise ValueError("Name enquiry does not match")
    preview = dict(source_account=sources[0]["account_number"], recipient_account=account,
                   recipient_name=recipient["accountName"], bank_name=row["destinationBankName"],
                   bank_code=code, amount=body["amount"], currency="NGN")
    return {"status": "prepared", "data": {"operation_id": DEMO_PREFIX + uuid.uuid4().hex,
                                            "preview": preview, "demo": True}}
