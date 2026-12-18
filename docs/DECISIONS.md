# Architecture Decision Log

## ADR-001: Modular monolith first
Status: Approved (human operator confirmed the Phase 1 contracts, 2026-10-16)
Decision: Start with one backend deployment and clear modules.
Reason: Simplest self-hosting and testing; extract services only when evidence justifies it.

## ADR-002: MCP is an adapter, not a separate authority
Status: Approved (human operator confirmed the Phase 1 contracts, 2026-10-16)
Decision: MCP tools call the same application services and authorization policy as the API.
Reason: Prevents policy drift and direct database exposure.

## ADR-003: MCP read-only for initial release
Status: Approved (human operator confirmed the Phase 1 contracts, 2026-10-16)
Decision: Only narrow read tools are in the first MCP release.
Reason: Family location and safety events are sensitive; mutation adds consent, replay, and misuse risks.

## ADR-004: Durable store-and-forward telemetry
Status: Approved (human operator confirmed the Phase 1 contracts, 2026-10-16)
Decision: Android persists events before sending; server accepts idempotently and acknowledges durable storage.
Reason: Network availability must not define whether history exists.

## ADR-005: Project-local tooling
Status: Required
Decision: Project-specific tools, dependencies, caches, databases, and build outputs live inside repository root.
Reason: Explicit user requirement.

## ADR-006: No microservices at the start
Status: Approved (human operator confirmed the Phase 1 contracts, 2026-10-16)
Decision: Keep domain modules inside the backend until real scaling/operational evidence demands extraction.
Reason: Avoid unnecessary complexity and deployment burden.

---

# Phase 2/3 decisions (2026-10-16)

Each entry states its approval status. **Proposed** entries are implemented and tested but need
explicit human confirmation before the phase gate is treated as fully accepted.

## ADR-007: Device credentials are opaque random tokens, stored hashed
Status: Approved (the human operator delegated this choice in the Phase 1 gate answer, 2026-10-16)
Decision: A device credential is `pkd_` + 256 bits from `secrets.token_urlsafe`, returned once at
pairing. Only its SHA-256 is stored (`device_credentials.credential_hash`, unique). Every request
looks the hash up and joins device and family status, so revocation is immediate. Rotation is manual
(re-pair) in this release.
Reason: Contracts left "JWT or encrypted blob" open. A JWT would need a second secret and a renewal
channel on the device every 24h, and still cannot be revoked without a database lookup. Hashing a
256-bit random token is safe without a slow hash; a database leak does not yield usable tokens.
Supersedes: `credential_material` (encrypted key) in docs/DATA_MODEL.md.

## ADR-008: Pairing code format, lookup key and attempt limits
Status: Approved (human operator, 2026-10-16: keep the 9-symbol code)
Contract conflict: docs/API_CONTRACTS.md says "6 alphanumeric characters" but its own example is
`ABC-DEF-GHI` (9). Implemented: 9 symbols from a 32-symbol alphabet without `I O 0 1`, shown as
`XXX-XXX-XXX` (45 bits). Input is case- and separator-insensitive. One constant
(`PAIRING_CODE_LENGTH`) controls this; moving to 6 is a one-line change plus tests, but 6 symbols
(30 bits) is weaker, so the longer form was chosen as the safer reading of both texts.
Lookup: bcrypt cannot be searched, so codes are stored as HMAC-SHA256 under a server key
(`PIKO_HMAC_KEY_FILE`, at least 32 random bytes, domain label `pairing-code`). A database leak does
not allow offline guessing without the key. Rotating the key invalidates outstanding codes (15
minutes of validity) and login-lockout counters; nothing else depends on it.
Attempt limits: "3 attempts per code" cannot be enforced for codes that do not exist, so
`pairing_invitations.attempt_count` is **not implemented**. Compensating controls: 5 attempts per
minute per IP on `/devices/pair`, 15-minute expiry, single use, one live code per parent per family,
and audited failures. At the limit, an attacker guessing a live code succeeds with probability under
2.1e-10 per IP per day (about 7,200 tries over a 2^45 space).
Responses: unknown, malformed, superseded and expired codes return the same `AUTH_INVALID` body.
A used code returns `CONFLICT` (required by the contract's test matrix), which reveals only that
the code was once valid.

## ADR-009: Batch idempotency by re-derivation; no batch table
Status: Approved by contract text ("cached or re-derive"); implementation choice recorded here
Decision: Idempotency is enforced per event by the primary key `(device_id, event_id)` with
`INSERT .. ON CONFLICT DO NOTHING`. A re-sent batch is re-derived: events stored under the same
`batch_id` are re-acknowledged as accepted (identical to the original answer), events stored under a
different batch are `duplicate_event_ids`, and validation failures are rejected again. No batch
table was added. `CONFLICT (batch_id used before)` is never produced: a reused `batch_id` with the
same events is a normal retry.
Response `status` is `accepted`, or `partial` when any event was rejected (the contract shows only
`accepted`; the per-event lists are the authoritative outcome).
Acknowledgement is built only after `COMMIT` returns; a failed commit returns 503 with no ids.

## ADR-010: Event identity is scoped to the device
Status: Approved (security-motivated deviation from docs/DATA_MODEL.md)
Decision: the `telemetry_events` primary key is `(device_id, id)`, not a global `id`. A global key
lets one device probe or block another family's event ids ("duplicate" would leak existence). The
`latest_event_id` foreign key in `device_latest_state` was dropped for the same reason, and because
retention deletion would otherwise need `SET NULL` on a composite key.

## ADR-011: Ordering rule, clock skew, and accepted age
Status: Approved (human operator, 2026-10-16: retention window, not the literal 24h)
Ordering: derived latest state has three independent groups (location, battery, connectivity). A
group advances only for an accepted event whose `occurred_at` is **strictly newer** than the stored
group timestamp, applied as one conditional `UPDATE` so concurrent batches cannot regress it. Equal
timestamps keep the first writer. `sequence_number` is stored with history but not used for
ordering: mixing clock and sequence comparisons is not transitive, and devices may lack sequences.
Future skew: `occurred_at <= now + 60s` (the contract says `<= now`). A phone with a slightly fast
clock would otherwise have every event rejected permanently, which a device treats as final.
Accepted age: **the contract says reject events older than 24 hours; the implemented limit is the
family's `retention_days` (default 30).** AGENTS.md section 4 ("offline means store-and-forward, not
dropping events") takes precedence, and an event older than retention would be deleted anyway.
Freshness still follows the 24h rule: a location older than 24h is reported `unknown` and its
coordinates are withheld. For the literal 24h limit, change one line in `TelemetryService.ingest`.

## ADR-012: Authentication details
Status: Approved by the Phase 1 contracts; specifics recorded here
- Access token: RS256 JWT, 1h, audience `piko-api`. Refresh token: RS256 JWT, 7d, audience
  `piko-refresh`. `typ` is checked so neither works as the other. The signing key is a PEM file
  (`PIKO_JWT_PRIVATE_KEY_FILE`).
- The refresh token's SHA-256 and session id are stored (`refresh_sessions`). The contract's refresh
  response returns only an access token, so refresh tokens are not rotated.
- Every authenticated request re-checks the session (not revoked, not expired) and user status in the
  database, and every family-scoped request re-reads membership and role from the database. The
  token's `fam` claim is advisory only (it selects which family a pairing code is for).
- Passwords: bcrypt, at least 12 rounds outside tests, 72-byte limit enforced (never truncated).
- Login lockout: 10 failures in 15 minutes per email (HMAC of the normalised email, so unknown
  emails lock identically and account existence is not revealed), counted from `audit_events` so it
  survives restarts and works across instances. Trade-off: an attacker can lock a known parent out
  for 15 minutes. Plus 5 logins/minute per IP (in-process).
- Rate limits are in-process (single instance). A multi-instance deployment needs a shared store.
- Forwarded headers are not trusted for the client IP; a reverse-proxy mode is a Phase 8 decision.
- The `operator` role in the session contract has no data-model basis and is not implemented.
- Pairing creates a placeholder child identity (`device-<uuid>@piko.invalid`, unusable password
  hash `!`) so `devices.owner_member_id` and `family_memberships.user_id` constraints hold. Children
  never authenticate with a password.
- The contracts define no public signup endpoint. The first parent and family are created by the
  operator command `python -m app.cli create-family`.

## ADR-013: Data model deviations (migrations 0001 and 0002)
Status: Approved (mechanical; recorded for traceability)
`TIMESTAMPTZ` instead of `TIMESTAMP` (AGENTS.md: UTC internally); `VARCHAR` + `CHECK` instead of
PostgreSQL enums; `audit_events.metadata` is named `meta` (reserved name in SQLAlchemy);
`credential_hash` replaces `credential_material` (ADR-007); `device_latest_state` stores
`battery_is_charging`, `connectivity_network_type` and `connectivity_updated_at` and derives
online/offline from last contact instead of storing `connectivity_status`; no `attempt_count`
(ADR-008); no `messages` or `sos_incidents` tables (later phases); `retention_days` constrained to
1-365. Indexes are limited to demonstrated query patterns.

## ADR-014: Supabase PostgreSQL for development, plain PostgreSQL in code
Status: Approved (human operator, 2026-10-16)
Decision: the development database is the operator's Supabase project, reached through the session
pooler with TLS. Piko uses no Supabase client, key, RLS or Auth, and runs on any PostgreSQL.
Everything lives in a dedicated schema (`PIKO_DB_SCHEMA`, default `piko`); Supabase-managed schema
names are refused by configuration. Tests create and drop only `piko_test_<random>` schemas, and a
test asserts that the `anon` and `authenticated` API roles cannot use the schema.

## ADR-015: Code layout
Status: Approved (follows docs/ARCHITECTURE.md with one deliberate omission)
`backend/app/{api,core,db,domain,services}`. The suggested `repositories/` layer was **not**
created: with one implementation it is the speculative abstraction AGENTS.md section 7 forbids.
Pure rules (freshness, event validation) live in `domain/` with no framework or database imports.

## Open decisions requiring the human operator
1. ADR-008 and 2. ADR-011: RESOLVED 2026-10-16 (9-symbol code; retention window).
3. RESOLVED 2026-10-16: invite endpoint implemented with an invite code (ADR-017).
4. RESOLVED 2026-10-16: no multi-family for now; invitations always create a new single-family
   account (ADR-017). Users created by `create-family` could still be added to other families only
   by direct database edits; no API does it.
5. RESOLVED 2026-10-16: audit M-3, refresh tokens rotate with reuse detection (ADR-019).

## ADR-016: Dependencies added in Phase 2 and the lock file
Status: Approved (project-local, installed into `.venv` on the operator's instruction)
Each addition has a documented need (AGENTS.md section 7):
- `PyJWT[crypto]`: RS256 access/refresh tokens required by the Phase 1 contract. Pulls `cryptography`.
- `bcrypt`: password hashing required by the contract (bcrypt, >= 12 rounds). Used directly; no wrapper library.
- `email-validator`: normalising and validating email addresses (also what Pydantic's `EmailStr` uses).
- Removed `aiosqlite` from the `test` extra: tests run on PostgreSQL only, because SQLite success does
  not prove PostgreSQL behaviour (Phase 2 verification requirement).
- `requires-python` relaxed from `>=3.12` to `>=3.11` on the operator's instruction (the project
  virtual environment is Python 3.11.0).
`requirements.lock` pins the exact versions that were tested (`pip freeze`, no hashes; hash-pinned
locking needs a tool that is not installed and is deferred to the release phase).
Known advisories in the lock (dev/build tooling only, none in runtime dependencies; `pip-audit`
2026-10-16): `pytest 8.4.2` (PYSEC-2026-1845, fixed in 9.0.3, but the project pins `pytest<9`) and
the virtual environment's bootstrap `setuptools 65.5.0` (four advisories, fixed in 83.0.0). Neither
is shipped or imported by the application. Remediation needs a version bump that the operator has
not yet approved.

## ADR-017: Member invitations by single-use code, and the `guardian` role
Status: Approved (human operator, 2026-10-16: invite code; new limited role; no multi-family)
Decision: `POST /families/{id}/members` returns a one-time invite code (same 9-symbol alphabet as
pairing codes, stored as HMAC-SHA256 under the server key with label `member-invite`, 7-day expiry,
one live invitation per family+email). The inviter shares it out of band. The invitee redeems it at
`POST /invitations/accept` with the invited email and a new password (12+ chars), which creates a
**new** account and an active membership. Migration `0003` adds `member_invitations`, the `guardian`
role and the `member_joined` audit action.
Reasons: no mail transport exists and self-hosting must not require one; reusing the pairing-code
design keeps the code small and already-reviewed. Because the account is always new, an invitation
can never graft an existing account (and its other family) onto this family, which is how
"no multi-family" is enforced. The endpoint answers every refusal identically (code, email,
account existence are not oracles); an existing email is refused at acceptance, not at invitation,
so inviters cannot probe which emails have accounts.
Contract deviations: the response carries `invitation_id` and `invite_code` instead of
`membership_id` (the membership does not exist until acceptance, avoiding placeholder users); no
email is sent.
Guardian: `VIEW_ROLES = parent, family_admin, guardian` may log in, list/view the family, view
devices and read member locations (audited). `ADMIN_ROLES` alone may create pairing codes, revoke
devices and invite. The guardian's SOS rights are a Phase 6 decision.
Residual risks: the code is as strong as the channel used to share it; email ownership is not
verified, only that the redeemer holds both the code and the invited address. Brute force: 45-bit
code, 5 attempts/minute/IP in-process (same caveat as ADR-008), plus the email must match.

## ADR-018: Fixes from the independent audit of Phases 2-3 (2026-10-16)
Status: Implemented; tests listed in `docs/verification/phase-02-03-fixes.md`
- H-1: `OverflowError` from out-of-range timestamps or huge integers is now a per-event rejection.
- M-1: a pairing code is refused (and revoked) if its issuer is no longer an active parent/admin
  of an active family (`issuer_is_authorised`, shared with invitations).
- M-2: the launcher runs uvicorn with `proxy_headers=False` so `X-Forwarded-For` cannot choose the
  client IP used by rate limits.
- M-4: an event id repeated inside one batch is reported once (the first copy decides); the earlier
  `DUPLICATE` rejection could make an accepted id also appear as rejected.
Not changed: M-3 (refresh rotation, awaiting a decision) and the Low items L-1..L-6.

## ADR-019: Refresh-token rotation with reuse detection (audit M-3)
Status: Approved (human operator, 2026-10-16)
Decision: `POST /auth/session/refresh` returns a new refresh token and stores its SHA-256 in the session; the previous token is void. A validly signed refresh token for a live session whose hash is not the stored one has already been replaced, so presenting it revokes the whole session and writes a failed `session_revoked` audit row (reason `refresh_token_reuse`). Expiry slides: each rotation sets the session and token to a fresh 7 days, so an idle session still dies after 7 days.
Trade-offs: a client that loses a refresh response is logged out on its next attempt (it must log in again); only one concurrent refresher per session is supported. The per-user rate limit runs before rotation so a 429 can never discard a new token. Supersedes the "refresh tokens are not rotated" statement in ADR-012 and risk R-01.

## ADR-020: Parent dashboard is a Vite + React single-page app
Status: Approved (human operator, 2026-10-16: Vite SPA; configurable OpenStreetMap default tiles)
Decision: `web/` is a static TypeScript SPA (React 19, react-router, Leaflet). Dependencies are
exact-pinned in `package-lock.json` (110 packages, `npm audit` clean on 2026-10-16); TypeScript is
5.9.3 on purpose (7.x is a rewrite). Any static file host works; unknown paths must fall back to
`index.html`. Departs from the Next.js sketch in docs/ARCHITECTURE.md: no server-side code means
the UI can never be mistaken for an authority, and self-hosting needs no Node process.
Session handling: the API is bearer-token only. The access token and the (rotating, ADR-019) refresh
token live in `sessionStorage` (per tab: two tabs sharing one refresh token would revoke each other).
The access token is stored so a page *reload does not refresh*: a first version refreshed on every
load, and a reload that interrupted a refresh replayed a rotated token and ended the session (found
live in a browser, 2026-10-16). Refreshes are now about hourly and are single-flight. Residual risk:
a reload exactly during that hourly refresh still ends the session. `sessionStorage` is readable by
any script running on the page, so the build ships a strict CSP (script-src 'self') and no
third-party scripts.
Honesty rules implemented and tested: freshness is recomputed from the capture time on every render
(never "live"; older than 5 minutes is "Not current"; older than 24 hours shows no position);
unavailable values read "Unknown", never 0; route lines break at gaps over 15 minutes and the gap is
drawn dashed and labelled; permissions are server decisions (the UI hides controls as a convenience
only, and shows the server's refusal when it happens).
Map tiles: the default is OpenStreetMap, disclosed on every map, replaceable with `VITE_TILE_URL`, or
off with `VITE_TILE_URL=off` (marker and coordinates only). Each tile request tells the tile server
roughly where the family is; OSM's public servers also require a Referer origin (the page sends
origin-only, never paths or queries) and are not meant for heavy production use: operators should
configure their own tile source. Not verified: behaviour under the production CSP in a browser with
tiles (the build injects it; only the dev server was exercised live).
Backend addition for this phase: `GET /members/{id}/history` (contract section updated), with the
same authorization as the location endpoint, a 10/minute rate limit, and audit rows without data.
Design deviation: muted text is #5f5d70 instead of the design's #777588, which fails WCAG AA
contrast. The Plus Jakarta Sans font is not bundled (system font used) until a font file is approved.

## ADR-021: Android node (Phase 4)
Status: Approved by the operator for the parts asked (minSdk 31/targetSdk 36; dependency downloads
into .gradle-home); the rest is implementation detail recorded here.
- Kotlin, Jetpack Compose UI, minSdk 31, compile/target 36. Newest AndroidX (Compose 1.12.1,
  core 1.19.1, lifecycle 2.11) require compileSdk 37, and only platform 36 is installed, so the
  previous stable lines are pinned (Compose BOM 2026.06.01, core-ktx 1.18.0, lifecycle 2.10.0).
- No Room/KSP, OkHttp, Play Services or analytics: the durable queue is the framework SQLite
  (`synchronous=FULL`, one transaction per mutation), HTTP is `HttpURLConnection`, location is the
  platform fused provider. Runtime dependencies: AndroidX core/activity/lifecycle/Compose and
  kotlinx-coroutines. Test-only: JUnit, AndroidX Test, org.json.
- Delivery rules (all unit-tested on the JVM against a fake and on SQLite on a device through one
  shared contract): events are on disk before any send; the same in-doubt batch (same batch id and
  events) is re-sent after a lost response; an event is deleted only when the server lists it as
  accepted or duplicate; unmentioned events stay queued (partial ack); occurrence time is the capture
  time and is never rewritten; bounded batches (100) and bounded work per run (20 batches);
  exponential backoff with jitter capped at 15 min; Retry-After honoured; a poison event is isolated
  by halving the batch and is only given up on while the server is acknowledging other events (an
  outage never costs data); 401 stops sending and keeps the queue; a full queue drops the oldest
  normal-priority events and counts them, visibly. Re-pairing discards the old queue so history is
  never uploaded to a different family.
- Modes: POLLING checks the queue every 60 s, asks for balanced-power location with a 20 m movement
  gate (the GPS is not woken every minute), and sends a connectivity heartbeat after 4 minutes of
  silence so the server does not call a stationary phone offline (the server's window is 5 minutes).
  REALTIME asks for high-accuracy location every 10 s and uploads within about 2 s of each event.
  REALTIME is *prompt HTTPS uploads*, not a persistent socket: the backend has no push channel yet.
- Foreground service (type location) is started only from the visible activity, shows a persistent
  notification with a Stop action, is not restarted by the system (START_NOT_STICKY), and the UI
  reports "interrupted" if it dies. No background-location permission is requested.
- Findings from running it (2026-10-16, emulator): POLLING's balanced-power request makes Android use
  network location and leave the GPS off, and the emulator has no network-location source, so POLLING
  location could not be exercised there (REALTIME was). It needs a physical phone. A first set of
  instrumented tests shared the app's real preferences and wiped the emulator's pairing; the vault
  now takes a file name and the tests use their own.
- Not verified: any physical device; battery (protocol only: docs/BATTERY_TEST_PROTOCOL.md); Doze and
  battery-saver behaviour; reboot (the service cannot start from a boot receiver on Android 14+, so
  the user must open the app); the Gradle wrapper download (it hung at 0 bytes, so builds used the
  checksum-verified project-local Gradle 9.8.1); a release build and signing.
- UI follows screens/drishti_child_safety_home and drishti_choose_your_role in the Tactile Clay
  palette, limited to features that exist. The design's SOS button, check-ins and chat are NOT built
  (Phase 6) and the transparency screen says so; the design's "PIN and QR handshake" claim is not
  made because no such mechanism exists. The brand name in the screens is "Drishti"; the app and this
  repository use "Piko" and the supplied Piko icon.

## ADR-020 addendum: dashboard follows the four parent-web designs (2026-10-16)
Status: Approved (human operator: complete the web development from `screens/`).
The sidebar/top-bar shell, Command Centre, Live Map, Device Health and SOS pages follow the designs. Every figure is real API data. Elements with no backing data are omitted, and the SOS Centre, Messages and Alerts are pages that say "Not available in this version" (badge "Soon"), because SOS and messaging are Phase 6 and a simulated incident would be a false safety claim. The top-bar chip says "Synced" (dashboard refresh), never a location age. `GET /devices/{id}` gained `battery_is_charging`, `network_type` and `network_updated_at`. Detail and gaps: `docs/verification/phase-05-web.md`. The font is not bundled until a dependency is approved.

## ADR-022: SOS and messaging lifecycle (Phase 6, backend part)
Status: Proposed by the implementing agent; NOT yet approved by the operator (the points marked
"decision needed" change the Phase 1 contract and must be confirmed). Migration `0004`.
- **States are never collapsed.** Server-side SOS status: `open` (the server durably stored it; this is
  what "delivered" means), `acknowledged` (a parent/family_admin explicitly confirmed), `resolved`
  (explicit; never automatic; never reopens). The device-only states `created locally`, `queued` and
  `submitted` live on the phone and are shown as such until the server answers. "Delivered" means
  "stored on the Piko server and visible to the family", not "a parent has seen it": there is no push
  channel yet, so parents learn of it when a dashboard polls. No emergency-service dispatch exists and
  no screen may imply one.
- **Idempotency:** the device generates `incident_id` / `message_id` before the first send. The
  insert is `ON CONFLICT DO NOTHING` on that id, so concurrent or replayed sends produce one row
  (201 first time, 200 on replay with the stored content, never rewritten). An id already owned by a
  different device/sender returns 409 CONFLICT.
- **Only a paired device raises an SOS** (contract deviation, decision needed): Phase 1 let parents
  create one on a child's behalf. That has no Phase 6 requirement and a mistaken or malicious
  parent-created SOS is a false safety event, so it is not built.
- **Guardian (decision needed, closes the ADR-017 open point):** may read incidents and messages;
  may NOT acknowledge, resolve, or send messages.
- **Location:** an SOS carries the position the device attached (stamped with `triggered_at`), or, if
  none, the latest known position when it is at most 24 h old, flagged `is_latest_known: true` with
  its own capture time. Stale-beyond-24h positions are not attached.
- **Messages:** text only, 1..500 chars, one conversation per child device (family parents <-> that
  device). Server states `delivered` (stored) and `acknowledged` (the recipient side confirmed). A
  sender cannot acknowledge its own message. `failed` exists only on the sender's phone (a permanent
  rejection). Bodies are stored as plain text, not encrypted at rest (diverges from the DATA_MODEL
  sketch, which left this as an open question); they are never logged or audited.
- **Audit:** `sos_created` (device), `sos_acknowledged` and `sos_resolved` (user), and
  `location_accessed` (resource `incident`) on every read of incidents, as for locations. Metadata
  only: ids and actor, never message text, notes or coordinates (tested).
- **Rate limits:** SOS create 10/min per device; update 30/min per user; message send 30/min,
  list/ack 60/min per principal.
- **Not built / limitations:** no push or SMS to parents (contract text "notify immediately" cannot
  be met; dashboard polling only); messages have no retention job yet (documented default 90 days is
  not enforced); no SOS location history; Android and web parts of Phase 6 are separate work items.

### ADR-022 addendum: Android part (2026-10-17)
- The phone generates the id and stores the SOS/message in a durable outbox (`piko-comms.db`,
  separate from the telemetry queue) before any network call. Delivery state on the phone:
  queued -> submitted (in doubt after a lost answer; the same id is re-sent) -> delivered (server
  stored it) -> remote status acknowledged / resolved. Wording lives only in `CommLabels`; queued or
  submitted can never read as delivered, and delivered never reads as seen.
- Retry without the app: a `JobScheduler` job (any network, persisted, system exponential backoff)
  runs `OutboxJobService`. `RECEIVE_BOOT_COMPLETED` is requested only so that job survives a reboot.
  No WorkManager (extra dependency not needed). The job collects nothing.
- SOS location: a phone fix younger than 2 minutes is attached; otherwise none, and the server
  attaches its latest known position flagged `is_latest_known` with its own capture time, because the
  server stamps a client-supplied position with the SOS time.
- Replies and SOS status are pulled (no push channel): while the app is visible (30 s), in the
  sharing service's loop, and after sends. With the app closed and sharing off nothing is fetched,
  and the Messages screen says so. Notifications never contain message text (lock screen privacy);
  if the permission is denied the app says it cannot alert and shows replies on opening.
- Unlinking or re-pairing deletes unsent SOS/messages with the telemetry queue (the dialog says so).
- Not verified: physical phone, Doze, reboot persistence, OEM background limits.

### ADR-022 addendum 2: operator policy, independent-audit remediation, web part (2026-10-17)
**Operator policy (instruction of 2026-10-17; recorded here as the decision):**
- **A. Only a paired child device raises an SOS.** The Phase 1 contract text let a parent create one for a
  child; the operator's policy supersedes it (contract note in `API_CONTRACTS.md` revised). A parent cannot
  speak as the child, so there is no false SOS and no forged "the child pressed it". The server checks it:
  the endpoint accepts only a device credential, the body `device_id` must equal the authenticated device, the
  family comes from enrolment. Consequence: a parent who needs to ask for help for a child has no SOS path;
  that is a separate future requirement (a parent-initiated "check on child" request with its own wording,
  consent and audit), **not** a reuse of this endpoint. Affected: `POST /sos/incidents`.
- **B. Guardians read, never act.** A guardian can list/read incidents and read the conversation; cannot
  acknowledge, resolve, send, or mark messages seen. Enforced in `services/sos.py` and `services/messages.py`
  with `ADMIN_ROLES`; the dashboard hides the controls and says why, but the API refuses direct calls (tested).
  Affected: `PUT /sos/incidents/{id}`, `POST /messages`, `POST /messages/{id}/ack`. The web conversation page
  now says that guardians can read it (audit F-06). Message reads are not audited (no audit action exists);
  recorded as an accepted limitation pending an operator decision.
**Independent audit (`docs/verification/phase-06-independent-audit.md`), remediation:**
- F-01 clock skew: a claimed time in the future is **capped at the server's receipt time** instead of refused
  (SOS and messages), so a fast clock can never lose an SOS. Contract change: `triggered_at` / `sent_at` are
  "claims, capped at receipt". Old claimed times are still stored as claimed and both times are shown.
- F-02 control characters: NUL and other C0 controls (except newline/CR/tab) and DEL are a 400 in SOS note,
  parent note and message body; the Android app sanitises them out (an SOS must not fail over an invisible
  character) and the outbox no longer lets one failing item block the rest: after 3 server failures an item
  goes behind all others but is never dropped.
- F-03 banner truncation: the dashboard reads the newest 100 incidents **and** all open ones, uses the
  server's count when more than a page is open, and shows a warning whenever older incidents are not loaded.
- F-05 detail reads are rate limited (60/min/user). F-07 `GET /messages?sender=parent|device` so a phone is
  not starved by its own messages; the phone now also pulls the status of its own messages, so "Seen by a
  parent" is reachable (found in the live run; before this the label could never appear).
- F-04 (no per-device volume cap / retention): **accepted, open**. Mitigations: 10 SOS/min and 30 messages/min
  per device, pagination caps. A cap on open incidents per device and a retention job need a product decision.
- F-06 (audit of conversation reads): open, decision needed. F-08 (login lock held through bcrypt, success
  resets the counter): accepted trade-off, documented in `test_phase6_hardening.py`. F-09/F-12 info, accepted.
- F-10 clickjacking: the dashboard authenticates with a bearer token in sessionStorage (no cookies), and
  sessionStorage is per-origin, so a page framing the dashboard from another origin has no session. A
  `frame-ancestors`/`X-Frame-Options` header belongs to the static host (Phase 8); recorded as a gap.
- F-11 comment corrected: both tokens are in sessionStorage (CSP is the XSS mitigation).
**Audit volume:** listing incidents is audited at most once a minute per user (a dashboard polls every 30 s);
reading one incident is always audited and rate limited. This narrows the earlier statement "every read".
**Web part (parent dashboard):** SOS Centre, Messages and Alerts are real pages over the same API; no new
dependency. Rules implemented and tested: "open" is never worded as acknowledged, "acknowledged" never as
resolved, a resolved incident has no actions, resolving needs a confirmation; a position older than 5 minutes
is "Not current", a last-known position is labelled as such with its own time, a position older than 24 hours
is shown as a record; a failed SOS check is never shown as "none"; message text and notes are never written to
browser storage and are rendered as inert text; a retry of a message reuses its id; Alerts is built from what
the server holds plus notices derived in the browser (labelled "derived") and says it is not a push channel.
**Phase 2-3 backlog items closed with this work:** L-1 (`hide_parameters=True`; note PostgreSQL itself may quote
an offending value in its own error text, the app logs only exception types), L-2 (failures count since the last
success; per-email advisory lock), L-3 (`Cache-Control: no-store` on every `/api/` response), L-6 partly (three
inert `.env.example` keys removed, ADR reference fixed). **Still open and needing the operator:** L-4 (403 vs 404 for
revoked members; the current 403 is deliberate and tested), L-5 (trust in device clocks; the 60 s skew applies to
telemetry, SOS and messages now cap instead), lock-file split/hash pinning and the dependency bumps (ADR-016),
the retention job (ADR-011), the independent re-review of ADR-017/018/019 fixes.

## ADR-023: Background push, closure of Phase 2-3 findings, serverless deployment shape (2026-10-17)
Status: Proposed by the implementing agent; NOT approved by the operator. Migration `0005` (UNAPPLIED to any persistent schema).
- **Push**: durable transactional outbox; FCM for the child phone, W3C Web Push for parent browsers; payload `{v,type,id}` only; "accepted" is never reported as "delivered". Details: `docs/PUSH_NOTIFICATIONS.md`.
- **No persistent worker**: drained after the request, by a token-guarded internal endpoint called by an external scheduler, or by the CLI. Vercel Hobby cron (daily) is not relied on.
- **L-4**: a revoked/removed member gets 404 (not 403) on family resources, so membership is not disclosed. **L-5**: security headers on all API responses (see F-10). Both have regression tests.
- **F-04**: per-device caps (50 unresolved SOS, 500 messages/day) and a retention job (messages 90 d, audit 365 d, outbox 30 d; SOS incidents never deleted). Dry-run by default; `apply` is explicit.
- **F-06**: reading messages is audited (`message_read`), without content.
- **F-10**: clickjacking headers (`X-Frame-Options: DENY`, CSP `frame-ancestors 'none'`) on API and web.
- **Deployment**: secrets are env values materialized to files at start-up (`app/deploy_env.py`); Vercel Hobby is non-commercial only (operator must accept or choose another host). See `docs/DEPLOYMENT.md`.

## ADR-024: Read-only MCP adapter over local stdio (2026-10-27)
Status: Proposed by the implementing agent; identity model and stdio-only scope chosen by the operator in-session (2026-10-27). NOT independently audited. Migration `0006` (audit actions only) is UNAPPLIED to any persistent schema.
- **Transport**: local stdio only. No HTTP/SSE listener, no route on the API, no remote OAuth. Remote MCP is deferred to a separately reviewed phase (AGENTS.md section 5: no bespoke OAuth).
- **Off by default**: `PIKO_MCP_ENABLED=false`. `python -m app.cli mcp` exits 2 with nothing on stdout when disabled, when `PIKO_MCP_TOKEN` is absent, or when the credential does not verify.
- **Identity**: a server-issued RS256 JWT with its own audience `piko-mcp`, `typ=mcp`, `scope=mcp:read`, backed by a `refresh_sessions` row labelled `mcp` (hash stored, token shown once). Issued only to an adult with a view role (never a child) by `app.cli mcp-token`; revoked with `app.cli mcp-revoke`. The API rejects it (wrong audience) and the adapter rejects API tokens. It is re-verified against the database on every call, so revocation, user deactivation, or membership revocation apply to the next call. Family scope is derived from memberships, never from arguments or the token's `fam` hint.
- **Tools** (exactly five, all `readOnlyHint`): `get_my_family_summary`, `get_member_location`, `get_member_status`, `get_recent_safety_events`, `get_sos_status`. Each calls an existing service (same authorization as the API). Unknown tools and unknown/oversized arguments are rejected; errors are fixed strings that never echo input.
- **Minimisation**: no emails, no message text, no SOS positions, no event positions; coordinates rounded to 4 decimals; every reading carries observed-at and freshness; names are length-limited and flagged as untrusted data.
- **Limits**: 30 calls/minute per credential, 10 s timeout, 16 KiB result, 4 KiB request. The timeout abandons the wait; the worker thread may finish in the background.
- **Audit**: `mcp_token_issued`, `mcp_token_revoked`, `mcp_tool_called` (tool name and outcome only), plus the existing `location_accessed` rows written by the services.
- **Known limits**: the launching process is the trust boundary, and any process that can read its environment can read the token; the 24-hour freshness window and 5-minute "fresh" threshold are the API's. Dependency added: `mcp` 1.30.0 (+ jsonschema, sse-starlette, httpx-sse, python-multipart, pywin32 on Windows) in the project `.venv` only.
- **Independent audit (2026-10-27)**: `docs/verification/phase-07-independent-audit.md` (0 Critical, 0 High, 2 Medium, 7 Low, 5 Info). M-1 (status tool bypassed `viewable_member`, so revoked or pending members stayed readable) and the device choice in M-2 (now the most recently active phone) are fixed with tests; the provider-data note was added to `docs/MCP.md`; L-7 (invisible/bidi characters in names) fixed with a test; tests added for an expired session, a token-hash mismatch and a suspended user. **Open (accepted or scheduled):** L-1 (rejections are not audited), L-2 (an abandoned worker thread can hold a connection), L-3 (per-process rate limit), L-4 (request size is checked after parsing), L-5 (no `mcp-list`, no `last_used_at`), L-6 (`mcp-token` works while MCP is off). The fixes have not been re-reviewed by an independent reviewer.

## ADR-025: Journeys, phases 0-1 (local-first journey builder) (2026-10-28)
Status: Proposed by the implementing agent; scope from `prompts/PHASE_TRANSPORT.md` (phases 0-1 only). NOT audited.
- **Extends, does not replace**: a new `journeys/` package (domain, data, ui). Existing screens, stores, sync and the foreground service are untouched; the only edits to existing files are the `AppGraph` field, a `Screen.Journeys` route in `MainActivity`, and one Home card.
- **Local only**: journeys live in their own SQLite file `piko-journeys.db` (same pattern as `piko-comms.db`; `synchronous=FULL`; no Room, so no second persistence stack). Nothing is sent to the server and nothing is shared with the family. There is no backend table, API or sync in this phase (phase 2).
- **Model**: `Journey` with an ordered list of `Leg`s (position is the sequence; saving replaces the legs in one transaction, so reorder is atomic). Times are stored as UTC instants plus the IANA zone the user entered, per leg end. Only `DRAFT` and `PLANNED` statuses exist; leg states, events, provider snapshots, alerts and consent entities are deliberately not created until a phase uses them.
- **Rules** (`JourneyRules`): a draft needs only a title; `PLANNED` needs legs, both times on every leg, arrival after departure, and no leg departing before the previous one arrives (compared as instants). No timetable or connection-risk claims are made; the gap between legs is shown as arithmetic only.
- **Not stored**: booking references (sensitive; need a protected-storage decision first), coordinates, any location. Reordering uses Earlier/Later buttons, not drag.

## ADR-026: Journeys phases 2-6 (backup, following, connections, flight mode) (2026-10-28)
Status: Proposed by the implementing agent on the operator's instruction to continue past the phase 1 gate; NOT independently audited; migration `0007` is UNAPPLIED to the persistent schema. Supersedes the "no backend" line of ADR-025. Operator guide: `docs/JOURNEYS.md`.
- **Ownership, not membership**: a journey belongs to one device. Every read and write checks the device principal; other devices, other families and parent accounts get 404 or 401. Family sharing of milestones is deliberately not built (needs its own review).
- **One idempotent upsert instead of the plan's per-leg endpoints**: `PUT /journeys/{id}` sends the whole journey; the higher per-journey `revision` (a counter the phone adds 1 to on every saved edit, not a clock) wins, equal or lower is a no-op (`applied=false`), deletes leave a tombstone that is kept 30 days and capped at 1000 per device (ADR-028). Deviation from the plan's endpoint list is intentional: reorder and multi-leg edits cannot be half-applied, and a lost acknowledgement is harmless. No `/start`, `/pause`, `/complete` (tracking is local and described by events) and no `/refresh` (no provider).
- **Backup is opt-in and one-way**: off by default, explained in the switch; the phone is the source of truth and nothing is pulled back. Deletes of journeys the server holds are always delivered. Turning backup off discards undelivered events. Events exist only for backup, so with backup off none are recorded.
- **Tracking is local state**: sessions, per-leg arrivals, destination positions and expected times never reach the server. Only a small set of event types does, with flat values and no place names or positions.
- **Arrival is never one reading** (`ArrivalPolicy`): two fresh, accurate readings inside 300 m spanning 2 minutes; otherwise uncertain. Manual confirmation is always available, and the screen shows whether an arrival was confirmed by the user or noticed by location. The location service is user-started, visible with Pause/Stop, `START_NOT_STICKY`, keeps 12 readings in memory only, and reuses the existing location/battery/connectivity collectors (no Play Services dependency, no new permission except `RECEIVE_BOOT_COMPLETED` use via a receiver that only rebuilds alarms).
- **Positions come from the phone's geocoder on a user tap, and the user picks the match**; coordinates stay on the phone.
- **Connections are arithmetic on user-entered times** (`ConnectionPlanner`): slack = available - (transfer + 15 min margin); the text states its basis; Unknown when a time is missing or an update is older than 3 hours. Expected times sit beside the schedule and never overwrite it.
- **Flight mode, as far as honesty allows**: offline-ready by construction (all data local), a 20-minute `JobScheduler` reading (battery, charging, connected, airplane mode; no location), an arrival question at the expected time, and "Possible arrival, awaiting confirmation" instead of a landing claim.
- **Not done, by decision**: provider adapters (no vendor, key or contract chosen), taxi integrations (provider terms), family dashboard view, booking-reference storage, drag reorder, date pickers.
- **Store migrations**: the Android database is now version 3 with tested 1 -> 2 -> 3 upgrades.
- **Dependencies**: none added.

## ADR-027: Optional live flight and train data for Journeys (2026-10-29)
Status: Proposed by the implementing agent on the operator's instruction; NOT independently audited; verified against MOCKED provider responses only (no provider key was available, so no live call was made). Builds on ADR-025/026.
- **Manual stays the default and the source of truth.** `PIKO_FLIGHT_DATA_PROVIDER` and `PIKO_RAIL_DATA_PROVIDER` default to `manual`, which calls nothing. Setting a provider without its key gives `not_configured`, not an error. Journeys, expected times, connection checks, following, reminders and backup behave exactly as before with no key.
- **Server-side only.** The provider key is read from `.env` / host secrets into `Settings` as a `SecretStr`, used by `app/services/live_data.py` and never returned by the API, written to a log or sent to the Android app. The phone asks its own Piko server (`GET /api/v1/journeys/live/flight|train`, device credential, 10 requests/minute/device). Deviation from the repo's "secrets in files" habit: the operator asked for keys in `.env`, and `PIKO_DATABASE_URL` is already a plain secret there.
- **A lookup reports; it never writes.** The server stores nothing and changes no journey. On the phone a reading is shown labelled with its provider and "not your entry"; at most the user taps "Put these times in the boxes", reviews and saves them as their own expected time (`Estimate`, same rules as before). Nothing is applied silently, so a stale reading cannot overwrite a newer manual edit. Readings that are cancelled, "not live", older than 3 h or without a delay are shown but not offered.
- **Honest failure.** Every failure collapses to a fixed state (`disabled`, `not_configured`, `not_found`, `auth_failed`, `rate_limited`, `unavailable`, `unusable`) with fixed wording that says the user's own times are unchanged. No provider text, URL or body is kept. A missing delay stays missing (never 0). Unknown status words are dropped, not passed through.
- **Quota protection**: 5-minute result cache, a 15-minute pause after an auth or quota failure, 60 s after a transient one, a 6-hours-before to 3-hours-after window on the phone, and a user tap for every call. Both free plans are 100 requests/month.
- **Aviationstack**: `GET https://api.aviationstack.com/v1/flights?access_key=…&flight_iata=…`, key in the query string (the only documented method). `httpx`/`httpcore` loggers are raised to WARNING because httpx logs full URLs at INFO (proved with a probe and a test). Historical `flight_date` is a paid feature, so the date is matched on the returned rows. Its timestamps are not used (offsets in the sample were not verifiable); only provider-stated delay minutes, status and gate/terminal are.
- **RailRadar**: `GET https://api.railradar.in/v1/trains/{number}/live`, `Authorization: Bearer`. Used: status, `delayMinutes` (only when `isLive` is not false), `lastUpdatedAt` (only with an offset), exception type codes. The date is omitted ("auto-detect current run"), so the phone only asks inside the window around the scheduled leg.
- **Licensing**: Aviationstack free is non-commercial; RailRadar free is "personal & evaluation use". Any paid or public deployment needs a paid plan and the operator's own reading of both providers' terms. Neither claims to be an official Indian Railways or airline source; RailRadar says its data derives from NTES.
- **Egress and consent**: a check sends the flight number + date (or train number) to the user's own server and from there to the provider. The dialog says so before the tap. Nothing is sent without the tap.
- **Not done**: no provider auto-refresh, no push on delay, no station-level platform data, no write of provider data into the journey, no live test (no key). Dependencies: none added (`httpx` was already a runtime dependency).

## ADR-028 - Journey backup integrity: revisions, owed deletes, tombstone retention, provider budget
Status: accepted (2026-10-29). Closes audit findings M1, M2, M3, M4 and M6 (docs/verification/journeys-independent-audit.md).
- **Order by a counter, not a clock (M2, M4).** The phone adds 1 to a journey's `revision` on every saved edit and sends it;
  the server applies a write only if its revision is higher. A request that arrives late, a replay, or a phone clock that is
  fast, slow or stepped back therefore cannot overwrite newer state. The phone keeps "what the server acknowledged" as a
  (timestamp, revision) pair read atomically with the journey, so an edit saved while an upload is in flight, even with an
  identical timestamp, stays dirty. If the server holds a higher revision than the phone sent, the phone does not call it
  backed up: it raises its revision above the server's, keeps the journey in the "waiting" count and retries.
- **Deletes are owed from the first attempt (M1).** The phone records an upload attempt before sending, because a reply can be
  lost after the server stored the journey. A delete of any journey whose upload was ever attempted (or acknowledged) is
  queued in the phone's database, survives restarts and retries until the server answers. Changing the server identity
  clears the debt (the new server never had it).
- **Tombstones expire and are capped (M3).** A tombstone only has to outlive requests still in flight, so it is purged after 30
  days; a device may hold at most 1000. Past the cap new journeys are refused and deletes of ids the server never saw leave
  no tombstone, while deleting a real journey always works. Resurrection needs a request older than 30 days: HTTP requests
  cannot be that old, and the phone never uploads a journey it has deleted.
- **Bounded provider spend (M6).** Provider calls are counted per provider per UTC day in the database (table
  `live_data_usage`, advisory-locked so two instances cannot both take the last call): defaults 10 a day and 90 a month,
  below the free plans' 100. Identical simultaneous lookups share one call. A budget that cannot be read fails closed.
- Consequence: `0007` adds `journeys.revision`, `live_data_usage` and a partial index for tombstones; the phone database is
  version 4. Nothing here changes manual mode, device isolation or what a family member can see.

## ADR-029: 24-hour share link with a temporary login (2026-12-18)
Status: Proposed on the owner's request; built and tested on branch `feat/share-link`; NOT merged, NOT deployed, migration `0008` NOT applied anywhere but a local throwaway database.
- **What it is.** A parent or family admin makes a link for one child. Creating it returns three things once: a link
  (`/share#<token>`), a temporary username (`piko-` + 6 characters) and a temporary password (12 characters shown as
  `XXXX-XXXX-XXXX`, from the pairing alphabet). The person who gets them signs in on the public web page `/share` and
  sees that child's live location, the route since the link was made, and phone health (battery, charging, network).
  The link stops working 24 hours after it is made, or earlier when a parent stops it. No Android change.
- **What the viewer never sees.** SOS incidents, messages, journeys, other members, device ids, family ids, member ids
  or anything a guardian could change. The view endpoint is read-only and accepts only a viewer token (`pks_`), which no
  other endpoint accepts. "Trips" means the location route since the link was created, not Journeys: journeys are
  device-owned and private under ADR-026, and this ADR does not change that.
- **Nothing secret is stored in clear.** The link token (`token_urlsafe(32)`) and the password are stored as HMACs with the
  server's existing key (labels `share-link` and `share-password`); the viewer token as sha256. The username is not a
  secret. The link token travels in the URL fragment, which browsers do not send to servers or put in Referer.
- **Who can do what.** Create, list and stop: `parent` and `family_admin` only (`ADMIN_ROLES`); a guardian gets `403`,
  another family `404 NOT_FOUND_OR_NOT_VISIBLE`. Only a member whose role is `child` can be shared.
- **A link dies when** it is stopped, it reaches 24 hours, 10 wrong passwords lock it, the child is no longer an active
  child, the family is no longer active, or the parent who made it is no longer authorised (same rule as pairing codes,
  `issuer_is_authorised`). Every check runs on every view, so a stopped link closes on the viewer's next refresh.
- **Brute force and abuse.** Every sign-in refusal (unknown link, wrong username, wrong password, expired, stopped,
  locked) gets the same `401 AUTH_INVALID "Invalid or expired share link."`. Wrong passwords are counted on the row, so
  restarts and several server instances cannot reset the count. Rate limits: sign-in 10 per 5 minutes per IP, view 30 per
  minute per IP, create 20 per hour per user; at most 20 active links per family.
- **One viewer at a time.** A new sign-in replaces the earlier viewer session on that link. This is "once to someone":
  if the details are passed on, the newest person to sign in is the only one who can see, and the parent can stop it.
- **Audit.** `share_created`, `share_revoked`, `share_signed_in` (success and failure, with a reason) on resource type
  `share`. Each view is recorded as `location_accessed` with `{"scope": "share", "share_id": ...}` and no actor. Audit
  rows hold no coordinates and no secrets.
- **Retention.** A share link row is deleted 7 days after it expired or was stopped (retention rule `share_links`).
- **Defaults chosen by the implementer** (the owner can change any): 24 hours, not renewable; one child per link; route
  capped at the newest 500 points; coordinates hidden when the last fix is older than 24 hours, as on the family page;
  the viewer token is kept in the browser tab's `sessionStorage`, so closing the tab signs the viewer out.
- **Consequences.** Migration `0008` adds `share_links` and widens the two audit check constraints. It depends on `0007`,
  which is not applied in production yet (production is `0006`), so `0007` must go first. No new dependencies.

## ADR-030: Forgot password with an emailed one-time code (2026-12-18)
Status: Built on the owner's request on branch `feat/password-reset`; migration `0009`.
- **Why not Supabase's mail.** The owner asked for "Supabase mail". Piko does not use Supabase Auth: accounts live in
  `piko.users` with Piko's own bcrypt hashes and JWTs (ADR-008). Supabase's built-in mailer only sends Supabase Auth's
  own emails, only to the project's team members, a few per hour, and Supabase says it is not for production. It has no
  API for sending another app's message. So Piko sends the email itself over SMTP (Python's standard `smtplib`, no new
  dependency). Any SMTP provider works, including the same one a Supabase project would use as "custom SMTP".
- **Off until set up.** With no `PIKO_SMTP_HOST` and `PIKO_SMTP_FROM`, all three endpoints answer
  `503 SERVICE_UNAVAILABLE "Password reset by email is not set up on this server."` and nothing is stored. The SMTP
  password is a secret file (`PIKO_SMTP_PASSWORD_FILE`, or `PIKO_SMTP_PASSWORD_B64` on Vercel).
- **Flow.** (1) `request` with an email: if it is an active adult account, Piko emails a 9-character code in the
  pairing alphabet (`XXX-XXX-XXX`), valid 15 minutes, to that account's own address and to nothing else. (2) `verify`
  with email and code returns a one-use reset token valid 10 minutes. (3) `complete` with the token and a new password
  (12 to 128 characters, at most 72 bytes) sets the password, ends every signed-in session of that account, and sends a
  "your password was changed" notice. There is no way to reset an account without the code sent to its own address.
- **Enumeration.** `request` gives the same `202 {"status": "sent_if_account_exists"}` for every address, and is padded
  to at least 2.5 seconds so known and unknown addresses take about the same time. A child account (unusable password)
  is treated as unknown. A failed send is logged and audited, and the user still sees the same answer.
- **Guessing.** The code is stored as an HMAC bound to the account (`password-reset` label), the token as sha256. Five
  wrong codes lock that code; a new request replaces any open one; at most 3 requests per account per hour (counted in
  the database); per-IP limits 5 requests and 10 verify/complete calls per hour.
- **Login lockout.** A completed reset counts as a fresh start for the login-failure count, like a successful login.
- **Audit and retention.** Actions `password_reset_requested`, `password_reset_verified`, `password_reset_completed`
  on resource type `user`, with success or a reason; no codes, tokens or passwords. Rows are deleted after one day.
- **Limits.** Web only; the Android app has no sign-in screen of its own for parents. If the SMTP server is slower than
  2.5 seconds, a known address can answer slower than an unknown one.
