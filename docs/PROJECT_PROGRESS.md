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

## Phase 3 – Claude analysis
- [ ] Claude client service, structured JSON output, scoring rubric
- [ ] Resume text extraction (from the real PDF)
- [ ] Scoring-consistency tests

## Phase 4 – Gmail (OAuth, HTML template, daily email)
## Phase 5 – Email command processing
## Phase 6 – Playwright automation (demo forms first)
## Phase 7 – Application tracking + confirmation emails
## Phase 8 – Dashboard completion + Task Scheduler + end-to-end tests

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
