"""Caller-only evidence for Wema NGN transfer preparation."""
from __future__ import annotations

import re
from decimal import Decimal

SAW = "f90e2db36e124b4f94fa905b83a2adfd"
WEMA = {"wema", "wemabank", "wemabankplc", "alat", "alatbywema", "035"}
ASK_AMOUNT = "How much would you like to transfer in naira?"
ASK_BANK = "Which bank are you sending to?"
ASK_ACCOUNT = "What is the recipient's ten-digit account number?"
ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()
DIGITS = {word: str(i) for i, word in enumerate(ONES[:10])}
DIGITS["oh"] = "0"
NUMBER = re.compile(r"\b(?:" + "|".join(ONES + TENS[2:] + ["hundred", "thousand", "million"]) + r"|\d+(?:\.\d+)?)\b")


def bank_key(text):
    return re.sub("[^a-z0-9]", "", str(text or "").lower())


def words(n):
    if n < 20:
        return ONES[n]
    for divisor, label in ((1000000, "million"), (1000, "thousand"), (100, "hundred"), (10, "")):
        if n >= divisor:
            count, remainder = divmod(n, divisor)
            prefix = words(count) + " " + label if label else TENS[count]
            return prefix + (" " + words(remainder) if remainder else "")


def caller_turns(session, start):
    # Never use system examples, tool results, model speech or interim ASR.
    items = session.history.items[start:]
    turns = []
    for item in items:
        if getattr(item, "role", None) != "user":
            continue
        text = (item.text_content or "").lower().strip()
        if re.search(r"\b(cancel|forget it|never mind|another transfer|new transfer|airtime|data bundle)\b", text):
            turns.clear()
        if text:
            turns.append(text)
    return turns[-12:]


def stated_amount(text, amount):
    """Accept a whole amount phrase, never a substring of a larger number."""
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", text).strip(" .,!?")
    if re.search(r"\b(euros?|dollars?|pounds?|cedis?|usd|eur|gbp|kobo|not|don't|didn't|cancel|or|airtime|data|balance|minus|negative)\b|[$€£-]", text):
        return False
    # Strip a full account number before comparing money. Individual digit
    # sequences (including split account fragments) are never money words.
    text = re.sub(r"\b\d{10}\b", " ", text)
    text = re.sub(r"\b(?:" + "|".join(DIGITS) + r")\b(?:[ ,]+(?:" + "|".join(DIGITS) + r")\b){2,}", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    tokens = list(NUMBER.finditer(text))
    if not tokens:
        return False
    prefix, suffix = text[:tokens[0].start()], text[tokens[-1].end():]
    phrase = text[tokens[0].start():tokens[-1].end()].replace(" and ", " ")
    if re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", phrase):
        matches = Decimal(phrase) == amount
    else:
        matches = amount == int(amount) and phrase == words(int(amount))
    if not matches:
        return False
    # Require a transfer or money cue, or a standalone spoken amount.
    return bool(re.search(r"(?:\b(?:send|transfer|amount is|make it|ngn)|₦)\s*$", prefix)
                or re.match(r"\s*(?:naira|ngn)\b", suffix)
                or (not prefix and suffix.strip(" .,") in ("", "please") and not phrase.isdigit()))


CONTACT_CHECK = re.compile(
    r"(?:(?:hello|hey|yeah)[ ,.]+)?"
    r"(?:(?:did|can|could) you (?:hear|get|catch) (?:me|that|the details)"
    r"(?: i (?:sent|gave you|said))?(?: already)?|are you (?:still )?there|hello)"
)
ACCOUNT_ANSWER = re.compile(
    r"(?:(?:the )?account(?: number)? is )?"
    r"(?:\d{10}|(?:(?:" + "|".join(DIGITS) + r")\b[ ,.]*){3,10})"
)


def amount_evidence(turns, amount, asked_amount):
    """Look back only through continuations, never past a correction."""
    for offset, text in enumerate(reversed(turns[-5:])):
        text = text.strip(" .,!?")
        numeric = re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", text.replace(",", ""))
        if not offset and asked_amount and numeric:
            text = "transfer " + text
        if stated_amount(text, amount):
            return True
        if CONTACT_CHECK.fullmatch(text) or ACCOUNT_ANSWER.fullmatch(text):
            continue
        if re.fullmatch(r"(?:(?:the )?bank is |it's )?(?:wema|alat)(?: bank)?", text):
            continue
        # ASR can emit a short trailing fragment after a complete sentence.
        # Ignore only a non-numeric fragment, never currency or a correction.
        if not offset and re.fullmatch(r"(?:it['’]s|that['’]s|and|uh|um)(?: (?:when|my|the|is|bank)){0,3}", text):
            continue
        return False
    return False


def missing_detail(turns, args, *, asked_amount=False):
    if not turns:
        return ASK_AMOUNT
    raw = str(args.get("amount") or "").replace(",", "")
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", raw) or Decimal(raw) <= 0:
        return ASK_AMOUNT
    amount = Decimal(raw)
    if not amount_evidence(turns, amount, asked_amount):
        return ASK_AMOUNT
    bank = bank_key(args.get("bank"))
    text = " ".join(turns)
    if bank in WEMA:
        if not re.search(r"\b(?:wema|alat)\b", text):
            return ASK_BANK
    else:
        name = bank.removesuffix("bank")
        if len(name) < 3 or name.isdigit() or not any(
                name in bank_key(t) for t in turns):
            return ASK_BANK
    account = str(args.get("recipient_account") or "")
    digits = re.sub(r"\b(?:" + "|".join(DIGITS) + r")\b", lambda m: DIGITS[m[0]], text)
    sequences = re.findall(r"(?<!\d)\d(?:[\s.,-]*\d){9}(?!\d)", digits)
    if not re.fullmatch(r"\d{10}", account) or not sequences or re.sub(r"\D", "", sequences[-1]) != account:
        return ASK_ACCOUNT
    return None


def transfer_confirmation(preview, args):
    """Render only the verified connector fields. Never read a full account."""
    if not isinstance(preview, dict) or preview.get("currency") != "NGN":
        return None
    amount = str(preview.get("amount") or "")
    requested = str(args.get("amount") or "").replace(",", "")
    if not all(re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", s) for s in (amount, requested)):
        return None
    value = Decimal(amount)
    if value <= 0 or value != Decimal(requested):
        return None
    source = str(preview.get("source_account") or "")
    recipient = str(preview.get("recipient_account") or "")
    if not all(re.fullmatch(r"\d{10}", s) for s in (source, recipient)):
        return None
    if recipient != str(args.get("recipient_account")):
        return None
    selected = str(args.get("source_account") or "")
    if selected and not source.endswith(selected):
        return None
    name = str(preview.get("recipient_name") or "").strip()
    bank = str(preview.get("bank_name") or "").strip()
    if not name or not bank or re.search(r"\d{10}", name + bank):
        return None
    if bank_key(args.get("bank")) in WEMA and bank_key(bank) not in WEMA:
        return None

    def ending(number):
        return " ".join(ONES[int(digit)] for digit in number[-4:])

    naira, kobo = divmod(int(value * 100), 100)
    money = words(naira) + " naira"
    if kobo:
        money += " and " + words(kobo) + " kobo"
    return (f"I can transfer {money} to {name} at {bank}, account ending {ending(recipient)}, "
            f"from your account ending {ending(source)}. Should I go ahead?")


def purchase_confirmation(preview, args, workflow):
    if not isinstance(preview, dict) or preview.get("currency") != "NGN":
        return None
    source = str(preview.get("source_account") or "")
    from agent.wema_caller_context import phone as local_phone
    phone = local_phone(preview.get("phone_number"))
    network = str(preview.get("network") or "").strip()
    amount = str(preview.get("amount") or "")
    if (not re.fullmatch(r"\d{10}", source) or not source.endswith(str(args.get("source_account") or ""))
            or not re.fullmatch(r"0\d{10}", phone) or phone != local_phone(args.get("phone_number"))
            or not re.fullmatch(r"[A-Za-z0-9 ]{2,20}", network) or re.search(r"\d{4}", network)
            or bank_key(network) != bank_key(args.get("network"))
            or not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", amount) or Decimal(amount) <= 0):
        return None
    if workflow == "airtime":
        requested = str(args.get("amount") or "").replace(",", "")
        if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", requested) or Decimal(requested) != Decimal(amount):
            return None
        product = "airtime"
    else:
        if not args.get("package_id") or str(args["package_id"]) != str(preview.get("package_id")):
            return None
        plan = str(preview.get("package_name") or "").strip()
        if not re.fullmatch(r"[\w .+()/-]{1,80}", plan) or len(re.sub(r"\D", "", plan)) >= 10:
            return None
        product = plan + " data"
    naira, kobo = divmod(int(Decimal(amount)*100), 100)
    price = words(naira) + " naira" + (" and " + words(kobo) + " kobo" if kobo else "")
    def ending(value):
        return " ".join(ONES[int(digit)] for digit in value[-4:])
    return (f"I can buy {network} {product} for {price} for the line ending in {ending(phone)}, "
            f"from your account ending in {ending(source)}. Should I go ahead?")
