"""Access Bank Teni only. Use a dedicated AICC test owner. No automatic fan-out."""

import hashlib
import hmac
import http.client
import json
import os
import re
import sqlite3
import urllib.parse
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer

BUSINESS = "ad81356943b14898a8a78f93cf3843e3"
AGENT = "9da5bde3f27b462b8dacc0a7642e14f2"
FIELDS = dict(
    reason="What happened",
    complaint_type="Complaint type",
    amount="Transaction amount",
    account_number="Account number affected",
    incident_time="Date and time of incident",
    transaction_reference="Transaction reference",
    channel="Channel",
)
READS = {"get_case_comments", "get_case_closure", "case_status"}
WRITES = {"create_complaint_case", "update_complaint_case", "close_complaint_case"}
UNAVAILABLE = (
    "I couldn't verify a unique case for this line. Please check the last four digits and use the line that logged the case."
)


def result(message, status="success"):
    return dict(status=status, message=message)


def require(condition):
    if not condition:
        raise ValueError("Access case check failed")


class AICC:
    """Small Case 2.0 client. Never follow redirects or retry a write."""

    def __init__(self, cfg):
        parsed = urllib.parse.urlsplit(cfg["domain"])
        require(
            parsed.scheme == "https"
            and parsed.hostname
            and not parsed.username
            and parsed.path in ("", "/")
        )
        self.host = parsed.netloc
        self.cfg = cfg
        self.token = None

    def request(self, method, path, data, headers):
        conn = http.client.HTTPSConnection(self.host, timeout=4)
        try:
            conn.request(method, path, data, headers)
            response = conn.getresponse()
            require(response.status in (200, 201))
            return json.loads(response.read(1048576))
        finally:
            conn.close()

    def call(self, path, body=None):
        if self.token is None:
            auth = self.request(
                "POST",
                "/baas/auth/v1.0/oauth2/token",
                urllib.parse.urlencode(
                    dict(
                        grant_type="client_credentials",
                        client_id=self.cfg["client_id"],
                        client_secret=self.cfg["client_secret"],
                    )
                ),
                {"Content-Type": "application/x-www-form-urlencoded"},
            )
            self.token = auth["access_token"]
        data = self.request(
            "GET" if body is None else "POST",
            "/service/AICC__Case/1.0.0/openapi/" + path,
            None if body is None else json.dumps(body),
            {"Content-Type": "application/json", "access-token": self.token},
        )
        require(str(data.get("resCode")) == "0")
        return data.get("result") or {}


if __package__:
    from .teni_types import complaint_kind, prompt_for
else:
    from teni_types import complaint_kind, prompt_for


def phase(info):
    groups = {
        "closed": {"closed", "completed", "complete"},
        "resolved": {"resolved"},
        "open": {"open", "new", "created", "reopened"},
        "assigned": {"assigned"},
        "pending": {"pending", "on hold", "suspended"},
        "in progress": {"processing", "in progress", "inprogress"},
    }
    def classify(value):
        return next((k for k, names in groups.items()
                     if str(value).strip().lower() in names), None)
    current = classify(info.get("status") or info.get("state"))
    state = classify(info.get("state"))
    terminal = {"closed", "resolved"}
    if info.get("closedDate") and current not in terminal:
        return None
    if state and current != state and (state in terminal or current in terminal):
        return None
    return current


def closed(info):
    return phase(info) == "closed"


def stamp(value):
    try:
        return datetime.strptime(str(value), "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return datetime.min


def summary(info, trace, cfg, name):
    status = phase(info)
    if not status:
        return result("I couldn't confirm the current status.", "unavailable")
    terminal = status in {"closed", "resolved"}
    events = sorted((e for e in trace if e.get("caseId") == info["id"]),
                    key=lambda e: stamp(e.get("createdDate")), reverse=True)
    latest = next((e for e in events if e.get("type") == "CustomerUpdate"), {})
    message = cfg.get("approved_comments", {}).get(latest.get("description"))
    reason = cfg.get("approved_reasons", {}).get(info.get("closedReason"))
    date = stamp(info.get("closedDate") if terminal else info.get("lastModifiedDate"))
    if date == datetime.min and events and not terminal:
        date = stamp(events[0].get("createdDate"))
    parts = ["Your case is " + status + "."]
    if date != datetime.min:
        parts.append(("Closed on " if terminal else "Last updated on ") +
                     date.strftime("%d %B %Y") + ".")
    if terminal:
        if reason:
            parts.append(reason)
        elif status == "closed":
            parts.append("I can't confirm the resolution from the closure record.")
    else:
        if message:
            parts.append(message)
        elif any(e.get("type") == "CaseUpdate" for e in events):
            parts.append("Your complaint details were updated.")
        elif name == "get_case_comments":
            parts.append("There is no approved customer update available.")
    return result(" ".join(parts))


WAT = timezone(timedelta(hours=1))


def incident_time(value, now):
    text = value.lower().strip().replace(".", "")
    if not re.search(r"\b(today|yesterday)\b", text):
        return value
    text = re.sub(r"\s+", " ", text.replace(",", " ")).strip()
    text = re.sub(r"\s+wat$", "", text)
    day = "yesterday" if "yesterday" in text else "today"
    clock = re.fullmatch(rf"{day} (?:at )?(.+)|(?:at )?(.+?) {day}", text)
    if not clock:
        return None
    raw = clock[1] or clock[2]
    raw = {"noon": "12 pm", "midnight": "12 am"}.get(raw, raw)
    match = re.fullmatch(
        r"(\d{1,2})(?::([0-5]\d))?\s*(am|pm|in the morning|in the afternoon|in the evening)?", raw
    )
    if not match:
        return None
    hour, minute, period = int(match[1]), int(match[2] or 0), match[3]
    if period:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (0 if period in ("am", "in the morning") else 12)
    elif not match[2] or hour > 23 or (1 <= hour <= 12 and len(match[1]) == 1):
        return None
    when = now.astimezone(WAT).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day == "yesterday":
        when -= timedelta(days=1)
    return when.strftime("%Y-%m-%d %H:%M WAT") if when <= now else None


def describe(fields):
    return "\n".join(
        label + ": " + fields.get(k, "not provided") for k, label in FIELDS.items()
    )


class Cases:
    def __init__(self, db, cfg, client=AICC):
        self.db, self.cfg, self.client = db, cfg, client
        require(
            cfg["business"] == BUSINESS
            and cfg["agent"] == AGENT
            and cfg["test_only"] is True
            and (cfg.get("non_dialable_contacts") is True or cfg.get("contact_mode") == "verified_or_confirmed")
            and cfg["owner"]
            and cfg["creator"]
            and len(cfg["registry_key"]) >= 32
            and cfg["lines"]
        )
        db.executescript(
            """
        CREATE TABLE IF NOT EXISTS cases (id TEXT PRIMARY KEY, party TEXT, number TEXT, suffix TEXT);
        CREATE INDEX IF NOT EXISTS by_caller ON cases(party,suffix);
        CREATE TABLE IF NOT EXISTS direct_contacts (id TEXT PRIMARY KEY);
        CREATE TABLE IF NOT EXISTS assigned_owners (id TEXT PRIMARY KEY, owner TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS writes (request TEXT PRIMARY KEY, party TEXT, response TEXT);
        """
        )

    def tracking(self, cid, num, party):
        # A portable reference is a capability, never a sequential case number.
        payload = json.dumps(["teni-chat-read-v1", BUSINESS, AGENT, self.cfg["domain"], cid, num, party])
        tag = hmac.digest(self.cfg["registry_key"].encode(), payload.encode(), "sha256")
        return "T" + tag.hex()[:20].upper() + num[-4:]

    def chat_status(self, req):
        denied = result("Unable to verify this reference.", "unavailable")
        if (req.get("business") != BUSINESS or req.get("agent") != AGENT
                or self.cfg.get("contact_mode") != "verified_or_confirmed"
                or set(req) != {"business", "agent", "reference", "receipts"}):
            return denied
        ref, receipts = req["reference"], req["receipts"]
        if not (isinstance(ref, str) and re.fullmatch(r"(?:T[A-F0-9]{20})?[0-9]{4}", ref)
                and isinstance(receipts, list) and len(receipts) <= 100
                and all(isinstance(x,str) and re.fullmatch("[a-f0-9]{64}", x) for x in receipts)):
            return denied
        rows = self.db.execute(
            "SELECT id,number,party FROM cases JOIN direct_contacts USING(id) WHERE suffix=?",
            (ref[-4:],)).fetchall()
        if len(ref) == 4:
            # Only this conversation's confirmed creation turns prove prior access.
            parties = set()
            for request in receipts:
                key = hashlib.sha256(("chat:" + request).encode()).hexdigest()
                row = self.db.execute("SELECT party FROM writes WHERE request=? AND response IS NOT NULL", (key,)).fetchone()
                if row:
                    parties.add(row[0])
            matches = [row for row in rows if row[2] in parties]
        else:
            matches = [row for row in rows if hmac.compare_digest(self.tracking(*row), ref)]
        if len(matches) != 1:
            return denied
        cid, num, party = matches[0]
        try:
            info, trace = self.fetch(self.client(self.cfg), cid, None, chat_read=True)
            require(info["caseNo"] == num and info["origin"] == "webchat")
            return summary(info, trace, self.cfg, "case_status")
        except Exception:
            return result("Unable to confirm the latest status.", "unknown")

    def invoke(self, req, *, chat=False):
        if req.get("business") != BUSINESS or req.get("agent") != AGENT:
            return result(UNAVAILABLE, "denied")
        direct = self.cfg.get("contact_mode") == "verified_or_confirmed"
        if chat:
            if not (direct and req.get("name") == "create_complaint_case"
                    and req.get("confirmed") is True
                    and re.fullmatch("[0-9a-f]{64}", req.get("chat_key", ""))):
                return result(UNAVAILABLE, "denied")
        elif req.get("caller") not in self.cfg["lines"]:
            return result(UNAVAILABLE, "denied")
        phone = req["caller"]
        require((not direct and phone in ("fixture-A", "fixture-B"))
                or re.fullmatch(r"\+234[789][0-9]{9}", phone))
        name, args = req["name"], req["args"]
        if name == "get_current_time" and args == {}:
            now = datetime.now(timezone(timedelta(hours=1)))
            return result(now.strftime("In Nigeria it is %A, %d %B %Y at %I:%M %p."))
        require(name in READS | WRITES and isinstance(args, dict))
        require(
            all(
                isinstance(x, str)
                and 0 < len(x.strip()) <= 512
                and not re.search(r"[\x00-\x1f]", x)
                for x in args.values()
            )
        )
        identity = [BUSINESS, AGENT, self.cfg["domain"], self.cfg["owner"], phone]
        if chat:
            identity.extend(["webchat", req["chat_key"]])
        party = hmac.digest(
            self.cfg["registry_key"].encode(), json.dumps(identity).encode(), "sha256"
        ).hex()
        marker = "000" + str(int(party, 16) % 100000000).zfill(8)
        if not direct or (name != "create_complaint_case" and not self.db.execute(
            "SELECT 1 FROM cases JOIN direct_contacts USING(id) WHERE party=? AND suffix=?",
            (party, args.get("case_number"))).fetchone()):
            phone = marker
        if name == "create_complaint_case":
            require(args.keys() <= FIELDS.keys())
            missing = [
                FIELDS[k]
                for k in (("reason",) if complaint_kind(args.get("complaint_type",""),args.get("reason","")) in ("loan_request","validation_request") else ("reason", "account_number", "amount", "incident_time"))
                if not args.get(k)
            ]
            if missing:
                return result(
                    "Please provide " + ", ".join(missing) + ".", "needs_details"
                )
        else:
            require(re.fullmatch("[0-9]{4}", args.get("case_number", "")))
            if name == "update_complaint_case":
                require(
                    len(args) > 1 and args.keys() <= FIELDS.keys() | {"case_number"}
                )
            else:
                require(set(args) == {"case_number"})
        if name == "create_complaint_case" or "complaint_type" in args:
            kind = complaint_kind(
                args.get("complaint_type", ""), args.get("reason", "")
            )
            if kind not in self.cfg["types"]:
                return result(prompt_for(args.get("reason", "")), "needs_details")
            args = dict(args, complaint_type=kind)
        if "incident_time" in args:
            timestamp = incident_time(args["incident_time"], datetime.now(WAT))
            if not timestamp:
                return result("Please confirm the incident date and time, including AM or PM.", "needs_details")
            args = dict(args, incident_time=timestamp)
        client = self.client(self.cfg)
        if name in WRITES:
            key = req["request"]
            require(re.fullmatch("[0-9a-f]{64}", key))
            if chat:
                key = hashlib.sha256(("chat:" + key).encode()).hexdigest()
            with self.db:
                if not self.db.execute(
                    "INSERT OR IGNORE INTO writes VALUES(?,?,NULL)", (key, party)
                ).rowcount:
                    row = self.db.execute(
                        "SELECT response FROM writes WHERE request=? AND party=?",
                        (key, party),
                    ).fetchone()
                    if row and row[0]:
                        return json.loads(row[0])
                    return result(
                        "I couldn't confirm that request. Please check the case status before trying again.",
                        "unknown",
                    )
        try:
            if name == "create_complaint_case":
                response = self.create(client, phone, party, args, origin="webchat" if chat else "Voice")
            else:
                response = self.existing(client, phone, party, name, args)
        except Exception:
            return result(
                "I couldn't confirm the case result. Please check the status again later.",
                "unknown",
            )
        if name in WRITES:
            with self.db:
                self.db.execute(
                    "UPDATE writes SET response=? WHERE request=? AND party=?",
                    (json.dumps(response), key, party),
                )
        return response

    def fetch(self, client, cid, phone, *, created=None, chat_read=False):
        require(re.fullmatch("[a-zA-Z0-9_-]{1,100}", cid))
        payload = client.call("case/" + cid)
        info = payload["caseInfo"]
        if created is not None:
            require(all(info.get(k) == created[k] for k in ("description", "origin", "type")))
            owner = info.get("ownerId")
            require(isinstance(owner, str) and re.fullmatch("[a-zA-Z0-9_-]{1,100}", owner))
        else:
            binding = self.db.execute("SELECT owner FROM assigned_owners WHERE id=?", (cid,)).fetchone()
            owner = binding[0] if binding else self.cfg["owner"]
        require(
            info.get("id") == cid
            and (
                info.get("ownerId") == owner
                or (
                    info.get("state") == "Completed"
                    and info.get("status") == "Completed"
                    and info.get("closedDate")
                    and self.cfg.get("completion_owner")
                    and info.get("ownerId")
                    == info.get("createdBy")
                    == self.cfg["completion_owner"]
                )
            )
            and info.get("creatorId") == self.cfg["creator"]
            and info.get("type") in self.cfg["types"].values()
            and ((not chat_read and info.get("contactPhone") == phone)
                 or (chat_read and info.get("contactPhone") == info.get("contactNumber")
                     and re.fullmatch(r"[+]234[789][0-9]{9}", info.get("contactPhone") or "")))
            and re.fullmatch("[0-9]{4,32}", info["caseNo"])
        )
        return info, payload.get("caseTrace") or []

    def create(self, client, phone, party, args, *, origin="Voice"):
        kind = args["complaint_type"]
        info = dict(
            title="Access Bank synthetic complaint",
            description=describe(args),
            type=self.cfg["types"][kind],
            origin=origin,
            priority="High" if kind == "fraud" else "Low",
            creatorId=self.cfg["creator"],
            isAutoAssigned=True,
            contactPhone=phone,
        )
        direct = self.cfg.get("contact_mode") == "verified_or_confirmed"
        if direct:
            info.update(contactNumber=phone, dueDate=(
                datetime.now(WAT) + timedelta(minutes=5)).strftime("%Y-%m-%d %H:%M:%S"))
        cid = client.call("case", {"caseInfo": info})["caseId"]
        verified, _ = self.fetch(client, cid, phone, created=info)
        num = verified["caseNo"]
        with self.db:
            self.db.execute("INSERT INTO assigned_owners VALUES(?,?)", (cid, verified["ownerId"]))
            if direct:
                self.db.execute("INSERT INTO direct_contacts VALUES(?)", (cid,))
            self.db.execute(
                "INSERT INTO cases VALUES(?,?,?,?)", (cid, party, num, num[-4:])
            )
        if origin == "webchat":
            return result("Your complaint has been logged. Case number " + num[-4:]
                          + ". For a new chat, keep this private tracking reference: "
                          + self.tracking(cid, num, party))
        return result(
            "Your complaint has been logged. Your reference ends in "
            + ", ".join(num[-4:])
            + ". Please keep those digits for follow-up."
        )

    def existing(self, client, phone, party, name, args):
        rows = self.db.execute(
            "SELECT id,number FROM cases WHERE party=? AND suffix=? LIMIT 2",
            (party, args["case_number"]),
        ).fetchall()
        if len(rows) != 1:
            return result(UNAVAILABLE, "unavailable")
        cid, num = rows[0]
        info, trace = self.fetch(client, cid, phone)
        require(num == info["caseNo"])
        if name in READS:
            return summary(info, trace, self.cfg, name)
        if not phase(info):
            return result("I couldn't confirm the current status.", "unavailable")
        if closed(info) or (phase(info) == "resolved" and name == "update_complaint_case"):
            return result("This case is " + phase(info) + " and cannot be edited.", "closed")
        if name == "close_complaint_case":
            client.call(
                "status/update",
                dict(id=cid, creatorId=self.cfg["creator"], status="Completed"),
            )
            after, _ = self.fetch(client, cid, phone)
            require(after["caseNo"] == num and closed(after))
            return result("Your case has been closed.")
        lines = info["description"].splitlines()
        require(len(lines) == len(FIELDS))
        fields = {}
        for (k, label), line in zip(FIELDS.items(), lines):
            require(line.startswith(label + ": "))
            fields[k] = args.get(k, line[len(label) + 2 :])
        correction = dict(
            id=cid,
            creatorId=self.cfg["creator"],
            description=describe(fields),
            title=info["title"],
        )
        if "complaint_type" in args:
            correction.update(
                type=self.cfg["types"][args["complaint_type"]],
                priority="High" if args["complaint_type"] == "fraud" else "Low",
            )
        client.call("case/modify", {"caseInfo": correction})
        after, _ = self.fetch(client, cid, phone)
        require(
            after["caseNo"] == num
            and after["description"] == correction["description"]
            and after["type"] == correction.get("type", info["type"])
        )
        return result("I have corrected your existing complaint.")


def server(cases, token, port=18205, *, chat_token=None):
    require(len(token) >= 32)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            chat = self.path in ("/chat-create", "/chat-status")
            expected = chat_token if chat else token
            if self.path not in ("/action", "/chat-create", "/chat-status") or not expected or (
                chat and (len(expected) != 64 or expected == token)
            ) or not hmac.compare_digest(
                self.headers.get("Authorization", "").encode(),
                ("Bearer " + expected).encode(),
            ):
                self.send_error(403)
                return
            try:
                n = int(self.headers["Content-Length"])
                require(0 < n <= 16384)
                payload = json.loads(self.rfile.read(n))
                response = (cases.chat_status(payload) if self.path == "/chat-status"
                            else cases.invoke(payload, chat=chat))
            except Exception:
                response = result("The request could not be completed.", "unknown")
            data = json.dumps(response).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    return HTTPServer(("127.0.0.1", port), Handler)


if __name__ == "__main__":
    os.umask(0o077)
    with open("/run/access-cases/sandbox.json") as f:
        settings = json.load(f)
    server(
        Cases(sqlite3.connect("/data/access-cases.sqlite"), settings),
        settings["worker_token"],
    ).serve_forever()
