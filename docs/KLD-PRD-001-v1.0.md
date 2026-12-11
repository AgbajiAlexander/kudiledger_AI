# KudiLedger AI — Full Product Requirements Document

**Document ID:** KLD-PRD-001  
**Version:** 1.0.0  
**Date:** 11 December 2026  
**Status:** **APPROVED — product requirements baseline.** Product owner approved this Version 1.0 PRD on 11 December 2026. Architecture defaults and acceptance requirements are approved as the development baseline; explicit external/provider, privacy retention, spending, activation and release decisions remain gated as specified in §15. Approval does **not** authorize code modifications, GitHub changes, deployments, procurement or real-user processing.  
**Product:** KudiLedger — WhatsApp-first bookkeeping for Nigerian small businesses  
**Baseline reviewed:** `9560d307c4aa3f9174879ce0d8a172522249e6cb`  
**Source audit:** `KLD-015A_REQUIREMENTS_BASELINE_UNRESOLVED` (user-provided Codex audit)  
**Prepared for:** Product owner and Codex engineering agent  
**Deployment status:** Full financial platform **PRODUCTION NO-GO**. Existing accepted protected fictional Demo Lite must remain unchanged.

---

## 1. Executive product contract

### 1.1 Vision and problem

Nigerian shopkeepers often need to record sales, partial payments, money owed, repayments and expenses while serving customers, using affordable mobile devices, intermittent connectivity and familiar Nigerian English or Pidgin. KudiLedger will provide a reliable authoritative ledger through a mobile web application and an optional WhatsApp conversation interface. Voice notes must ultimately support the same review-first transaction flow, subject to validated accuracy and approved media processing.

**Product promise:** a trader can describe a transaction in plain language or voice, receive a precise, understandable draft, explicitly confirm it, and receive an auditable record or an unambiguous unresolved state—never an invented success. The ledger, not the language model or messaging channel, determines financial truth.

### 1.2 Intended users

- **Business owner:** controls one or more authorized businesses, customers, finances, staff and audit/recovery requests.
- **Authorized staff member:** scoped, revocable permissions for specific organizations/branches; finance capabilities remain disabled until separately activated.
- **Customer/third party:** may appear as a ledger subject; is **not** automatically an authorized KudiLedger actor because their phone number or name appears in a message.
- **Operations/recovery operator:** explicitly approved, limited operational role; cannot rewrite committed financial history through recovery tools.
- **Product owner/deployment custodian:** approves provider activation, hosting, expenditure, migration, restore and release decisions.

### 1.3 Version 1.0 approved scope versus decisions

The product owner approved this v1.0 requirements baseline including WhatsApp **text and voice**, explicit transaction confirmation, core bookkeeping, business/staff access, reports/exports and operational security. **Subscription billing and commercial plan enforcement are deferred.** Proposed engineering defaults (such as provider-neutral transport, text-first implementation and safe review-first operation) may inform local synthetic design, but selecting a live Meta/BSP transport, approving a CSV data contract, setting speech accuracy thresholds, authorizing retention durations, activating staff finance or starting a pilot still requires the specific decisions recorded in §15.

### 1.4 Non-goals for this release

Payment processing, direct bank account access, automated collection or debt enforcement, payroll, inventory/point-of-sale hardware, taxes calculated on the user's behalf, multi-currency ledgering, subscription billing, public self-service merchant onboarding, AI-generated unsupervised financial writes, and automatic correction of historical ledger entries. Future product ideas are not silently part of v1.0.

## 2. Release definitions and governance

**R1 — Feature-complete in isolated synthetic environments:** all approved functional requirements have supported code paths, automated tests, documented activation states and meaningful end-to-end journeys; WhatsApp provider fixtures and voice sandbox tests may substitute for live services **only if clearly labeled synthetic**. Real voice cannot be marked accurate solely because mock transcription works.

**R2 — Supervised pilot READY (separate approval):** R1 plus approved live provider onboarding and test identities, privacy/legal review, approved commercial-eligible host and gateway, physical Android/assistive-tech/printer tests, off-host encrypted restore and timed RPO/RTO exercise, monitoring and alerts, Stage B evidence and operational signoffs, budget and escalation arrangements. Real merchant data remains prohibited until the product owner separately authorizes onboarding.

**R3 — General commercial launch:** excluded from this PRD's automatic authorization. Requires independent commercial eligibility, scale, support, pricing, contracts and go-live approval.

A merged PR or green CI **never** constitutes provider, financial-router, merchant-data or production activation approval. Preserve `kudiledger-demo-lite` project `prj_DHlxFlz5Zl6IuQBZzYObr8dr8oJj`, accepted deployment `dpl_2CN7dxdDsxA1AyhwTPhPw1dEgpSJ`, and All Deployments authentication. Do not use the personal/non-commercial Vercel Hobby demo as commercial hosting.

## 3. User journeys and acceptance examples

### UJ-01 — Owner onboarding and safe sign-in

An approved owner is provisioned through an authorized invitation or existing account path, proves account control, signs in, and selects only businesses they own. Invalid/expired/reused invitations, repeated login attempts and revoked sessions cannot access private records. No public registration or real invitations are activated without separate approval.

### UJ-02 — Sale with partial payment

Owner selects a customer, enters total ₦12,500.00 and paid-now ₦5,000.00, reviews a clear summary, and confirms. Ledger records one immutable sale and outstanding ₦7,500.00. If the response disappears after commit, the recovery flow checks the original reference rather than creating a second sale. A zero paid-now amount is valid where sale policy permits.

### UJ-03 — Debt repayment and expense

A repayment of ₦2,500.00 reduces the example debt to ₦5,000.00. A separate ₦800.00 business expense increases expenses but neither extinguishes debt nor counts as a customer repayment. Overpayment is rejected atomically; all amounts use integer kobo.

### UJ-04 — WhatsApp typed transaction

An **already linked and authorized** business actor sends “Musa buy goods of 12500 naira, pay 5000 now.” The authenticated WhatsApp adapter validates the provider event and sender binding, then returns a *draft only*: customer identity, transaction kind, total, paid amount, outstanding, business and expiry. Actor must explicitly approve the current immutable revision. The authoritative ledger performs exactly one committed effect; bot returns a record reference/receipt only after verified commit. Ambiguous “Musa” matches are clarified; no auto-selection.

### UJ-05 — WhatsApp voice note

Authorized actor sends a supported voice note. Only with prior approved voice-processing consent and permitted media workflow, the system retrieves it through a verified provider, enforces bounds and uses a reviewed recognizer. The transcript is displayed as **unverified text**, then interpreted as a **draft**, reviewed/edited and explicitly confirmed. Failed, low-confidence or ambiguous speech falls back to typing/manual entry; nothing posts automatically.

### UJ-06 — Interrupted or duplicated message

Provider delivers a signed event twice, out of order, or replays it after a restart. Same delivery ID and identical payload produce the original processing state, not a second draft/write; same ID with conflicting payload is quarantined and alerted. Missing confirmation outcome is **unresolved**, not assumed successful; reconciliation reads authoritative ledger and immutable intent.

### UJ-07 — Staff revocation

Owner revokes a staff assignment during a pending conversation. Any later confirmation must recheck live permissions/tenant scope and fail closed. Existing committed records remain auditable; no new financial effects result from revoked authority.

### UJ-08 — Reports/exports and receipts

Owner selects an Africa/Lagos business day and sees sales, cash receipts, expenses, reversals and outstanding balance with clear definitions. Export is explicitly invoked, scoped, logged, safe against spreadsheet formula injection, and contains no other business's data. Receipts identify transaction reference and whether external payment verification occurred.

### UJ-09 — Recovery drill

Custodian restores an encrypted off-host backup to a fresh isolated host. Restore verification checks checksum, audit trail, accounts, customer balances, committed references, uncertain attempts, revocation and post-snapshot reconciliation. The target (not yet proven) is **RPO ≤24 hours, RTO ≤2 hours**.

## 4. System architecture (target, not deployment approval)

```mermaid
flowchart LR
  A[Mobile Web Dashboard] --> G[Authenticated API / Gateway]
  W[WhatsApp Cloud API - future approved channel] --> H[Webhook verification boundary]
  H --> Q[Durable inbound inbox / replay guard]
  Q --> I[Actor & business authorization]
  I --> C[Draft + conversation state]
  V[Consented voice-note processing - gated] --> C
  C --> F[Review / immutable confirmation]
  A --> F
  F --> R[Recovery journal + transactional ledger]
  R --> D[(Authoritative SQLite; approved single-writer host)]
  D --> T[Receipts / reports / CSV]
  T --> A
  T --> O[Outbound message queue - provider gated]
  O --> W
```

**Existing:** FastAPI, mobile dashboard, durable SQLite owner ledger, exact-kobo journal, reports/receipts and typed transaction drafts. **Synthetic/unmounted:** conversation-to-ledger harness; isolated audio benchmark. **Missing live:** WhatsApp provider webhook, sender linking, outbound transport, provider delivery de-duplication and real recognized voice flow. Do not present these future modules as already implemented.

### 4.1 Boundary invariants

1. Messaging transport is untrusted input; authenticity verification precedes parsing or tenant lookup.
2. Provider event identity, conversation/draft identity, approval identity and ledger operation identity are distinct immutable keys.
3. A phone number is an identifier to verify and bind, **not** proof of authorization. Recheck binding on every sensitive action.
4. All amounts canonicalize to integer kobo before a draft may be confirmed; no floating-point ledger state.
5. Every financial mutation travels through existing authorization, confirmation, idempotency and recovery controls.
6. Uncertain outcomes are never retried blindly. Read/reconcile the original operation; stop on conflict.
7. Ledger commit must be authoritative before claiming “recorded” or issuing a final receipt.
8. Owner/staff/branch access is evaluated server-side at both draft creation and final confirmation.
9. All outbound messaging is restricted by consent, channel rules, templates, budget and current authorization.
10. Local demo, test fixtures and external provider adapters remain separate and disabled by default.

### 4.2 Proposed logical records (additive migration design; **not yet approved schema**)

| Record | Minimum fields | Critical constraint |
|---|---|---|
| `channel_bindings` | ID, actor, organization/business, provider account/phone identity, verified state, consent status, effective/revoked time, version | Unique active binding policy; verified linking, reassignment and revocation audit |
| `provider_inbox` | provider, provider-account ID, event ID, payload digest, received time, state, redacted error | Unique scoped provider event; conflicting replay quarantined |
| `conversation_drafts` | immutable draft revision, actor/business/customer IDs, normalized integer-kobo fields, expiry, source IDs, status | Revision-specific approval; expiry and revocation checks |
| `confirmations` | approval token digest, revision ID, actor, business, timestamp, operation key, state | One accepted approval for one immutable revision |
| `channel_outbox` | outbound reference, actor/business scope, approved template/free-form policy, status, provider ID, retry state | Delivery retry is not financial write retry |
| `media_processing` | media reference, consent/version, max size/duration, deletion deadline, state, model/version digest | Gated, least privilege, bounded retention |
| `audit_events` | actor, business, action, safe metadata, timestamp, outcome and correlation IDs | No credential/transcript leakage; append-only evidence |

Use schema versioning and additive migrations; never mutate production tenant mappings or mount staff financial routes on the strength of this PRD alone. Resolve SQLite writer concurrency and channel mailbox durability before choosing tables/transactions. Map old business IDs and branch IDs explicitly.

## 5. Functional requirements — core finance and identity

The **priority** column is P0 (safety/correctness), P1 (v1 core experience), P2 (optional/later). All statuses are **baseline observations**, not release approvals.

| ID | Priority | Requirement and testable acceptance criteria | Baseline / gate |
|---|---|---|---|
| FIN-001 | P0 | Authorized owner sign-in, logout, session expiry/revocation, anti-enumeration and login throttling; invalid/expired credentials denied in automated tests. | Core implemented locally; hosted mail/login acceptance pending. |
| FIN-002 | P0 | Strict organization/business/branch isolation on every read, write, receipt, export and recovery path; cross-tenant probes return deny without data leaks. | Owner routes partly verified; expanded branch paths gated. |
| FIN-003 | P0 | Owner-managed staff roles, branch assignments, invitation acceptance and revocation; financial routes default unmounted until separate activation and verified migrations. | Staff discovery/management present; financial activation NO-GO. |
| FIN-004 | P1 | Create/search/select customers; namesakes require explicit selection, and saved drafts retain immutable customer ID; replay cannot duplicate creation. | Owner flow implemented; cross-channel identity checks needed. |
| FIN-005 | P0 | Sale total >0, 0 ≤ amount-paid ≤ total, at most two decimals; one confirmed immutable sale and exact outstanding debt; duplicates same effect only. | Owner ledger implemented; channel acceptance pending. |
| FIN-006 | P0 | Repayment positive, ≤ currently outstanding, server-side atomic guard; no debt underflow under concurrency or replay. | Implemented locally. |
| FIN-007 | P0 | Expense positive, idempotent, categorized/described where approved; affects expense total only. | Implemented locally. |
| FIN-008 | P1 | Owner-only approved adjustments/reversals with immutable correction trail, reason and references; define WhatsApp exclusion unless explicitly approved. | Owner APIs partly present; UI/channel scope unresolved. |
| FIN-009 | P0 | Every financial operation requires explicit human approval of precise amount, customer, business and immutable revision; changed draft invalidates approval. | Existing owner confirmation; channel bridge not mounted. |
| FIN-010 | P0 | Stable operation keys, durable recovery journal, exactly one effect for successful retries, safe conflict and unknown-outcome handling. | Local tests exist; provider replay integration missing. |
| FIN-011 | P1 | Receipts for sale/repayment/expense show correct amounts, original reference, local time and external-payment disclaimer; narrow-roll/A4 safe print. | Core implemented; device printing unverified. |
| FIN-012 | P1 | Business-day reporting uses Africa/Lagos boundaries and reports paid cash versus unpaid debt distinctly; historical reversals shown separately. | Implemented locally. |
| FIN-013 | P1 | Customer statement and searchable transaction history, business-scoped and paginated; accurate reconciled totals. | APIs present; intended client surfaces need audit. |
| FIN-014 | P1 | Owner-requested CSV exports with configurable approved fields, explicit date scope, no cross-tenant data or formula injection, safe filename and access audit. | Proposed v1 capability; implementation not verified. |
| FIN-015 | P0 | Server-authoritative error messages for invalid amounts, conflicting refs, revoked access and uncertain write; no false success. | Financial foundations implemented; channel needs integration. |
| FIN-016 | P1 | Mobile dashboard supports core transactions and recovery without dependence on WhatsApp; usable on budget Android and interruption cases. | Local browser tested; physical acceptance pending. |

## 6. WhatsApp requirements

**Initial architecture choice proposed:** Meta WhatsApp Business Platform Cloud API behind an adapter interface. It is a design assumption pending provider selection, permissions, phone number, templates, budget and legal review. Do not hardcode one provider into core ledger services.

| ID | Priority | Requirement and acceptance criteria | Activation boundary |
|---|---|---|---|
| WA-001 | P0 | Approved webhook GET challenge path and POST signature verification over **raw request bytes**, constant-time signature comparison, correct secret scope; reject tampered, missing/oversized/malformed events before ledger access. | Synthetic signed fixtures now; provider endpoint only after approval. |
| WA-002 | P0 | Durable inbox with scoped unique delivery keys, payload digest, redacted audit; duplicated delivery preserves original outcome; conflicting duplicate quarantined, restart replay safe. | No live provider credentials required for local test. |
| WA-003 | P0 | Sender must complete owner-controlled account/number linking with freshness, consent, actor/business scope and revocation checks; shared/recycled numbers fail closed. | Linking policy decision pending. |
| WA-004 | P0 | Messages for wrong tenant, unknown sender, revoked staff or inactive business cannot reveal balances/customer existence or create drafts. | Synthetic negative matrix mandatory. |
| WA-005 | P1 | Authorized typed sale, repayment and expense expressions create a revisioned **review-only** draft with naira/kobo preview and a distinct approve/cancel action. | Expand supported phrases; preserve manual fallback. |
| WA-006 | P0 | Approval binds actor, business, customer ID, kind, exact kobo, source event and draft revision; double tap, retry, delayed reply, expiry and revocation yield at most one ledger effect. | Channel write path remains disabled pending safety review. |
| WA-007 | P1 | Bot reports only confirmed authoritative transaction result/receipt reference; uncertain outcomes are labeled pending reconciliation with no duplicate financial submission. | Verify lost-response and recovery paths. |
| WA-008 | P1 | Outbound receipt/confirmation/status dispatch has its own durable outbox and delivery status; outbound retries do not repeat ledger mutations. | Provider send withheld until approval. |
| WA-009 | P1 | Respect current platform messaging-window/template/consent rules, rate limits, opt-out and cost ceilings; no unsolicited messages. | Confirm latest terms/pricing before provider activation. |
| WA-010 | P0 | Handle out-of-order events, expired drafts, number reassignment, conflicting approvals, unsupported media, spam and abusive rate; redact logs. | Automated adversarial matrix required. |
| WA-011 | P1 | Accessible plain-language English responses and carefully tested Nigerian Pidgin variants with clear action/amount/identity confirmation. | Language corpus and negative cases reviewed. |
| WA-012 | P1 | Business balance/receipt queries available **only** to currently authorized linked actors; financial disclosure minimization and per-actor authorization. | Query scopes require approval. |
| WA-013 | P1 | Voice-note media message enters approved media intake and transcript-review flow; never automatic posting. | Voice evidence gates apply (§7). |
| WA-014 | P0 | Feature flag defaults OFF for all real provider ingress, outbound sends and channel ledger commits. Kill switch disables new message effects without blocking safe evidence collection. | Explicit activation required. |

## 7. AI, language and voice requirements

| ID | Priority | Requirement and acceptance criteria | Baseline / gate |
|---|---|---|---|
| AI-001 | P0 | Typed parser produces typed structured draft with source span/provenance, confidence or unresolved flags, canonical kobo and explicit customer resolution; no generated ledger SQL or mutation. | Deterministic draft parser exists. |
| AI-002 | P1 | Coverage suite includes Nigerian English, selected Pidgin, worded amounts, partial sales, repayments, expenses and ambiguous edge cases; report accuracy per class. | Current phrase coverage limited. |
| AI-003 | P0 | Unsupported amounts, multiple inconsistent candidates, speech uncertainty and namesakes do not become confirmable without manual resolution. | Fail-closed cases mandatory. |
| AI-004 | P0 | If an external LLM is considered later, invoke through server-side approved gateway with no exposed secrets, no direct financial write tools and strict output validation. | External provider not presently required or authorized. |
| VOICE-001 | P1 | Approved WhatsApp voice media ingestion validates message authenticity, consent, MIME/codec, bytes, duration, scan/processing scope and deletion timetable; unsupported media rejected safely. | Not live; browser sample capture is not transcription. |
| VOICE-002 | P1 | Transcription engine must run only in approved privacy/security execution boundary with pinned runtime/weights, time and resource limits, no uncontrolled egress, and verified model provenance. | Offline tool exists; lab evidence incomplete. |
| VOICE-003 | P0 | Transcribed amount, transaction type, customer identity and confirmability evaluated on separately approved consented/licensed held-out Nigerian English and Pidgin examples. Dangerous false-confirmable cases must be **zero in the approved release test set**; other numerical go/no-go thresholds require owner approval before trial. | Benchmark corpus empty; real recognition INCONCLUSIVE. |
| VOICE-004 | P0 | User sees/editable transcript and draft, then explicitly approves immutable revision; low quality, ambiguity or failure falls back to typed/manual input. | Mock transcription only. |
| VOICE-005 | P0 | Raw media/transcripts excluded from routine logs, protected in transit/at rest, time-bounded deletion and subject-rights policy approved; no training reuse without documented separate authorization. | Privacy decision pending. |

**Release distinction:** text capability may be built and tested first. **The full v1 feature-complete claim still requires the approved voice feature** unless the owner formally revises scope. No fabricated speech-performance figures.

## 8. Reporting, exports, accessibility and UX

| ID | Priority | Acceptance criterion |
|---|---|---|
| UX-001 | P1 | Common operations accessible in ≤3 primary navigation actions on the intended dashboard; clear amount, debt and cash definitions; no misleading 'profit' claims. |
| UX-002 | P1 | Support viewport widths 320/360/390/430/768/1440px and 200% text scaling with no critical overflow or inaccessible actions. |
| UX-003 | P1 | Keyboard navigation, semantic names, status and error announcements, visible focus, minimum approved touch targets and reduced motion; include physical TalkBack evidence for pilot. |
| UX-004 | P1 | Naira inputs preserve typed precision and explain invalid values; preview must use same canonical validation as commit. |
| RPT-001 | P1 | Dashboard/date reports and statements reconcile with ledger under UTC/Lagos boundaries, leap days, reversals and after restore. |
| RPT-002 | P1 | Export least-privilege CSV and sample receipt print preview; audit generated exports, prevent formula execution in spreadsheet viewers, and avoid browser persistence of sensitive files. |
| RPT-003 | P1 | Record and test intended historical receipt-name behavior (snapshot at transaction time versus current directory names); do not silently change financial history. |

## 9. Security, privacy and resilience requirements

| ID | Priority | Acceptance criterion |
|---|---|---|
| SEC-001 | P0 | Default-deny authorization and live revocation on all financial/channel endpoints, including delayed draft approvals. |
| SEC-002 | P0 | TLS, trusted-proxy separation, direct-origin denial, secure headers, secret isolation, no public access to database, logs or backups on the approved host. |
| SEC-003 | P0 | No duplicate monetary effects under concurrent requests, timeouts, crash/restart or duplicate provider events; exactly reconciled integer-kobo balances. |
| SEC-004 | P0 | Signed webhooks, input schema and byte bounds, abuse/rate limiting, replay protection, no PII leaks on invalid identifiers. |
| SEC-005 | P0 | Owner-approved data inventory, lawful basis, consent/notice, user rights, retention/deletion, processor and cross-border transfer review under applicable Nigerian privacy requirements. Do not claim legal clearance without review. |
| SEC-006 | P0 | Security logs redacted and correlated via non-secret IDs; no credentials, audio, customer transaction descriptions or raw messages by default. Restricted evidentiary retention. |
| SEC-007 | P0 | Encrypted off-host snapshots, separated restore/decryption authority, integrity checks, writer fencing, restore in a fresh host and ledger reconciliation. Target RPO ≤24h and RTO ≤2h measured in an authorized exercise. |
| SEC-008 | P0 | External health checks, tested alerts, incident escalation, pause-write and controlled restart/rollback; do not assume cloud readiness from loopback tests. |
| SEC-009 | P0 | Stage B remains `NOT_VERIFIED` until three-host/19-stage exercise, ten negative permission probes, independent provenance and required human signoffs actually pass. |
| SEC-010 | P0 | Restore/account recovery revokes old sessions and links; audit and uncertain financial states preserved and reconciled. |
| SEC-011 | P0 | Rollback and migration plan documented; owner approval for production restore, tenant activation and external resources. |
| SEC-012 | P0 | Mobile carrier interruption, Android restart, TalkBack and receipt printer verified on actual intended hardware before pilot acceptance. |

### 9.1 Data classification, draft policy and retention decisions

- **Restricted:** customer name/phone, business membership, financial ledger, receipts, provider sender identifiers, raw transcripts and voice media. No real records in CI, public artifacts or the Demo Lite.
- **Secrets:** provider access tokens, webhook app secret, encryption keys, auth tokens and cookies; managed outside Git and logs with access and rotation procedures.
- **Proposed retention policy (UNAPPROVED):** keep durable financial/audit records according to owner/legal-approved obligations; provider raw events only as long as needed for reliable reconciliation; raw voice media minimized and deleted promptly once processing is complete; define explicit durations, backups treatment and deletion audit before live use.
- **Data geography:** proposed hosted regional choices in commissioning documents do not establish lawful cross-border transfers; require review of vendor agreements, data processors and Nigerian privacy obligations before provisioning.

## 10. Acceptance strategy and verification evidence

### 10.1 Test layers

1. **Unit:** integer-kobo parsing/normalization, type classification, permissions, expiry and auth decisions.
2. **Database:** atomic write and immutable history, reference uniqueness, concurrent repayment, crash recovery, rollback and migration fixtures.
3. **Channel fixtures:** verified webhook signature, size limit, duplicate/conflicting ID, out-of-order deliveries, unknown sender, number re-link, revoked actor, expiration, dropped response and external send failure.
4. **Synthetic end-to-end:** mock provider event → authorized actor → exact reviewed draft → single ledger effect → committed receipt → outbound result; restart and replay variants.
5. **Browser:** full mobile UI, 200% scaling, keyboard, financial forms, privacy storage, network and receipt printing.
6. **Gated speech:** real controlled recognizer on approved corpus, financial error/confusion analysis by Nigerian English/Pidgin/acoustic condition.
7. **Approved-host:** HTTPS, auth, origin restrictions, provider delivery, metrics/alerts, encrypted backup and actual timed restore.
8. **Physical/pilot:** budget Android devices, TalkBack, carrier disruptions, physical printer and supervised merchant pilot only after approval.

### 10.2 Non-negotiable invariant tests

- Same accepted operation/reference under 100 simulated duplicate/reordered deliveries produces **exactly one** committed financial effect; changed payload under same key conflicts, never rewrites.
- Revocation between draft and approval prevents commit.
- Namesake/unknown customer cannot be silently selected; cross-business identifier cannot reveal whether a private customer exists.
- Sale ₦12,500 / paid ₦5,000 produces ₦7,500 outstanding. Repayment ₦2,500 leaves ₦5,000; expense ₦800 does not change debt.
- Failed acknowledgment after ledger commit yields a recoverable **unknown** or verified original result; not a fresh write.
- No speech recognition or draft classifier result writes without immutable human confirmation.
- Restore reconciliation finds zero unexplained kobo differences; no unsafe resumption with missing post-backup effects.

### 10.3 Initial supervised pilot success targets (historical proposed criteria; confirmation required)

Proposal in commissioning records: up to **three shops**, **six traders**, **14 days**; zero duplicate financial effects and cross-business disclosures; daily reconciliation with zero-kobo discrepancy; at least **90%** first-attempt completion over at least **20 observed ordinary workflows**; uncertain operations dispositioned or explicitly held within **15 minutes** during supervised support; proven RPO/RTO. These are **not** authorization to recruit traders or launch the pilot.

## 11. Prioritized engineering backlog and dependencies

| Slice | Outcome, suggested code scope | Entry condition | Completion evidence |
|---|---|---|---|
| **KLD-015B** | Synthetic text-only WhatsApp transport contract: webhook envelope validator, fake inbox/outbox, actor lookup interface, idempotency and no-write sink | PRD v1 owner signoff on essential identity/confirmation rules | Adversarial fixtures, no real APIs, zero ledger effects, unmerged PR |
| **KLD-015C** | Durable inbox and linked-actor/tenant authorization with revocation and replay | 015B reviewed/merged | Restart, competing delivery and cross-tenant denial tests |
| **KLD-015D** | Revisioned draft, confirmation and existing atomic ledger/recovery bridge behind OFF switch | 015C + reviewed migration plan | One exact committed effect, lost response, expiry and rollback tests |
| **KLD-016A** | Synthetic outbound status/receipt adapter; template/policy constraints, safe delivery replay | 015D | Mock provider E2E with no premature receipt and no second write |
| **KLD-016B** | Full mobile owner workflows, statements, history and CSV export with disclosure and security tests | Confirm reporting/export scope | Financial/browser/authorization acceptance |
| **KLD-017A** | Voice intake contract, consent, bounded media fixture and mock transcription | Privacy/retention decision | Safe, disabled-by-default test harness |
| **KLD-017B** | Approved Linux sandbox/corpus and genuine offline ASR benchmark, select architecture | Explicit lab, dataset, licensing and model approvals | Real error and financial safety metrics; no live deployment |
| **KLD-017C** | Voice draft-review journey with safe fallback; integrate only after approved accuracy gates | 017B accepted | E2E consent, failure, edit and human confirm tests |
| **KLD-018A** | Staff/branch activation prerequisites, owner reconciliation, migration/rollback and permission review | Separately approved staff activation scope | Default-deny and rehearsal evidence; no automatic mounting |
| **KLD-018B** | Operational recovery, physical-device and privacy gate closure | Named humans, approved hosts and evidence scope | Stage B/physical/restore evidence |
| **KLD-019** | Live provider and hosted staging commissioning after provider, cost and legal approvals | Explicit external authorization | Real webhook/provider/TLS/backup/alert/physical acceptance |
| **KLD-020** | Feature-complete audit and final release gate; pilot decision | All approved feature slices and human checks | Signed requirement matrix, NO-GO exceptions resolved |

These identifiers are **planning labels**, not completed work or permissions. Each implementation slice should use an isolated worktree, focused scope, negative security tests, exact-head CI, reviewable PR and explicit merge authorization. Do not stage deployments during development.

## 12. Traceability to KLD-015A audit baseline

| Audit requirement | PRD mapping | Baseline conclusion to preserve |
|---|---|---|
| FIN-01..FIN-10 | FIN-001..FIN-016, SEC-001..SEC-010 | Owner ledger and recovery implemented synthetically; staff/host activation pending |
| TXT-01 | AI-001..AI-003, WA-005 | Typed grammar partial; reviewed drafts only |
| CHAT-01 | WA-005..WA-007, FIN-009..FIN-010 | Synthetic conversation harness; unmounted live channel |
| WA-01..WA-02 | WA-001..WA-014 | Real provider adapter and outbound messaging missing |
| VOICE-01 | VOICE-001..VOICE-005 | Mock demo and isolated benchmark; real recognition inconclusive |
| OPS-01..OPS-02 | SEC-002, SEC-007..SEC-012 | Approved-host and physical evidence outstanding; Stage B NOT_VERIFIED |
| PROD-01 | FIN-014, RPT-002; deferred billing | Exports need confirmation; billing deferred |

## 13. External dependency and cost-control register

| Dependency | Why needed | Current authority |
|---|---|---|
| WhatsApp business account, app/number and provider choice | Live webhook, templates and outbound messaging | **NOT AUTHORIZED**; synthetic adapters only |
| Meta/BSP rules, message windows, rates and templates | Transport compatibility, consent and cost cap | Reverify current official pricing and approved categories before activation; do not assume free messaging |
| Approved identity verification and contact linking | Avoid cross-tenant or recycled-number disclosure | **OWNER DECISION REQUIRED** |
| Real audio consent, licenses, corpus, model weights and Linux host | Meaningful Pidgin/English accuracy and isolation | **NOT AUTHORIZED**; Group B failure unresolved |
| Hosting, persistent storage, gateway, DNS and credentials | Real backend and live provider integration | **NOT AUTHORIZED**; gateway-only synthetic design exists |
| Cross-border data, retention and processor assessment | Compliance and customer trust | **LEGAL/OWNER REVIEW REQUIRED** |
| Human operators and recovery reviewers | Restore provenance and incident response | **NOT COMPLETE** |
| Actual Android/TalkBack/carrier/receipt-printer validation | Pilot usability and error recovery | **EVIDENCE PENDING** |
| Subscription billing | Business monetization | **DEFERRED FROM v1** |

## 14. Readiness matrix

| Gate | Feature-complete R1 | Supervised pilot R2 |
|---|---|---|
| Approved versioned PRD and unresolved decisions | Required | Required |
| Core financial invariants and branch isolation | Synthetic pass | Host/runtime pass |
| WhatsApp text workflows | Provider fixtures pass | Approved live account + real signed delivery pass |
| Voice capability | Genuine approved accuracy/isolation evidence for stated v1 scope | Approved media/provider and user consent end to end |
| Staff finance | Default OFF until explicitly approved; policy path covered | Activation and migration rehearsal if pilot includes staff |
| Backups and operational recovery | Repeatable synthetic restore | Off-host encrypted restore, actual RPO/RTO and Stage B evidence |
| Mobile/print accessibility | Automated browser tests | Physical Android/TalkBack/printer tests |
| Privacy, retention and processor review | Design and negative tests | Signed policy, contracts and live controls |
| Spending and external resources | No external purchase | Explicit itemized owner approval |
| Launch approval | Not implied | Separate product-owner signoff |

## 15. Decision register — outstanding approvals before irreversible or external work

| ID | Proposed default | Decision needed / blocking stage |
|---|---|---|
| DEC-01 | Meta WhatsApp Cloud API behind provider-neutral adapter | Confirm provider before **live** work; synthetic adapter may use compatible fixtures |
| DEC-02 | Phone linking by authenticated owner-initiated challenge, binding to one active actor/business context | Define shared/recycled numbers, staff device sharing, account recovery and revocation before channel financial use |
| DEC-03 | Chat can create sale, repayment and expense drafts plus scoped balances/receipts; no chat reversals or debt adjustments | Confirm channel transaction allowlist before confirmation bridge |
| DEC-04 | Explicit approve/cancel of revisioned draft; approval expires, changes require new approval | Confirm expiry and exact UX/content before channel write activation |
| DEC-05 | v1 includes real voice with evidence gate; text built first | Confirm voice as mandatory for R1 versus approved separate release track |
| DEC-06 | Real voice uses reviewed local sandbox unless owner accepts an externally processed data path | Decide provider and data processing/consent before real audio |
| DEC-07 | Retain metadata as needed for audit; minimize raw provider messages and audio | Approve exact durations, deletion and lawful basis before live processing |
| DEC-08 | Owner plus least-privileged scoped staff roles; staff finance OFF initially | Confirm v1 staff feature and branch activation extent |
| DEC-09 | CSV customer statements and transaction exports, no Excel macro/PDF export requirement | Confirm file schema, name snapshots, data minimization and permitted recipient |
| DEC-10 | No subscription billing in v1 | Approved scope; may revisit later without blocking feature work |
| DEC-11 | Single-authoritative-host persistent SQLite with controlled backups for supervised pilot, subject to host review | Verify concurrency, scaling and provider policies before provisioning |
| DEC-12 | 3 shops / up to 6 traders / 14 days for proposed pilot | Separate pilot approval with named operators and privacy basis |
| DEC-13 | Use approved existing architecture/security review process; independently verifiable evidence and named human signoffs for recovery | Assign actual signoffs; do not fabricate independent actors |
| DEC-14 | Keep Demo Lite owner-authenticated and fictional on Hobby | Already accepted; commercial public client access requires separate eligible hosting decision |

## 16. Change control and next action

1. The product owner approved PRD `1.0.0` on 11 December 2026 as the authoritative product requirements baseline. Unresolved decisions in §15 remain explicitly gated; this approval does not imply that live provider, privacy, staff-activation, cost or pilot choices have been made.
2. Pin this approved PRD and its checksum into the repository through a **separately authorized documentation-only PR**. No GitHub mutation is implied by document approval.
3. Next scope **KLD-015B** as a local synthetic, **no-write** transport slice. A later owner instruction must authorize its isolated worktree and unmerged implementation PR.
4. Keep real WhatsApp, real voice, staff financial activation, hosted backend, paid resources, real merchant data and deployment behind explicit approval gates.
5. Do not alter the accepted Vercel Demo Lite during full-product development.

### Hard stop conditions

Unsafe or unexplained financial effects; cross-business disclosure; missing sender authorization; unknown message provenance; provider request not authenticated; false confirmation; unverified amount; real audio without consent; unsupported tenant mapping; missing backup/recovery provenance; external spending request; or any proposal to turn on the full financial platform before signoffs.

---

## 17. Source provenance and research notes

**Grounding:** KLD-015A audit provided by the owner; repository baseline README, `AGENTS.md` per audit, `docs/KLD-007A-saas-architecture.md`, `docs/KLD-007D-activation-readiness.md`, `docs/KLD-008B-recovery-execution-readiness.md`, `docs/KLD-009G-isolated-speech-benchmark.md`, `docs/KLD-012C-gateway-staging.md`, `docs/commissioning-plan.md`, `docs/KLD-014A-trader-experience.md`, and approved owner scope in the conversation. Historical files are interpreted as supporting evidence, not automatic proof that their feature or deployment gates passed.

**External references to verify before implementation/live use:** Meta Webhooks signature and challenge docs (`https://developers.facebook.com/docs/graph-api/webhooks/getting-started`); WhatsApp Business Platform documentation (`https://developers.facebook.com/documentation/business-messaging/whatsapp/overview/`); Nigeria Data Protection Commission / Nigeria Data Protection Act 2023 (`https://ndpc.gov.ng/`). Provider pricing and messaging windows may change; do not fix charge amounts in this specification.

**Document interpretation:** The product owner approved this Version 1.0 requirements baseline. Items identified as proposed or awaiting explicit external/provider/privacy decisions remain unresolved and must be decided before the affected irreversible action. Approval does **not** grant code, GitHub, provider, purchasing or deployment permissions. Full financial application **PRODUCTION NO-GO**.
