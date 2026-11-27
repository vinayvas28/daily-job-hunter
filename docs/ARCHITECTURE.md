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
