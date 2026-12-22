# Access Bank Teni case testing

This candidate is off by default. It is exclusively for the named Access Bank inbound worker and approved synthetic testers. It does not change database activation, dashboard, outbound calling or the shared queue. Never put the archive, identities, secrets, prompt export or case database in Git.

The worker binds seven tools to the verified SIP participant on the dedicated trunk and room prefix, with both agent and business pinned. The caller cannot be supplied by the model. The local adapter accepts a dedicated bearer over loopback on port 18205. It binds new cases to this tenant and caller using a persistent private SQLite index. Resolve a four-digit suffix only inside that index. Never fall back to a global padded number. Require exactly one match and recheck the AICC case number, caller and configured owner before every operation. Never expose internal notes. Historical records are excluded. SIP caller ID is not banking authentication. Keep this restricted to synthetic test lines.

## Test and rollback

1. Run Python tests, Rust CI and an isolated AICC sandbox lifecycle before any promotion. Require a dedicated test owner with outbound notifications and callbacks disabled. No production case credentials or real customer data. Verify failure on wrong caller, wrong tenant, duplicate suffix, missing identity, timeout, denied confirmation and closed edits.
2. Retain the old worker image and configuration. Verify the route snapshot, rooms, jobs, egress and reservations. Switch only the dedicated worker at idle via reviewed releases. Never run two workers with the same registration. Validate the seven tools and original transfer/end-call tools, silence, interruptions, recording and unrelated routes.
3. At idle restore the prior dedicated image and environment without the opt-in variables, verify registration and baseline dispatch. Stop only the new adapter after draining. Preserve its protected registry and reconcile any inconclusive AICC writes before retrying.

Customer progress can include a fixed acknowledgment of an AICC CaseUpdate on the verified case. Internal messages, staff names, email and SMS remain private. A closure reason requires an explicitly approved mapping.

The dedicated worker optionally uses a private per-call pVAD gate. It gathers four seconds of voiced input from finalized turns and checks only interruptions against the caller sample. Overlapping speech is suppressed until enrollment or when scoring is unavailable. Wait until Teni finishes speaking in that case. Voice similarity is never account authentication. Complaint filing takes precedence, including a built-in Nigeria clock, and a transfer is offered to the model only following an explicit human request. Case writes still require separate consent.

For the r4 trial, retain the same phone and owner checks. Read live case
status, state, modification/closure dates, matching history, approved comments
and closure reasons. Closed alone does not establish resolution. Contradictions
block edits. Never speak raw staff notes, identifiers, internal SLA deadlines
or transaction details. Roll back the adapter to the previous immutable
release with the same private registry while idle.

On case creation and correction, resolve today and yesterday against Nigeria time before writing the incident description. Ask for missing or ambiguous times. Roll back to b5d9305 with the registry unchanged at idle.

## December 22 scoped test
In the private connector, opt in with contact_mode=verified_or_confirmed.
Only use verified SIP metadata for the two approved phone callers. New records
store E.164 in both contact fields and WAT dueDate five minutes from submission.
A separate registry table marks these records. Earlier records use the exact
original non-dialable marker. Never rewrite those cases or export caller data.
A distinct 64-character credential permits only /chat-create on loopback for
the dedicated trial after explicit confirmation of a callback. Chat contacts
are self-reported, never voice identity. Use webchat origin. Keep this sandbox
synthetic. Test readback and wrong-scope denial before switching. At idle
restore the previous private launcher and retain all registry tables. Old
adapters cannot read new E.164 cases. No shared deployment.

### Sterling automatic assignment
Voice and webchat send isAutoAssigned=true and omit ownerId/ownerType.
Only accept the newly returned case after validating the caller, creator,
type, origin, description and case ID. Bind its AICC owner privately to its
registry ID. Preserve the configured owner for legacy records and caller
hashes. Never fall back to manual routing on a failed create. Test both
origins, reassignment rejection, old lookups and closure. Restore the
previous private e0e5bb6 launcher at idle if needed; keep all tables.

Teni dev case typing uses teni_types.py alongside adapter.py. Keep the file identical to the dedicated text-chat copy. Explicit denial of authorization takes precedence over a generic failure label. Ambiguous transactions require clarification before a write. Sterling maps unauthorized transactions to Unauthorized Transfer. Loan and validation requests need a description without invented transaction data. Existing records remain unchanged.

Teni dev /chat-status is a read-only chat-token operation. A four-digit suffix requires a matching confirmed write from the same conversation. A private T-prefixed reference permits a new conversation to check status. Treat references as confidential. Only the unique local webchat record is read from Sterling. No global suffix lookup or customer-ID trust. Voice permissions remain unchanged.
