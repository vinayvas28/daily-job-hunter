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

## Phase 2 – Job discovery
- [ ] Source interface + Greenhouse, Lever, Ashby public board clients
- [ ] Curated company board list (config)
- [ ] Normalisation (title, location, experience, salary, dates)
- [ ] Canonical URL + company/title deduplication
- [ ] `jobs` table + migration
- [ ] `discover-jobs` CLI command
- [ ] Tested against real public endpoints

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
- The project lives inside **OneDrive**, so `data/private/` (resume, DB, and OAuth
  tokens later) syncs to the cloud. Consider moving the project to e.g.
  `C:\dev\daily-job-hunter`, or excluding the folder from sync.
- `C:\Python315` is still broken and is the default for the `py` launcher.
  The project always uses `.venv\Scripts\python`, so it isn't affected.
