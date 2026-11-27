# Daily Job Hunter

A personal AI job-search assistant. It finds new jobs that match your profile,
scores them with Claude, emails you the best three each morning, and prepares
applications that you approve before anything is submitted.

**Status:** Phase 1 (foundation and candidate profile) is complete. See
[docs/PROJECT_PROGRESS.md](docs/PROJECT_PROGRESS.md) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Requirements

- Windows 10/11
- Python 3.13 (the project uses its own virtual environment in `.venv`)

## First-time setup

Run these from the project folder in PowerShell:

```powershell
# 1. Virtual environment + dependencies
py -3.13 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt

# 2. Secrets (creates .env from .env.example)
.venv\Scripts\python -m app.cli generate-secret-key
.venv\Scripts\python -m app.cli set-dashboard-password

# 3. Your profile
copy config\profile.example.yaml data\private\profile.yaml   # skip if it exists
#    edit data\private\profile.yaml and put your resume at data\private\resume.pdf

# 4. Database + import
.venv\Scripts\python -m app.cli init-db
.venv\Scripts\python -m app.cli import-profile

# 5. Check everything
.venv\Scripts\python -m app.cli check-config
```

## Everyday commands

| Command | What it does |
|---|---|
| `.venv\Scripts\python run.py` | Start the dashboard at http://127.0.0.1:5000 |
| `.venv\Scripts\python run.py --debug` | Dashboard with auto-reload (development) |
| `.venv\Scripts\python -m app.cli import-profile` | Re-import after editing `profile.yaml` |
| `.venv\Scripts\python -m app.cli validate-profile` | Check `profile.yaml` without saving |
| `.venv\Scripts\python -m app.cli show-profile` | Summary of the stored profile |
| `.venv\Scripts\python -m app.cli check-config` | What's configured and what's missing |
| `.venv\Scripts\python -m pytest` | Run the test suite |

## Where things live

| Path | Contents | In Git? |
|---|---|---|
| `.env` | Secrets: session key, dashboard password hash, API keys later | **No** |
| `config.yaml` | Non-personal app settings | Yes |
| `data/private/` | Resume, profile, SQLite database, OAuth tokens | **No** |
| `logs/app.log` | Application log (emails and phones redacted) | **No** |

## Changing the database schema

After editing a model in `app/models/`:

```powershell
.venv\Scripts\alembic revision --autogenerate -m "describe the change"
# review the generated file in database\migrations\versions\
.venv\Scripts\python -m app.cli init-db
```

`tests/test_migrations.py` fails if models and migrations ever disagree.

## Security

- No secrets in source code; only a salted hash of the dashboard password is stored.
- The dashboard binds to `127.0.0.1`, requires login, uses CSRF protection
  and sets a strict Content-Security-Policy.
- Personal data and credentials are gitignored. `git check-ignore` was used to verify this.
- Logs redact email addresses, phone numbers and API keys.
