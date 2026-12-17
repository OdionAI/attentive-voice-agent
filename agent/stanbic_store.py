"""Private sidecar only. Commit enrollment and sample ownership together."""
import hashlib
import re
import time
from contextlib import closing

from . import voice_auth as va


def capture(key, session, samples, rate):
    if not re.fullmatch(r"[a-f0-9]{32}@example.invalid", key) or not re.fullmatch(r"stanbic-[a-f0-9]{32}", session):
        raise ValueError("Missing tester or session")
    if va.voice_auth_store() != "local" or va.voice_auth_embedder() != "wema":
        raise ValueError("Private local model required")
    vector = va.embed_pcm(samples, rate)
    tag = va._wema_engine().model_tag()
    digest = hashlib.sha256(samples.tobytes()).digest()
    with closing(va._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS stanbic_samples(
            owner TEXT, session TEXT, digest BLOB UNIQUE, started INTEGER, tag TEXT)""")
        records = db.execute("SELECT session, started, tag FROM stanbic_samples WHERE owner=?", (key,)).fetchall()
        count = db.execute("SELECT count(*) FROM voice_prints WHERE owner_email=?", (key,)).fetchone()[0]
        if count != len(records) or count >= 3:
            raise ValueError("Enrollment locked")
        now = int(time.time())
        if records and records[0][0] != session:
            if now - records[0][1] < 900:
                raise ValueError("Enrollment already in progress")
            db.execute("DELETE FROM stanbic_samples WHERE owner=?", (key,))
            db.execute("DELETE FROM voice_prints WHERE owner_email=?", (key,))
            count = 0
        elif records and records[0][2] != tag:
            raise ValueError("Model changed")
        if db.execute("SELECT 1 FROM stanbic_samples WHERE digest=?", (digest,)).fetchone():
            raise ValueError("Repeated sample")
        db.execute("INSERT INTO stanbic_samples VALUES(?,?,?,?,?)", (key, session, digest, now, tag))
        db.execute("INSERT INTO voice_prints(owner_email,model_tag,embedding) VALUES(?,?,?)",
                   (key, tag, va._dump_embedding(vector)))
        return {"prints": count + 1, "enrolled": count == 2, "model_tag": tag}


def complete(key):
    return len(va._load_wema_prints(key, va._wema_engine().model_tag())) == 3


def reserve_verification(samples):
    """Block exact PCM reuse across foreground attempts and enrollment."""
    digest = hashlib.sha256(samples.tobytes()).digest()
    with closing(va._connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS stanbic_attempts(digest BLOB PRIMARY KEY)")
        if db.execute("SELECT 1 FROM stanbic_samples WHERE digest=?", (digest,)).fetchone():
            return False
        return db.execute("INSERT OR IGNORE INTO stanbic_attempts VALUES(?)", (digest,)).rowcount == 1
