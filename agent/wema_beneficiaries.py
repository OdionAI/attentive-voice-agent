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
PURCHASES (overrides earlier preview instructions):
"By a time for my number" and "By time for my number" mean buy airtime for my line.
Call wema_prepare_airtime_purchase or wema_prepare_data_purchase BEFORE asking
for approval. The app alone reads the preview and asks for confirmation.
Never offer your own confirmation, read a whole number, or repeat the preview.
For phone or account endings use the final four digits only.

SAVED TRANSFER RECIPIENTS (takes priority over manual transfer instructions):
Use wema_list_saved_recipients for a requested list. Never use transaction
history to find beneficiaries. Use the caller's original spelling even if
unusual. The app handles suggestions and reads each verified preview.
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
    turns = [t for t in caller_turns(bridge.session, bridge.history_start) if not is_prompt(t)]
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
    text = re.sub(r"^hundred(?= naira$|$)", "one hundred", text)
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


LIST = "wema_list_saved_recipients"
LIST_SCHEMA = dict(name=LIST, description="Read the caller's saved transfer recipients, three at a time. Only on an explicit list request.",
                   parameters={"type": "object", "properties": {}})
MORE = re.compile(r"(?:yes[, ]+)?(?:next(?: three| page)?|more|continue|(?:show|read|list) (?:me )?(?:more|the next three))")
YES = re.compile(r"(?:yes|yeah|correct|that's right|that is correct|yes please|yes that's right)")


def list_intent(text):
    t = " ".join(tokens(text))
    return (bool(re.search(r"\b(?:beneficiaries|beneficiary list|saved (?:payees|recipients))\b", t))
            and bool(re.search(r"\b(?:list|who|see|show|read|tell|check|name|view)\b", t))
            and not re.search(r"\b(?:send|transfer to|pay|delete|remove|add|not|cancel|stop|hide|clear)\b", t))


def label(row):
    name = str(row.get("destinationAccountName") or "").strip()
    if len(name) <= 90 and name and all(c.isalpha() or c in " -'’." for c in name):
        return name
    return ""


def identity(row):
    return (row.get("destinationBankCode"), row.get("destinationAccountNumber"),
            tuple(tokens(row.get("destinationAccountName"))))


def suggest(rows, name, bank):
    from agent.wema_names import one_edit
    query = tokens(name)
    if not query or not all(w.isalpha() for w in query):
        return None, None
    candidates = {}
    for row in rows:
        if not label(row):
            continue
        official = tokens(label(row))
        near = False
        for target in [official, tokens(row.get("nickName"))]:
            if not target:
                continue
            # Never drop a conflicting surname or silently choose a near tie.
            if len(query) == 1:
                near |= any(one_edit(query[0], word) for word in target)
            elif len(query) == len(target):
                diffs = [(x,y) for x,y in zip(query,target) if x != y]
                near |= len(diffs) == 1 and one_edit(*diffs[0])
            if len(query) > 1 and "".join(query) in target:
                near = True
        bank_alias = bank_key(bank) in {"wima", "wimabank", "wimmer", "wimmerbank"}
        hint = "Wema" if bank_alias else ("Zenith Bank" if bank_key(bank) in {"zenit", "zenitbank"} else bank)
        if not near and not (hint != bank and set(query) <= set(official)):
            continue
        found, _ = resolve([row], label(row), hint)
        if found:
            candidates[identity(row)] = row
    if len(candidates) > 1:
        return None, AMBIGUOUS
    if not candidates:
        return None, None
    row = next(iter(candidates.values()))
    bank_text = " at Wema Bank" if row["destinationBankCode"] == "035" else ""
    return row, f"Did you mean {label(row)}{bank_text}?"


def is_prompt(text):
    t = " ".join(tokens(text))
    return bool(re.fullmatch(r"(?:how much (?:naira )?would you like to (?:transfer|send)(?: in naira| now)?|"
                             r"are you still (?:with me|there)(?: or| on the transfer)?|"
                             r"(?:please )?check (?:your|my) phone and approve (?:with |the )?face id)", t))


def last_user(bridge):
    items = bridge.session.history.items[bridge.history_start:]
    return next(((item.text_content or "").lower().strip(" .,!?") for item in reversed(items)
                 if getattr(item, "role", None) == "user"), "")


def user_count(bridge):
    return sum(getattr(item, "role", None) == "user" for item in bridge.session.history.items)


def echoed(bridge, text):
    if not is_prompt(text):
        return False
    for item in reversed(bridge.session.history.items):
        role = getattr(item, "role", None)
        if role == "assistant":
            prior = item.text_content or ""
            return is_prompt(prior) and tokens(prior)[:2] == tokens(text)[:2]
        if role == "user" and tokens(item.text_content) != tokens(text):
            break
    return False


def named_request(text):
    # Preserve the ASR spelling for simple requests instead of letting the
    # language model guess a different recipient or bank.
    match = re.fullmatch(r"(?:please )?(?:send|transfer) (?:(.+?) )?to ([a-z]{3,30})"
                         r"(?: at ([a-z ]{2,35}bank))?", text.lower().strip(" .,?!"))
    if not match or match[2] in {"someone", "somebody", "account", "the", "bank", "another", "myself"}:
        return None
    args = {"recipient_name": match[2]}
    if match[1] and match[1] != "money":
        amount = amount_reply(match[1])
        if not amount:
            return None
        args["amount"] = amount
    if match[3]:
        args["bank"] = match[3]
    return NAME, args
