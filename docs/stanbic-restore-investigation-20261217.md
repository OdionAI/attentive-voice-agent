# Stanbic isolated restore investigation — 2026-12-17

Status: investigation and implementation preparation only. No restored agent has
been deployed or verified. Do not use the historical Ava demo as the Yinka test.

The archived Stanbic source business is `a79a0f6a-93f0-4db2-aa4b-cb438ab59c2d`;
Yinka is `cbd358fa-b384-491d-97de-74d93e475389`, public ID `agt_a87d581325`.
These are source identifiers, not destination records. The isolated scratch
database showed an active agent requiring voice authentication, two config
versions, Nneka English TTS, one active transfer tool, no saved SIP routes and
no knowledge-base attachments. The transfer tool must remain disabled for this
test. Identify and verify the destination business and generate new IDs before
importing any allowlisted configuration.

The December archived worker module differs from PR #329: the PR retains a
recent-background-mismatch guard before account details, absent from the archived
module. Preserve that protection and test fail-closed behavior. The archived
sidecar modules match PR #328 byte for byte. The archived worker main differs
substantially from current `dev`; do not replace the current main wholesale.

The existing Lagos shared runtime, staging Python worker and Wema Python worker
have the same configured LiveKit endpoint. The Wema worker has an existing
Stanbic bind mount and the shared voice-auth endpoint; those are not isolated
test resources. A dedicated worker must use an explicit unique dispatch name,
reject all other tenant and agent IDs, and use its own sidecar and storage.
Confirm private browser authentication, separate credentials, isolated service
dependencies and a GitHub-driven deployment target before any rollout. Do not
change the shared workers, gateway, SIP routes or dashboard dispatch defaults.

The source exports were inspected only in a temporary Docker Postgres container
with network disabled and an in-memory database. No historical customer data or
voiceprints are to be migrated. A private test URL is not yet available.

The candidate requires matching business and agent IDs in session and
server-created dispatch metadata, and defaults the demo-account HTTP routes
off. This is not proof of access control: the browser token/dispatch issuer
must authenticate testers and prove that clients cannot forge dispatch metadata
or enroll as another tester. The restored account-create tool does not reveal
existing account details or change an existing name without verification.
Enrollment ownership, replay resistance, audio quality, sidecar isolation,
startup and full real-call behavior remain unverified. Do not deploy this
candidate until those controls and a dedicated release path are in place.

Huawei IAM and ECS read-only checks on 2026-12-17 confirmed that the
`odion-huawei-cloud` account's `af-south-1` project contains both
`attentive-lagos-jump` and `attentive-lagos-server`. This establishes cloud
account ownership of the host, not ownership of a destination business or a
safe test deployment path. The current public browser issuer does not provide
the tester-bound dispatch metadata this candidate requires.

The candidate rejects previously enrolled testers attempting to enroll again,
duplicate audio within a session, and silence at the test sidecar. It does not
yet provide atomic protection against concurrent enrollment sessions or a
general replay/liveness guarantee. Those remain release blockers.
