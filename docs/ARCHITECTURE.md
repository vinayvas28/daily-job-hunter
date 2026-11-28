# Architecture

## Guiding principles

1. **Scheduled work is CLI commands, not web requests.** Task Scheduler runs
   `python -m app.cli <command>`, a short process that exits with a status
   code. The Flask dashboard is optional for automation: it is only a viewer
   and controller.
2. **Business logic lives in `app/services/`, independent of Flask.** Routes
   and CLI commands are thin wrappers, so the same logic runs from either.
3. **Three kinds of configuration, three places:**

   | What | Where | Committed? |
   |---|---|---|
   | Secrets, machine settings | `.env` | No |
   | App behaviour (non-personal) | `config.yaml` | Yes |
   | Candidate personal data | `data/private/profile.yaml` | No |

4. **Fail closed.** No dashboard password means no login. A weak secret key
   in production means the app refuses to start. Invalid profile fields
   produce an error naming the field instead of being half-loaded.
5. **Untrusted content is data, never instructions.** This matters from
   Phase 3 on: job descriptions and web pages are passed to Claude as
   content to analyse, and nothing in them can trigger an action.

## Layout

```
app/
  __init__.py          Flask app factory (create_app)
  settings.py          Loads .env + config.yaml into a typed Settings object
  logging_setup.py     Rotating file logs with email/phone/API-key redaction
  db.py                SQLAlchemy engine, SQLite pragmas, session_scope()
  cli.py               All runnable commands (Task Scheduler entry points)
  models/              ORM tables
    profile.py         candidate_profiles, skills, education, work_experience,
                       projects, job_preferences, target_roles, preferred_locations
    execution_log.py   execution_logs + record_execution() context manager
  services/
    profile/           Module A: schema (pydantic), loader, repository
    (job_discovery/, ai_analysis/, email/, browser_automation/, applications/
     are added in their phases)
  routes/              Flask blueprints: auth, dashboard
  templates/, static/  Bootstrap 5.3.3 served locally (no CDN; strict CSP)
database/migrations/   Alembic migration scripts
config/                profile.example.yaml (template, fictional data)
data/private/          Resume, profile, SQLite DB, OAuth tokens (gitignored)
logs/                  app.log (gitignored)
tests/                 pytest suite
```

## Key decisions

| Decision | Why |
|---|---|
| Plain SQLAlchemy (not Flask-SQLAlchemy) | Scheduled CLI jobs need DB access without a Flask app context. |
| Alembic migrations | Schema changes in later phases become versioned, reviewable scripts instead of "delete the DB". `render_as_batch=True` works around SQLite's limited `ALTER TABLE`. |
| DB is the runtime source of truth; YAML is the import format | The YAML is easy to edit and review. The DB lets the dashboard and later modules query and update preferences. `import-profile` is idempotent. |
| Pydantic for profile/config validation | Precise error messages with field paths, and `extra="forbid"` catches typos. |
| waitress instead of the Flask dev server | The dev server isn't meant for long-running use, and waitress is a pure-Python production server that works on Windows (gunicorn doesn't). |
| Bootstrap vendored locally | No third-party CDN, so the CSP can be `default-src 'self'`. |
| Absolute DB path resolution | Task Scheduler starts in `C:\Windows\System32`, so relative paths would create a stray second database. |
| SQLite `foreign_keys=ON`, `busy_timeout` | SQLite doesn't enforce FKs by default, and the scheduler and dashboard may overlap. |
| Times stored in UTC | Displayed in `Asia/Kolkata` (config.yaml) to avoid DST and offset bugs. |

## Job discovery (Phase 2)

```
companies.yaml ─► sources/{greenhouse,lever,ashby}.py ─► JobPosting ─► evaluation.evaluate() ─► repository ─► jobs
                  (one HttpClient: timeouts, retries)    (one shape)   title → seniority →     dedup +
                                                                       location → age → exp    upsert
```

| File | Responsibility |
|---|---|
| `http.py` | All network rules in one place; `SourceError` / `BoardNotFound` |
| `sources/*.py` | Translate one platform's JSON into `JobPosting`; malformed jobs are counted, not fatal |
| `matching.py` | Token-set title matching; level words stripped from roles, kept in aliases |
| `location.py` | "Does it name a place other than India?" rather than a country denylist |
| `experience.py` | Years-of-experience extraction; smallest stated minimum wins (lenient) |
| `evaluation.py` | Pure rule chain, records the first failing rule as the skip reason |
| `dedup.py` / `repository.py` | Canonical URL, company+title key, upsert, closed-posting detection |
| `service.py` | Runs boards in sequence, isolates per-board failures, builds the report |

**Why lenient?** Wrongly dropping a good job is worse than keeping a weak one,
because Phase 3 Claude scoring filters for relevance. So hard exclusions are reserved for
clear signals (senior titles, other-country locations, stated experience > 3 years).

**Why not mark closed on failure?** A board that fails to load says nothing
about its jobs; deactivation only runs after a successful fetch.

## Naukri job alerts (after Phase 8)

```
Gmail (from:naukri.com newer_than:Nd) -> trusted_alert (domain + DKIM/DMARC) -> parse_alert (HTML)
  -> JobPosting(source="naukri") -> DiscoveryService.ingest -> evaluate() + upsert_posting()
```

- **Parsing** (`job_discovery/naukri_alerts.py`, stdlib `HTMLParser`): each job is the text after a
  `naukri.com/jd/job-listings-...-<min>-to-<max>-years-<id>` link, up to its "Apply" link. The fields
  are title, company, an optional rating (dropped), location, and salary. On internship cards the
  duration and stipend appear instead; then the location comes from the link (known Indian place names
  only). The posting date is the id's leading DDMMYY, used only if plausible.
- **Privacy:** stored URLs are `https://www.naukri.com/job-listings-...` without the query string; the
  `uid`/`xid` parameters identify the user.
- **`ingest`** applies the same rules and storage as boards, but never deactivates by absence, because an
  alert lists only a few jobs.
- **Dedup:** an active ATS job is never overwritten by a Naukri duplicate. A Naukri job that later appears
  on the company's ATS board, and hasn't entered the application pipeline, is re-pointed there.
- **No automation on Naukri:** APPLY replies with the link (INFO_SENT) and queues nothing. The preparer
  also skips `source == "naukri"` as a second safeguard.

## Job analysis (Phase 3): hybrid

The first version asked the local model (qwen2.5:3b) to score jobs. On the
first real job it invented a degree and an experience requirement the posting
didn't have, claimed resume skills were missing, and scored a strong match
40 instead of ~64. The analysis was therefore split by what each side is
reliable at:

```
posting ─► split into sections ─► requirements (skills / years / degree), each quoting the posting
resume  ─► same skills taxonomy ─► candidate facts, each quoting the resume line
           │
           ▼  Python: MATCHED / PARTIAL / MISSING / NOT_SPECIFIED + evidence + source + confidence
           ▼  Python: score with configurable weights; unstated criteria excluded (coverage reported)
           ▼  stored: job_analyses (+ score_breakdown) and analysis_evidence (one row per check)

Qwen (optional, after scoring): summary, responsibilities, resume<->job links
           ▼  grounding check: links/duties not traceable to resume/posting are dropped (and reported)
```

| File | Responsibility |
|---|---|
| `config/skills.yaml` | Skills taxonomy: names, groups (for PARTIAL), aliases. Used on both sides |
| `skills.py` | Whole-word, case-aware skill finder with exact offsets |
| `requirements.py` | Section detection (requirements / preferred / duties / ignored), skill, years and degree extraction |
| `facts.py` | Candidate facts from the resume (category labels excluded) and profile |
| `scoring.py` | Statuses, evidence items, weighted score, coverage, explanations. `SCORING_VERSION` |
| `schema.py` | The language model's output: summary / responsibilities / similarities only, no score fields |
| `grounding.py` | Drops model claims not traceable to the source text |
| `ollama_client.py` / `claude_client.py` | Providers for the descriptive part |
| `service.py` | Python analysis → optional model text → store analysis + evidence |

**Guarantees** (each has tests, several reproduced from real postings):
- A requirement exists only if the posting literally contains it; its evidence is a verbatim excerpt.
- Unstated experience/degree is NOT_SPECIFIED and excluded from the score, never MISSING.
- Company blurbs, benefits and legal sections are never read as requirements.
- The model has no score fields, runs after scoring, and its text is grounding-checked;
  a hostile model answer leaves score and evidence byte-identical (tested).
- If the model is down or times out, the verified score is still stored; the text is retried.

**Staleness:** each analysis stores a hash of the minimised resume, candidate
facts, scoring config, skills file, prompt and `SCORING_VERSION`, plus the
model id. Changing any of them makes `analyse-jobs` redo the job.

## Daily email (Phase 4)

```
select_shortlist (shortlist.py) ─► build_digest_job ─► render html+txt (compose.py, autoescaped)
   └─ --dry-run: preview files, stop
GmailClient.connect (auth errors stop here) ─► email_messages PENDING, jobs SHORTLISTED
   ─► Gmail send ─► SENT + message/thread id, jobs EMAILED   |   FAILED + error, jobs DISCOVERED
```

| File | Responsibility |
|---|---|
| `services/shortlist.py` | Module D: eligible jobs, ranking, honest counts (below threshold, not analysed) |
| `services/email/token_store.py` | Refresh token in Windows Credential Manager (or file) |
| `services/email/gmail.py` | OAuth flow, credentials, send, error mapping |
| `services/email/compose.py` | Jinja rendering (HTML autoescaped + text), MIME building |
| `services/email/digest.py` | Orchestration and delivery records |
| `templates/email/daily_digest.{html,txt}` | Inline-styled email (email clients ignore `<style>`) |

**Why record PENDING before sending?** If the process dies mid-send, the row
shows it; nothing silently disappears. **Why connect before recording?** An
expired token shouldn't leave a FAILED email and touched jobs behind.
**Why send-only scope?** Phase 4 doesn't need to read mail; Phase 5 will ask.

## Email commands (Phase 5)

```
GmailInbox.list_candidates ("from:<you> to:me newer_than:7d")
  └─ skip known ids / X-Daily-Job-Hunter ─► verify_sender ─► strip_quoted ─► parse
       strict / clear sentence ─► CommandExecutor (validate vs DB, act)      ┐ committed
       unclear ─► suggest (deterministic or grounded model) ─► clarification ┘ before reply
  └─ reply in thread ─► PROCESSED | REPLY_FAILED (reply retried next run; actions never redone)
```

| File | Responsibility |
|---|---|
| `services/commands/inbox.py` | Gmail listing/fetching, MIME text extraction, sender verification |
| `services/commands/parsing.py` | Quote stripping, strict/sentence/unclear classification |
| `services/commands/suggest.py` | "Did you mean" suggestions (never executed; model output grounded) |
| `services/commands/executor.py` | Validation against the DB, APPLY queueing, DETAILS/REQUIREMENTS data |
| `services/commands/service.py` | Orchestration, audit rows, threaded replies, retries |

**Threat model:** anyone can email you, and email headers are forgeable, so
trust needs the address *and* Gmail-verified authenticity. Job postings and
model output are untrusted, so they're escaped in replies and can't create
commands. Email can't change your profile at all.

## Browser automation (Phase 6a)

```
ApplicationRequest (queued by APPLY) ─► ApplicationPreparer ─► ApplicationBrowser.prepare(url, AnswerBook)
   goto ─► find_blocker ─► detect_fields ─► plan_fields ─► fill / select / upload ─► read back ─► screenshot
   ─► Next/Continue only (click_navigation refuses submit-like) ─► stop at Submit
   ─► Application row + job status ─► review email (fields, sources, needs input, declarations, screenshots)
```

| File | Responsibility |
|---|---|
| `answers.py` | AnswerBook: profile facts, resume, answers.yaml (+custom answers); nothing else |
| `classify.py` | Label → (key, category); consent/EEO checked before name-like rules |
| `detect.py` | In-page JS: controls, labels, required, options; skips honeypots/proxies |
| `planner.py` | Per-field action + value + source + reason; strict option matching |
| `blockers.py` | Visible CAPTCHA, password login, bot walls; invisible reCAPTCHA noted |
| `browser.py` | Playwright session, navigation guard, combobox handling, read-back |
| `service.py` | Queue selection (incl. retry after answers change), records, review email |

**Why stop before Submit even when everything is filled?** The spec requires your
explicit approval.

## Approval and submission (Phase 6b)

```
APPROVE JOB-xxx (exact command) ─► executor: latest attempt AWAITING_APPROVAL, reply after its review ─► APPROVED
submit-approved ─► ApplicationBrowser.submit(url, book, ApprovedForm)
   re-fill (approved declarations ticked) ─► compare_with_approved ─► differences? CHANGED (no click)
   ─► form.checkValidity ─► click_submit(approved label only, once) ─► _judge:
        visible CAPTCHA → BLOCKED | error elements → REJECTED | NEW confirmation text/URL → CONFIRMED | else UNVERIFIED
ApplicationSubmitter ─► Application + Job + Request status ─► result email (Module I)
```

| Outcome | Clicked? | Records | Retried? |
|---|---|---|---|
| CONFIRMED | yes | APPLIED, request COMPLETED, confirmation text/number | no |
| UNVERIFIED | yes | UNVERIFIED, job MANUAL_ACTION_REQUIRED | **never** (duplicate risk) |
| REJECTED | yes | FAILED with the page's errors | no |
| BLOCKED | maybe | MANUAL_ACTION_REQUIRED | no |
| CHANGED | no | SUPERSEDED, job re-queued for a new review | via new review |
| FAILED | no | stays APPROVED | up to `max_submit_attempts` |

**Why wait after the click?** Real sites show a spinner while sending. The page is judged only once it
navigated, showed a new confirmation/error, or the button is back to normal (≤ `submit_wait_seconds`).

**Why must evidence be new?** Postings often say "Thank you for your interest"
before anyone applies; counting it would mark jobs APPLIED without proof.

## Tracking, monitoring and recovery (Phase 7)

**Audit trail.** `job_events` gets one row per status change of a job or application (from, to,
when, actor, reason). It is written by an `after_flush` hook on the SQLAlchemy Session, not by
calls scattered through the code, so no change can be missed, and the row commits or rolls back
with the change itself. The actor is the running task (`record_execution` sets a context
variable); the reason comes from `set_status(obj, status, reason)`.

**Crash safety for submission.** The submitter commits `SUBMITTING` *before* the browser starts.
Only `APPROVED` applications are ever picked up, so a process that dies mid-submission can't cause
a second submission. The monitor turns a stale `SUBMITTING` into `UNVERIFIED`.

**Employer confirmations** (`tracking/monitor.py: match_confirmation`) need all of the following:
received after `submitted_at`, sender on the company's domain or a known applicant-tracking system,
DKIM/DMARC pass, the company is named, a "received your application" phrase, and the job title
when several applications at that company are waiting. The Gmail query is narrow:
`"<company>" after:<submitted epoch> -from:me`.

**Outbox.** Review and result emails go through `outbox_sender`: on a Gmail error the MIME message
is saved and retried by `monitor-applications` (up to `outbox_max_attempts`). The digest and reply
emails don't use it, because they already retry without duplicates.

| Recovery case | Detected by | Action |
|---|---|---|
| Task run still RUNNING after 6 h | execution_logs | marked FAILED |
| SUBMITTING with no change for 2 h | last job_event | UNVERIFIED, job MANUAL_ACTION_REQUIRED, never retried |
| Job IN_PROGRESS, no attempt waiting for input, no change for 2 h | last job_event | back to APPLICATION_REQUESTED |
| Notification email failed | outbox file | resent; given up after 5 tries |

## Dashboard, controls and scheduling (Phase 8)

```
Task Scheduler (as you, signed in)          Dashboard (waitress, 127.0.0.1, login + CSRF)
  daily-search   -> pythonw -m app.cli run-daily            Run now / Stop -> TaskRunner -> same CLI command
  email-commands -> pythonw -m app.cli run-replies                             (child process, own log)
  monitor        -> pythonw -m app.cli monitor-applications  Approve -> approval.approve(via="dashboard")
                         |                                     Preferences -> profile.yaml block -> import
                         v
              execution_logs + job_events (one history for scheduled, dashboard and terminal runs)
```

- **One code path.** The dashboard never runs business logic in the web server. It starts the same CLI
  command the scheduler runs, as a child process (`app/services/task_runner.py`). Runs keep going if the
  page is closed, and Stop ends the whole process tree, including Chromium.
- **Allow-list and guards.** Only the commands in `TASKS` can be started (POST + CSRF). A browser or
  local-AI task is refused while another runs: in-app, or seen as RUNNING in `execution_logs` from a
  scheduled run. A PID is trusted only with its recorded process start time.
- **Stopping safely.** The stopped run's log row is closed as "stopped by you". Then
  `ApplicationMonitor.recover_now()` re-queues an interrupted preparation and marks an interrupted
  submission UNVERIFIED, which is never retried.
- **Approval is shared.** `services/applications/approval.py` holds the rules for both channels.
  Email requires that the review email was delivered and the reply came after it. The dashboard
  requires the attempt id you were shown, so a newer attempt can't be approved unseen. Neither submits
  directly: submission always re-fills and compares first.
- **Preferences.** Only the `preferences:` block of `profile.yaml` is rewritten. The whole file is
  validated first, a `.bak` is kept, the file is re-read (and restored on any problem), then imported.
- **Scheduling via XML** (`services/scheduler.py`): InteractiveToken (no stored password; Credential
  Manager reachable), StartWhenAvailable (catch up after sleep), IgnoreNew (no overlap), a time limit,
  and pythonw.exe (no console window). The first daily start is the next 09:00, so installing in the
  evening doesn't trigger a "missed" run.
- **End-to-end test** (`tests/test_end_to_end.py`): fixture job boards -> discovery -> scoring -> digest
  -> APPLY reply -> real Chromium on a local demo form -> review -> APPROVE reply -> verified submission
  -> result email -> monitoring -> the full audit trail. Only Gmail and the job boards are faked.

## Near-real-time email commands (after Phase 8)

```
email-watch task (at sign-in, always on) -> watch-replies -> every 20 s:
  GmailInbox.list_candidates (same query) - known_message_ids() (same check as ReplyProcessor)
  new id and no reply run going? -> schtasks /Run email-commands (IgnoreNew) -> run-replies, unchanged
```

- **Trigger, don't process.** The watcher never parses or executes commands, so there is one code path
  for verification, actions, audit and replies.
- **No duplicates.** Each id triggers at most one watcher run. An email that a run never records (for
  example one of the app's own emails) is left to the 15-minute run. "Busy" means a RUNNING
  `process_replies` / `prepare_applications` / `submit_approved` log row, or the task's status shows
  Running. In that case it just checks again on the next poll.
- **Resilient.** Any error drops the connection and backs off (20 s, doubling, up to 5 min). Task
  Scheduler restarts a crashed watcher within a minute; `--install` ends and restarts it so new
  settings apply.
- **Why polling over Gmail push (`users.watch`):** push needs a Pub/Sub topic plus a public endpoint or a
  pull subscriber, which means new Google Cloud setup. One `messages.list` call every 20 s costs about
  20k quota units a day, far within Gmail's limits. If the task isn't installed, `watch-replies` runs
  `run-replies` itself and waits for it.

## Emailed security codes (after Phase 8)

Greenhouse may answer the submit click with "a verification code was sent to <you>; enter the 8-character
code", and the application isn't received until the code is entered. The user explicitly authorised
entering these codes (27 Nov 2026); the earlier rule "never get past human checks" still applies to visual
CAPTCHAs and logins.

`ApplicationBrowser.submit(code_provider=...)` handles it as follows:
1. Only a prompt that appears **after** the click counts. `_wait_for_response` stops waiting as soon as it
   appears, because the button stays disabled until the code is in.
2. `SecurityCodeReader` (`tracking/security_codes.py`) polls Gmail with
   `("security code" OR "verification code") after:<click - 30 s> -from:me`.
3. `extract_code` accepts the newest email only if all of these hold:
   - it is newer than the click;
   - the sender is an applicant-tracking system or company domain;
   - DKIM/DMARC pass;
   - it names the company;
   - a 6-10 character token with a digit follows "security/verification code".
4. The code goes into the inputs next to the "Security code" label (one field, or one box per character)
   and must read back exactly.
5. The same approved button is clicked once more (`click_submit` guard), and `_judge` requires a new
   confirmation as always.

If there's no code email, or the feature is off, the result is BLOCKED ("not submitted"), so the job is
left to the user and never marked APPLIED.

## Data model (Phase 1)

```
candidate_profiles 1─* skills
                   1─* education
                   1─* work_experience
                   1─* projects
                   1─1 job_preferences 1─* target_roles (primary|secondary, ranked)
                                       1─* preferred_locations (ranked)
execution_logs  (task_name, status RUNNING/SUCCESS/FAILED, timings, redacted error)
```

Later phases add: `jobs`, `job_analyses`, `email_messages`,
`application_requests`, `applications`, `audit_log`.
