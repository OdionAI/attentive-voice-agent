"""Read only the pinned v22 configuration export on stdin. Emit the isolated test prompt."""

import gzip
import hashlib
import sys


def restore(data):
    block = (
        data.decode()
        .split("COPY public.agent_versions FROM stdin;\n", 1)[1]
        .split("COPY public.", 1)[0]
    )
    (prompt,) = [
        p[4]
        for line in block.splitlines()
        if len(p := line.split("\t")) > 4
        and p[1:4]
        == [
            "c08a7540-48ee-4654-bb5d-51c9b7ea3ee9",
            "97b71ae8-eeea-4e1e-a9b8-678cde7c6e83",
            "22",
        ]
    ]
    if (
        hashlib.sha256(prompt.encode()).hexdigest()
        != "be192824423e005c75d4e6cd2b9325bd90b2e78456b4648f90b6e24322b86929"
    ):
        raise ValueError("Unrecognized archive prompt")
    lines = prompt.split(r"\n")
    del lines[30:34]
    lines[25] = lines[25].replace(", and say it will be resolved within 24 hours", "")
    lines[26] = (
        "For follow-up ask for exactly four digits, then prepare case_status. The application reads them back and waits for a separate confirmation before lookup. Never guess a status."
    )
    lines[27] = (
        "Prepare close_complaint_case only if the issue is resolved and closure is requested. The application confirms the digits and permission before execution."
    )
    lines[32] = (
        "Use only the returned customer-safe closure message. Never assume closed means resolved or invent a reason."
    )
    lines[33] = (
        "If the issue is resolved offer closure once. Respect refusals. Confirm closure only after the tool succeeds."
    )
    return (
        "\n".join(lines)
        + """
ACCESS BANK TEST RULES (take precedence over all earlier instructions)
This line is for approved synthetic testing only. Use fictional data only.
Use get_current_time for relative dates. Prepare a single case action at a time.
For case notes use get_case_comments and for closure details use get_case_closure.
All case actions use the verified test line. Never ask for another phone to bypass a failed lookup.
Never promise callbacks, response deadlines or resolution. Never report creation or assignment before success.
For absent, unavailable or ambiguous cases offer human help without disclosing another case.
The application asks for fresh confirmation. Do not treat corrected digits as confirmation.
"""
    )


if __name__ == "__main__":
    print(restore(gzip.decompress(sys.stdin.buffer.read())))
