"""Sterling POC inbound case categories. Do not infer a failure from silence."""

import re

NAMES = {
    "failed_transaction": "Failed Transaction",
    "failed_transfer": "Failed Transfer",
    "unauthorized": "Unauthorized Transfer",
    "fraud": "Account Fraud Detected",
    "loan_request": "Loan Request",
    "validation_request": "Validation Request",
}
APPROVAL = "Did you make or approve this transaction? Please answer yes or no."
DETAIL = "What went wrong with the transaction you approved? For example, did a transfer fail or was a card payment declined?"
CHOOSE = "Which type of case is this? Please choose a failed payment, failed transfer, unauthorized transaction, account fraud, loan request or validation request."
KINDS = (APPROVAL, DETAIL, CHOOSE)


def clean(s):
    return re.sub(
        r"[^a-z0-9]+", " ", s.casefold().replace("’", "").replace("'", "")
    ).strip()


def classify(text):
    s = clean(text)

    def has(pattern):
        return re.search(r"\b(?:" + pattern + r")\b", s)

    if has(r"what (?:is|does)|example of|difference between|meaning of"):
        return None
    if has(
        r"(?:not|isnt|wasnt|is not|was not) (?:an? )?(?:unauthori[sz]ed|fraud|failed)"
    ):
        return None
    if has(r"loan (?:request|application)|validation request") and not has(
        r"unauthori[sz]ed|fraud"
    ):
        return (
            "loan_request"
            if has(r"loan (?:request|application)")
            else "validation_request"
        )
    if has(
        r"account (?:fraud|takeover|compromise|hacked)|(?:account|profile|login) (?:has been |was |is )?(?:hacked|compromised|taken over)|hacked my account|identity theft"
    ):
        return "fraud"
    if has(
        r"un ?authori[sz]ed|unrecogni[sz]ed|unknown (?:card )?(?:debit|payment|charge|transaction|transfer)|"
        r"(?:i |customer |caller |client |user )?(?:did not|didnt|never|dont|do not) (?:make|made|initiated?|approved?|authori[sz]ed?|recogni[sz]ed?|perform|do this|consent|send the money|know about)|"
        r"(?:not|wasnt|was not) authori[sz]ed|not (?:approved|initiated|made) by (?:me|the customer)|"
        r"without (?:my )?(?:permission|knowledge|approval|consent|authori[sz]ation)|"
        r"(?:not|wasnt|was not) (?:me|mine|the one who (?:made|sent|did|initiated)|my (?:transaction|transfer|payment))|"
        r"someone (?:else )?(?:used my card|withdrew|made a transfer|transferred)|"
        r"(?:i|na) no (?:do|send|make)|no be me"
    ):
        return "unauthorized"
    if has(r"fraud(?:ulent)?|scam(?:med|mer)?|phishing"):
        return "fraud"
    failed = has(
        r"fail(?:ed|ure)?|declined|unsuccessful|pending|stuck|reversed|timed? out|timeout|debited twice|double debit|charged twice|duplicate|not credited|not dispensed|didnt dispense|did not dispense|no (?:credit|value|cash)|didnt go through|did not go through"
    )
    recipient = has(r"recipient|beneficiary|receiver|destination|other party")
    missing = has(
        r"(?:didnt|did not|hasnt|has not|not|never|no|wasnt|was not|yet to) (?:been |get |see )?(?:receive[ds]?|credited|credit|alert|money|funds|get|arrive[ds]?)"
    )
    if (
        has(r"transfer(?:red)?|sent money|sent funds|sent cash") and (failed or missing)
    ) or (recipient and missing):
        return "failed_transfer"
    if (failed or missing) and has(
        r"transaction|atm|pos|withdrawal|payment|card|purchase|debit(?:ed)?|airtime|cash|bill|charged|account"
    ):
        return "failed_transaction"
    if has(
        r"loan (?:request|application|approval|decision)|(?:request|apply|applying|applied|need|want)(?:ing)? (?:for )?(?:an? )?loan"
    ):
        return "loan_request"
    if has(
        r"validation request|(?:kyc|document|identity|name|address|account|bvn|nin) (?:validation|verification)|(?:validate|verify) (?:my |the )?(?:identity|address|account|name|kyc|document|nin|bvn)"
    ):
        return "validation_request"
    return None


def prompt_for(text):
    return (
        APPROVAL
        if re.search(
            r"\b(?:authori[sz]ed|approved|transaction|debit(?:ed)?|charge|transfer|payment)\b",
            clean(text),
        )
        else CHOOSE
    )


def complaint_kind(label, reason):
    # A specific customer report outranks an incorrect generic tool label.
    identified = classify(reason)
    if identified:
        return identified
    if reason and prompt_for(reason) == APPROVAL:
        return None
    if reason and re.search(
        r"\b(?:not|isnt|wasnt|no|never|dont) (?:an? )?(?:unauthori[sz]ed|fraud|failed)\b",
        clean(reason),
    ):
        return None
    key = clean(label).replace(" ", "_")
    return key if key in NAMES else classify(label)
