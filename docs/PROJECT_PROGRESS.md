# Project progress

Legend: [x] done and verified · [ ] to do · (!) needs action from Vinay

## Phase 1 – Project foundation ✅ (2026-11-27)

- [x] Inspected workspace (empty directory)
- [x] Found a broken Python 3.15 install (split across two folders), installed Python 3.13.17 (user scope)
- [x] Git available (2.56.1); repository initialised, nothing committed yet
- [x] Virtual environment `.venv` (Python 3.13.17)
- [x] Project structure, `requirements.txt`, `requirements-dev.txt`
- [x] `.env.example`, `.gitignore` (verified with `git check-ignore`)
- [x] Settings loader (`.env` + validated `config.yaml`)
- [x] Logging with PII and secret redaction
- [x] SQLite + SQLAlchemy + Alembic initial migration
- [x] Module A: profile schema, loader, idempotent DB import
- [x] Execution log + `record_execution` helper
- [x] Flask app factory, login (hashed password, CSRF, fail-closed), overview and profile pages
- [x] CLI: `init-db`, `validate-profile`, `import-profile`, `show-profile`,
      `set-dashboard-password`, `generate-secret-key`, `check-config`
- [x] 64 tests passing; dashboard smoke-tested under waitress
- [ ] (!) Place resume at `data/private/resume.pdf`
- [ ] (!) Verify `data/private/profile.yaml` against the resume; fill in institution, years, email, phone
- [ ] (!) Run `python -m app.cli set-dashboard-password`

## Phase 2 – Job discovery ✅ (2026-11-27)
- [x] Probed 215 candidate companies × 3 platforms; 59 real boards with India openings in `config/companies.yaml`
- [x] Shared HTTP client: timeouts, neutral User-Agent, retry/backoff on 429/5xx, Retry-After cap
- [x] Greenhouse, Lever, Ashby clients → one normalised `JobPosting` (one bad job never fails a board)
- [x] Title matcher (level-word aware, aliases in `config.yaml`), seniority screen (keywords + levels III+)
- [x] Location classifier (India / remote-India / remote-global / remote-unspecified / other)
- [x] Experience extraction (ranges, "N+", number words, freshers; lenient minimum)
- [x] Dedup: source ID → canonical URL → company+title (alternate locations recorded)
- [x] Closed-posting detection, only after a successful board fetch
- [x] `jobs` table + Alembic migration; `JOB-001` public IDs
- [x] CLI: `discover-jobs [--company X] [--dry-run]`, `list-jobs`
- [x] Dashboard: Jobs list + detail (untrusted text escaped, only http(s) links)
- [x] 187 offline tests + 4 live tests against real APIs (`pytest -m live`), all passing
- [x] Real run: 9,182 postings from 59/59 boards → 16 matching jobs stored; re-run is idempotent
- [x] Real-data audit found and fixed: alias over-matching (CSM roles), US/EU-remote jobs kept,
      too-strict 30-day age cut-off (now 90)
- [ ] (!) Decide whether to add roles surfaced by the audit (e.g. "ServiceNow Platform Support",
      "Functional Consultant", "IT Support") as aliases in `config.yaml`

## Phase 3 – AI job analysis (in progress, 2026-11-27)
Decision: analysis runs on a **free local model via Ollama** (user's choice, to avoid API cost).
The Claude API path is kept and selectable with `analysis.provider: anthropic`.
- [x] Profile reconciled with the resume PDF (institution, years, contact, summary, skills)
- [x] Resume text extracted locally (pypdf); name/email/phone/profile links removed before use
- [x] Fixed 6-dimension rubric (100 points); overall score computed in code, ranges validated
- [x] Prompt: untrusted job text delimited and defanged; claims restricted to resume evidence
- [x] Provider interface: Ollama (JSON-schema constrained output, explicit context size,
      pre-send size check) and Claude (structured outputs, refusal handling, caching)
- [x] `job_analyses` table + migration; staleness tracked by candidate/rubric/model hash
- [x] CLI: `analyse-jobs [--job] [--limit] [--force] [--dry-run]`, `show-analysis`,
      `check-consistency [--sampled]`; `check-config` reports Ollama/model status
- [x] Dashboard: match score column, sort by best match, full analysis on job page
- [x] 259 offline tests passing (fake model servers)
- [x] Ollama 0.40.18 + qwen2.5:3b installed by the user
- [x] First real run (LLM-scored): 4.5 min/job and factual errors (invented degree/years requirement,
      resume skills called missing). Scored GitLab CSE 40 instead of ~64. Design changed:
- [x] **Hybrid analysis**: Python extracts requirements and scores them; Qwen only writes
      the summary, responsibilities and links. Evidence per requirement stored in `analysis_evidence`
      (status MATCHED / PARTIAL / MISSING / NOT_SPECIFIED, evidence from both sides, source, confidence)
- [x] Configurable weights/credit/degree-equivalence in `config.yaml`; skills taxonomy in `config/skills.yaml`
- [x] Grounding check on model text; model cannot affect score (tested with a hostile answer)
- [x] GitLab regression suite (all 5 original errors) + 8 more defects found by auditing all 16 real
      postings, each fixed with a regression test (Notion years, Zeta "3+ ... at least 1+", HighRadius
      degree alternatives, Celonis programme blurb, resume category labels, BI vs BA skill groups,
      Elastic benefits heading, inline headings)
- [x] Python-only scores for all 16 real jobs (32–94; ~3 s total)
- [x] 370 offline tests passing
- [ ] Qwen text for all jobs. Measured: >10 min/job with 0.24 GB RAM free (memory-starved laptop)

## Phase 4 – Gmail (OAuth, HTML template, daily email) (code complete 2026-11-27)
- [x] Settings: `AUTHORISED_EMAIL` (only recipient), `gmail:` (client file, token store, scopes), `email:`,
      `shortlist.min_score`
- [x] OAuth installed-app flow (`gmail-auth`); least privilege (`gmail.send` only)
- [x] Refresh token only, stored in Windows Credential Manager (keyring); file store as fallback
- [x] Gmail client with error mapping (auth / rejected / temporary) and retries
- [x] Module D shortlist: verified score ≥ min, never-emailed, best score then newest, ≤ 3, never padded
- [x] HTML + plain-text digest template: all spec fields, JOB-IDs, command instructions, escaping,
      http(s)-only links; fallback summary quotes the role section, not the company blurb
- [x] Delivery records: `email_messages` (status, Gmail message + thread id), jobs SHORTLISTED → EMAILED,
      failure → FAILED + jobs eligible again; `shortlisted_at` / `emailed_at`
- [x] CLI: `gmail-auth`, `gmail-check`, `send-test-email`, `send-daily-digest [--dry-run]`; `check-config` additions
- [x] 407 offline tests passing (Gmail/keyring/refresh faked)
- [x] Real-data dry run: 3 of 16 jobs qualify (Celonis 94, Datadog 88, Zscaler 85); nothing changed
- [x] Google Cloud OAuth set up by the user; `gmail-check` OK
- [x] Live: test email delivered; first real digest delivered (JOB-001, JOB-002, JOB-012 → EMAILED);
      follow-up dry run confirms they are not sent again
## Phase 5 – Email command processing (code complete 2026-11-27)
- [x] `gmail.readonly` scope added (no modify/delete); stored token without it is rejected → re-run `gmail-auth`
- [x] Narrow inbox query: from AUTHORISED_EMAIL, to me, last 7 days; skips the app's own emails
- [x] Sender verification: address match AND (Gmail SENT label OR DMARC pass); unauthorised = logged, no reply
- [x] Quote stripping (Gmail/Outlook/`>`/signatures/our footer): quoted example commands never run
      (mutation-tested: disabling it fails 3 service tests)
- [x] Parser: strict commands + clear sentences executed; negations/questions/mixed/no-ID → clarification only
- [x] Suggestions: deterministic, or local model (grounded: can't introduce job IDs); never executed
- [x] Executor: validates job exists/active, duplicate protection (status + unique DB constraint),
      APPLY queues `application_requests` (job → APPLICATION_REQUESTED), DETAILS/REQUIREMENTS from stored evidence
- [x] Replies in the same Gmail thread (threadId + In-Reply-To/References); failed replies retried, actions not redone
- [x] Audit log: `inbound_messages`, `command_actions`; CLI `process-replies [--dry-run]`, `show-commands`
- [x] 476 offline tests passing
- [x] User re-ran `gmail-auth`; `gmail-check` shows gmail.readonly + gmail.send
- [x] Live: reply "DETAILS JOB-002 / Should I apply for JOB-012?" → details sent, question held for
      confirmation, quoted digest ignored, reply threaded; re-run processed nothing twice
- [x] Live: reply "APPLY JOB-012" → application request queued (JOB-012 → APPLICATION_REQUESTED), confirmation sent
## Phase 6a – Browser automation: prepare + review, no submission (2026-11-27)
- [x] Playwright 1.65 + Chromium 159; ~1 GB RAM free, so never run alongside the loaded Qwen model
- [x] Field detection (labels via aria/label/legend/id; honeypots and invisible proxies skipped;
      hidden-step file inputs ignored; stale tags cleared per scan)
- [x] Classifier: PROFILE / ANSWERS / CONSENT / EEO / UNKNOWN; planner with sources; option matching
      by whole words and numeric ranges, never a guess between several options
- [x] Answer sources: profile, resume file, `data/private/answers.yaml` (+ `custom_answers`);
      YAML Yes/No booleans kept as words
- [x] Safety: submit-like buttons refused in code (tested); only "Next/Continue" clicked; posting "Apply"
      LINKS followed, never "Apply" BUTTONS (one-click apply); visible CAPTCHA/login/bot wall = stop;
      invisible reCAPTCHA noted; consent boxes held for approval
- [x] 10 local demo forms (single/multi-page, combobox, CAPTCHA, invisible CAPTCHA, login, submit trap,
      one-click, posting link, Greenhouse structures)
- [x] `applications` table; jobs → AWAITING_APPROVAL / IN_PROGRESS / MANUAL_ACTION_REQUIRED / FAILED;
      review email with field table, sources, needs-input, declarations, screenshots
- [x] CLI: `try-form URL` (no records), `prepare-applications [--job] [--headed] [--no-email]`
- [x] Real Zscaler (JOB-012) preview exposed 6 issues, all fixed with regression tests (resume behind
      "Attach", "India" vs "British Indian Ocean Territory", react-select proxy inputs, visa = sponsorship,
      "I Agree" without its question, Sex as EEO) + reported submit button + custom answers
- [x] Real run JOB-012: 8 filled (resume upload verified in screenshot), 9 need your answers,
      3 declarations held, stopped before "Submit application"; review email sent
- [x] 556 offline tests passing
- [ ] (!) Fill data/private/answers.yaml for the 9 Zscaler questions, then re-run prepare-applications

## Phase 6b – Approval and verified submission (complete 2026-11-27)
- [x] `APPROVE JOB-xxx` (exact command only; sentences get a "reply with exactly" suggestion); latest attempt,
      AWAITING_APPROVAL, approval must arrive after the review email
- [x] `submit-approved [--dry-run]`: re-fill, compare with the approved snapshot (values, fields, declarations,
      button), tick only approved declarations, browser validity check, click the approved button once
- [x] Evidence must be NEW after the click; CONFIRMED → APPLIED (+text, reference, screenshot); UNVERIFIED is never
      APPLIED nor resubmitted; CHANGED → re-queued for a fresh review; FAILED before click retried ≤3
- [x] Result email (Module I); master switch `applications.submission_enabled`
- [x] 6 more demo forms; mutation-tested (new-evidence rule, snapshot comparison); 586 tests passing
- [x] Combobox with no matching option now lists the real choices in the review email
- [x] Live: JOB-012 (Zscaler) prepared → AWAITING_APPROVAL → `APPROVE JOB-012` → dry run clean → submitted once.
      Result UNVERIFIED (correctly not APPLIED): the page was judged while the button was still spinning.
- [x] Fix: after the click, wait (≤ `submit_wait_seconds`, 60) until the site responds; slow_submit demo form +
      mutation check. JOB-012 stays UNVERIFIED (never resubmitted); user checks the inbox / applies manually.

## Phase 7 – Application tracking + confirmation emails (complete 2026-11-27)
- [x] Audit trail `job_events`: every job/application status change (from, to, when, actor, reason), via a
      Session `after_flush` hook (can't be forgotten; same transaction); migration backfills a baseline row
- [x] Module H fields gathered by `job_history` (discovered, shortlisted, requested, submitted, status,
      confirmation, reference, last error)
- [x] `monitor-applications` (scheduled): employer confirmation emails for UNVERIFIED applications (strict
      matching: after submission, company/ATS domain, DKIM/DMARC pass, names company, says received)
- [x] Error recovery: SUBMITTING status before the browser runs (crash = never a duplicate) → stale ones become
      UNVERIFIED; stuck preparations re-queued; crashed task runs closed; failed review/result emails kept in an
      outbox and retried
- [x] Module I emails also when the employer's email is the evidence; real Gmail errors are recorded
- [x] `show-history JOB-xxx`, `record-manual-application JOB-xxx --evidence "…"`, email command `STATUS JOB-xxx`
- [x] Dashboard **Applications** page (list + filters, detail with tracking, attempts, screenshots, timeline);
      read-only. Approve/start/stop buttons come with the Phase 8 manual controls
- [x] 617 tests passing; migration checked up/down/up on a copy of the real DB
- [x] Live: monitor ran against the real inbox; no Zscaler confirmation yet, so JOB-012 stays UNVERIFIED
## Phase 8 – Dashboard completion + Task Scheduler + end-to-end tests (complete 2026-11-27)
- [x] Overview: pipeline counts, "Needs you", schedule status, Run now / Stop for every scheduled command
- [x] Manual execution controls: `TaskRunner` child processes (same CLI path as the scheduler), allow-list,
      one browser/AI task at a time (also vs scheduled runs), PID + start-time check, safe Stop with recovery
- [x] Approve on the dashboard (shared rules with email; must be the attempt shown; confirm box) and
      "approve and submit now"; Prepare now
- [x] Edit job preferences (rewrites only the preferences block of profile.yaml, backup, import)
- [x] Configuration page (setup checks shared with `check-config`; secrets only set/missing) and Logs page
      (task runs + detail with redacted traces, email-command audit, app.log tail); Shortlisted filter on Jobs
- [x] `run-daily`, `run-replies` (steps continue after a failure; non-zero exit for Task Scheduler)
- [x] `schedule-tasks --install/--uninstall/--run/--show-xml` (Task Scheduler XML via schtasks; windowless)
- [x] End-to-end test of the full journey; 638 tests passing
- [x] Live: every page rendered with real data; windowless run recorded; `run-daily --dry-run` against all
      59 real boards (9167 postings, 17 matching) with the email preview
- [x] Scheduled tasks installed by the user; verified live: `email-commands` (21:31) picked up a real
      `APPLY JOB-005` reply on its own, queued it and prepared the GitLab form (NEEDS_INPUT, review emailed);
      `monitor` succeeded; `daily-search` next at 09:00 IST
- [x] Fixes from that live run: Yes/No questions mentioning the current/previous employer were classified as
      the company field (now only short labels are); a new attempt's first audit entry lost its reason (autoflush)
- [x] 640 tests passing

## After Phase 8 – live fixes and emailed security codes (2026-11-27)
- [x] GitLab (JOB-005) answers added at the user's direction; city disambiguated by the full profile location
      (only a fuller form of the same city); country = last part of the location
- [x] Emailed security codes (Greenhouse): read from the inbox and entered, with the user's explicit permission;
      strict email checks; BLOCKED ("not submitted") when no code arrives; visual CAPTCHAs/logins still stop
- [x] JOB-005: the first click stopped at the code prompt; the user then applied on GitLab's site themselves
      and recorded it (`record-manual-application`), so it stays APPLIED and is not resubmitted
- [x] 656 tests passing

## Naukri job-alert emails (2026-11-27)
- [x] `import-naukri-alerts [--days N] [--dry-run]`, also a step of `run-daily`; parser built from the real alert
      layouts in the user's inbox (5 variants, 40 jobs parsed; samples kept private in data/private)
- [x] Only authenticated @naukri.com emails; tracking parameters stripped; same discovery rules and dedup;
      never closed by absence; switches to the company's own board when found there
- [x] APPLY on a Naukri job replies with the link (no automation on Naukri); daily email marks these jobs
- [x] Live: last 3 days 0 alerts; last 90 days 23 alert emails, 44 jobs, 1 matching (the alerts are for older
      searches); 666 tests passing
- [ ] (!) User: create Naukri job alerts for the current target roles, sent to this Gmail address

## Near-real-time email commands (2026-11-28)
- [x] `watch-replies [--once]` + always-on `email-watch` task (starts at sign-in, no time limit, restarted on
      failure): checks Gmail every `commands.watch_every_seconds` (20) and starts `email-commands` at once
- [x] Command handling unchanged: the watcher shares `known_message_ids()` with the reply processor and only
      triggers the existing run; one run per reply; waits while a reply run is going; backs off on errors
- [x] 15-minute schedule kept as a safety net; switch off with `schedule.instant_replies: false`
- [x] Live `watch-replies --once` against Gmail: connected, no unhandled replies; 673 tests passing
- [x] Installed by the user; email-watch task running

## Dashboard redesign (2026-11-28)
- [x] New design system in `app/static/css/app.css` over the vendored Bootstrap: pine/mist palette, marigold only
      for "needs you", Bahnschrift (headings, job ids, score numerals) + Segoe UI Variable, both built into Windows
      (no font downloads; CSP stays `default-src 'self'`, no inline styles)
- [x] Sidebar layout (top bar on phones); overview pipeline as connected steps; jobs as a card grid led by the score;
      score gauge on the job page; status chips (`_ui.html` macros); vertical timelines; restyled forms and logs
- [x] Same routes, forms, CSRF and wording the safety rules depend on; 673 tests passing; checked with screenshots of
      real data at 1440 px and 390 px (no console errors)

## Live activity logs (2026-11-29)
- [x] Logs page rebuilt: a "Now" panel (running step or "Idle, waiting for Task Scheduler" with next run times,
      email watcher heartbeat, daily digest sent/next due) refreshing every 5 s, and tabs for Activity (grouped by
      run, with who started it), Email checks, Errors and Raw log
- [x] New tables `activity_events` and `watcher_status`; `execution_logs` gains `group_id`, `origin`, `command`
      (migration c3ab0ceb9447)
- [x] Step start/finish/failure recorded by `record_execution`; every email sent/failed recorded by a flush hook;
      progress notes in discovery, analysis, emailed commands, preparation and submission; 30-day retention
- [x] Scheduled tasks pass `--origin scheduler`: **run `python -m app.cli schedule-tasks --install` once** after
      updating, so runs are labelled and the email watcher restarts with the heartbeat
- [x] Spec and plan: `docs/superpowers/specs/2026-11-29-live-activity-logs-design.md`,
      `docs/superpowers/plans/2026-11-29-live-activity-logs.md`

## Known issues / notes
- Discovery only sees companies listed in `config/companies.yaml`. Coverage grows by adding boards.
- Title matching is deliberately lenient (e.g. "Forward Deployed Engineer, Industry Solutions"
  matches Solutions Engineer). Phase 3 Claude scoring is the relevance filter.
- Greenhouse's list endpoint has no salary data; salary is filled only for Lever/Ashby when published.
- The project lives inside **OneDrive**, so `data/private/` (resume, DB, and OAuth
  tokens later) syncs to the cloud. Consider moving the project to e.g.
  `C:\dev\daily-job-hunter`, or excluding the folder from sync.
- `C:\Python315` is still broken and is the default for the `py` launcher.
  The project always uses `.venv\Scripts\python`, so it isn't affected.
