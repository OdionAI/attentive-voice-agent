"""Keep evidence local to the current call. Only export a count and outcome."""
import hashlib


def record_attempt(data, wav, verification, accepted):
    if verification.get("http_status") != 200 or verification.get("enrolled") is not True:
        return
    mismatch = verification.get("matched") is False and verification.get("reason") == "below_threshold"
    if not mismatch and not accepted:
        return
    digest = hashlib.sha256(wav).digest()
    seen = data.setdefault("_voice_attempts", set())
    if digest in seen:
        return
    seen.add(digest)
    if mismatch:
        data["_voice_mismatches"] = data.get("_voice_mismatches", 0) + 1
    data["_voice_last_passed"] = accepted


def handoff_fields(data):
    count = data.get("_voice_mismatches", 0)
    if count < 2:
        return {}
    return {"voice_review": {"mismatches": count, "later_match": data.get("_voice_last_passed") is True}}
