# Daily Job Hunter

A personal AI job-search assistant. It finds new jobs that match your profile,
scores them with Claude, emails you the best three each morning, and prepares
applications that you approve before anything is submitted.

**Status:** All 8 phases are complete: profile, discovery, hybrid analysis, the daily email, reply
commands, preparing, approving and submitting applications, tracking, the dashboard with manual
controls, and Windows Task Scheduler. See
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
| `.venv\Scripts\python -m app.cli run-daily [--dry-run]` | The 09:00 job: discover, score, email |
| `.venv\Scripts\python -m app.cli run-replies [--dry-run]` | Act on emailed commands; prepare; submit approved |
| `.venv\Scripts\python -m app.cli schedule-tasks` | Task Scheduler status (`--install`, `--uninstall`, `--run NAME`) |
| `.venv\Scripts\python -m app.cli discover-jobs` | Search all boards and store matching jobs |
| `.venv\Scripts\python -m app.cli discover-jobs --dry-run` | Same, but save nothing (try config changes) |
| `.venv\Scripts\python -m app.cli discover-jobs --company gitlab` | Search one board |
| `.venv\Scripts\python -m app.cli list-jobs` | Stored jobs, newest first |
| `.venv\Scripts\python -m pytest` | Run the offline test suite |
| `.venv\Scripts\python -m pytest -m live` | Run live tests against the real job-board APIs |

## Job discovery

Jobs come only from **public, documented job-board APIs** (Greenhouse, Lever,
Ashby) for the companies in `config/companies.yaml`. No LinkedIn/Indeed
scraping. A posting is stored when its title matches one of your target roles
(plus aliases in `config.yaml`), it isn't senior, it's in India or remote with
possible India eligibility, it's under `max_posting_age_days` old, and it doesn't
require more than `hard_max_experience_years`. Uncertain cases are kept, because Claude
scores relevance in Phase 3.

To add a company: find its board token in its careers URL
(`job-boards.greenhouse.io/<token>`, `jobs.lever.co/<token>`,
`jobs.ashbyhq.com/<token>`), add it to `config/companies.yaml`, then run
`discover-jobs --company <token> --dry-run`.

### Jobs from your Naukri job alerts

Naukri has no public job feed, and its site doesn't allow automated access, so the assistant never
visits or scrapes Naukri.com. It reads the **job-alert emails Naukri already sends you**. Each listed
job goes through the same rules as any other (title, seniority, location, age, experience), gets a
verified score, and can appear in the daily email, marked "From your Naukri alert".

- **Applying stays with you, on Naukri,** because it needs your login. Replying `APPLY JOB-0xx` to a
  Naukri job sends you its Naukri link.
- **Only authenticated alerts count.** An email is used only if Gmail confirms it came from naukri.com,
  so a fake "alert" can't add jobs.
- **Links are cleaned.** The tracking parameters that identify you are removed.
- **Only the alert's summary is known** (title, company, location, salary, experience range), so these
  jobs are scored on less detail.
- **A switch to the company's own board.** If the same role later appears on the company's own job
  board, the job moves to that fuller version, which the assistant can prepare for you.

Set up alerts for your target roles on Naukri (Naukri > Job alerts), sent to this Gmail address. Then:

```powershell
.venv\Scripts\python -m app.cli import-naukri-alerts --dry-run     # what the last 3 days of alerts contain
.venv\Scripts\python -m app.cli import-naukri-alerts               # store matching jobs (run-daily does this at 09:00)
```

Switch it off with `naukri_alerts.enabled: false` in `config.yaml`.

## Job analysis (hybrid: Python scores, local AI describes)

**Python decides every fact and the score.** It finds each requirement in the
posting (quoting it), checks it against your resume (quoting the line), marks it
MATCHED / PARTIAL / MISSING / NOT_SPECIFIED and computes a weighted score.
Criteria the posting doesn't state are never counted against you. See why any job
got its score with `show-analysis JOB-007` or on the job's dashboard page.

A **free local model (Qwen 2.5 3B via [Ollama](https://ollama.com))** then
writes a short summary, the main responsibilities and links between your
experience and the job. It cannot change the score, and any link it can't trace
to your resume and the posting is discarded. Nothing leaves your machine.

Tune scoring in `config.yaml` (`analysis.scoring`: weights, partial credit,
degree equivalences) and the skills list in `config/skills.yaml`.

One-time setup (in PowerShell):

```powershell
winget install --id Ollama.Ollama      # or download the installer from ollama.com
ollama pull qwen2.5:3b                 # ~1.9 GB download; sized for 8 GB RAM, CPU only
.venv\Scripts\python -m app.cli check-config   # should show Ollama + model as OK
```

Then:

| Command | What it does |
|---|---|
| `.venv\Scripts\python -m app.cli analyse-jobs` | Score new jobs + local AI text |
| `.venv\Scripts\python -m app.cli analyse-jobs --no-llm` | Verified scores only (seconds, no AI) |
| `.venv\Scripts\python -m app.cli analyse-jobs --dry-run` | List what would be analysed |
| `.venv\Scripts\python -m app.cli show-analysis JOB-007` | Score breakdown + every piece of evidence |
| `.venv\Scripts\python -m app.cli check-consistency --job JOB-007 --sampled` | Score must be identical; shows text variation |

Speed: Python scoring takes seconds for all jobs. The local model's text part
is slow on this laptop (minutes per job, worse when RAM is short: close other
apps). If it times out or Ollama isn't running, the job keeps its verified
score and the text is retried on the next run.

## Daily email (Gmail)

Each run picks up to 3 new jobs with a verified score ≥ `shortlist.min_score`
(fewer if fewer qualify; never padded), emails them to `AUTHORISED_EMAIL`, and
marks them EMAILED so they're never sent twice. A failed send leaves the jobs
eligible for the next run and records the error.

### One-time Gmail setup (about 10 minutes)

1. Open <https://console.cloud.google.com/>, create a project (e.g. *daily-job-hunter*).
2. **APIs & Services → Library →** search **Gmail API** → **Enable**.
3. **Google Auth Platform** (formerly *OAuth consent screen*) → **Get started**:
   app name *Daily Job Hunter*, your email as support email, audience **External**.
4. **Audience → Test users → Add users →** your Gmail address.
   *Testing* mode tokens expire after **7 days** (you'd re-run `gmail-auth` weekly).
   To avoid that, click **Publish app** (In production). Google then shows an
   "unverified app" warning when you sign in: choose *Advanced → Go to Daily Job Hunter*.
   That's expected for a personal app.
5. **Clients → Create client →** type **Desktop app** → **Create → Download JSON**.
   Save it as `data\private\gmail_client_secret.json` (gitignored).
6. In `.env` set `AUTHORISED_EMAIL=your.address@gmail.com`.
7. Then:

```powershell
.venv\Scripts\python -m app.cli gmail-auth              # browser opens: sign in, allow "send email"
.venv\Scripts\python -m app.cli send-test-email         # check your inbox
.venv\Scripts\python -m app.cli send-daily-digest --dry-run   # preview in data\private\email_previews
.venv\Scripts\python -m app.cli send-daily-digest       # the real thing
```

The app asks only for permission to **send** email (Phase 5 will add read access
for reply commands). The refresh token is stored in **Windows Credential
Manager** (entry `daily-job-hunter`), not in a file. To revoke access: delete
that entry and remove the app at <https://myaccount.google.com/permissions>.

## Reply commands

Reply to a digest (or email yourself) with one command per line:

| Command | What happens |
|---|---|
| `APPLY JOB-001` / `APPLY JOB-001, JOB-003` | Queues an application request (nothing is submitted without your approval) |
| `DETAILS JOB-002` | Replies with the job's verified analysis |
| `SHOW REQUIREMENTS JOB-001` | Replies with every requirement, its status and the evidence |
| `STATUS JOB-012` | Replies with where the application stands: dates, attempts, evidence, recent changes |
| `APPROVE JOB-012` | Submits a prepared application you've reviewed (exact command only) |
| `UPDATE PROFILE` | Replies with how to update your profile (never changed by email) |
| `HELP` | Lists the commands |

Clear sentences work too ("Please apply for JOB-001 and JOB-003."). Anything
ambiguous ("Don't apply to JOB-001", "Should I apply for JOB-002?") is **not
acted on**: you get a reply asking you to confirm with an exact command. Quoted
text from earlier emails is ignored. Only messages from `AUTHORISED_EMAIL`
that Gmail can authenticate are accepted; others are logged and ignored.

```powershell
.venv\Scripts\python -m app.cli process-replies --dry-run   # what would happen; changes nothing
.venv\Scripts\python -m app.cli process-replies             # act and reply (Task Scheduler runs this)
.venv\Scripts\python -m app.cli show-commands               # audit log
```

Reading replies needs read-only Gmail access: after upgrading to Phase 5, run
`gmail-auth` once more and approve the extra permission.

## Preparing applications (browser assistant)

After `APPLY JOB-xxx`, the assistant opens the application form in its own
Chromium, fills what it can, and **stops before the submit button**. You get a
review email listing every field, its value and where that value came from,
plus screenshots. Phase 6a never submits.

Every value comes from one of three places:

| Source | Examples |
|---|---|
| your profile (`profile.yaml`, matching your resume) | name, email, phone, city, LinkedIn, degree, school, years of experience |
| your resume file | the uploaded CV |
| **your answers file** `data/private/answers.yaml` | salary, notice period, work authorisation, sponsorship, plus `custom_answers` for anything else |

Anything else is **never guessed**: if a form requires it, you're asked. Voluntary
demographic questions are left blank unless you answer them. Consent and
declaration boxes are never ticked while preparing. CAPTCHAs, logins and bot
checks stop the assistant, and you get the link to apply yourself.

```powershell
copy config\answers.example.yaml data\private\answers.yaml          # then fill in what you're happy to state
.venv\Scripts\python -m playwright install chromium                  # one-time browser download (~150 MB)
.venv\Scripts\python -m app.cli try-form tests\fixtures\forms\single_page.html --headed   # watch it on a demo form
.venv\Scripts\python -m app.cli prepare-applications                 # prepare queued APPLY requests + email review
```

Tip: write `Yes`/`No` as you like; they reach forms as "Yes"/"No". If you
update `answers.yaml`, applications waiting for input are prepared again
automatically on the next run.

### Approving and submitting

When a review email says the form is ready, reply with exactly
`APPROVE JOB-012` (sentences like "I approve" are not accepted for this one).
Then:

```powershell
.venv\Scripts\python -m app.cli process-replies               # records your approval
.venv\Scripts\python -m app.cli submit-approved --dry-run     # re-fills and checks; does NOT click submit
.venv\Scripts\python -m app.cli submit-approved               # submits, verifies, emails you the result
```

Before submitting, the form is filled again and compared with the review you
approved. If anything differs, nothing is submitted and you get a new review.
Only the declarations listed in that review are ticked, and the submit button
is clicked once. A job is marked **APPLIED only when the website shows a new
confirmation**. Without one it's "unverified": never resubmitted, so you check
your inbox. Switch submission off entirely with
`applications.submission_enabled: false` in `config.yaml`.

### Emailed security codes

Some sites (Greenhouse, e.g. GitLab) email you an 8-character code after you click Submit, and only
accept the application once it's entered. **With your permission (given 27 Nov 2026)** the assistant
keeps the page open and reads that code from your inbox. It enters the code only if all of these hold:
- the email arrived after the click;
- it comes from the job-application system or the company;
- Gmail authenticated it;
- it names the company.

Then it clicks the same approved button once more and still needs to see a confirmation before marking
anything APPLIED. If no such email arrives within `security_code_wait_seconds`, nothing is submitted and
the job is left to you. Visual CAPTCHAs and logins are **never** handled automatically. To switch it off:
`applications.fill_email_security_codes: false`.

## Running it every day (Windows Task Scheduler)

Four independent scheduled tasks run the CLI directly, with no dashboard and no open terminal:

| Task | Command | When |
|---|---|---|
| `daily-search` | `run-daily`: discover, score, email the shortlist | every day at 09:00 IST |
| `email-commands` | `run-replies`: your emailed commands, then prepare and submit as requested | every 15 minutes |
| `monitor` | `monitor-applications`: confirmations and recovery | every hour |
| `email-watch` | `watch-replies`: sees a new reply and starts `email-commands` at once | always on, from sign-in |

**Replies are acted on within about a minute.** The `email-watch` task checks Gmail every 20 seconds
(`commands.watch_every_seconds`) with the same query the reply processor uses. When it finds a reply
that hasn't been handled, it starts `email-commands` immediately. Command handling itself is unchanged,
and the 15-minute run stays as a safety net. Try one check with `python -m app.cli watch-replies --once`.
Switch it off with `schedule.instant_replies: false`, then run `--install` again.

```powershell
.venv\Scripts\python -m app.cli schedule-tasks --install      # create/update the tasks (run it yourself once,
                                                               #  and again after updating the app)
.venv\Scripts\python -m app.cli schedule-tasks                # status: next run, last run, last result
.venv\Scripts\python -m app.cli schedule-tasks --run monitor  # start one now through Task Scheduler
.venv\Scripts\python -m app.cli schedule-tasks --uninstall    # remove them
```

The tasks run as you, **only while you're signed in**. No password is stored, and they can reach the
Gmail token in Windows Credential Manager. A run missed while the laptop slept starts when it wakes,
and a run that is still going is never started twice. Times and intervals are in `config.yaml` under
`schedule:`; run `--install` again after changing them. Each run is recorded on the dashboard's
**Logs** page.

## Dashboard

`.venv\Scripts\python run.py`, then open http://127.0.0.1:5000 and sign in.

| Page | What you can do |
|---|---|
| Overview | Pipeline counts, what needs you, the schedule, and **Run now** buttons (with Stop) for every scheduled command |
| Jobs | Discovered jobs with verified scores and evidence; "Shortlisted only" filter |
| Applications | History of every application; **review and approve** (or approve and submit now); prepare now |
| Profile | Your profile; **Edit job preferences** (saved into `profile.yaml`, backup kept, imported at once) |
| Logs | Every task run (scheduled, dashboard or terminal) with errors, the email-command audit, and `logs/app.log` |
| Configuration | Setup checks, the schedule, and all non-secret settings (secrets show only as set or missing) |

Browser and local-AI tasks run one at a time, because this laptop has little free memory. Stopping a
run is safe:
- a preparation it was doing is queued again;
- a submission it was making becomes "unverified" and is never resubmitted.

## Tracking and monitoring

Every status change of every job and application is recorded automatically:
when, from what to what, by which command, and why. See it with
`show-history JOB-012` or on the dashboard's **Applications** page.

```powershell
.venv\Scripts\python -m app.cli monitor-applications        # scheduled: monitoring + recovery (below)
.venv\Scripts\python -m app.cli show-history JOB-012          # dates, attempts, evidence, full timeline
.venv\Scripts\python -m app.cli record-manual-application JOB-012 --evidence "Zscaler confirmation email, 28 Nov"
```

`monitor-applications` does five things:

1. **Employer confirmations.** For applications that are *unverified*, it looks for a
   confirmation email received after the submission. The email must come from the company
   or its job-application system, be authenticated by Gmail, name the company, and say the
   application was received. Then the job becomes **APPLIED**, citing that email. It only
   searches by company name and submission time; switch it off with
   `tracking.read_employer_emails: false`.
2. **Interrupted submissions** (crash, shutdown or sleep during submission) become *unverified*. They're
   never retried, because submit may already have been clicked.
3. **Interrupted preparations** are queued again.
4. **Failed notification emails** (review and result) are kept in `data/private/outbox` and resent.
5. **Crashed task runs** still marked "running" are closed as failed.

If you applied yourself, or saw the confirmation, `record-manual-application` marks the job
APPLIED. You must describe your evidence, and the record shows that it came from you.

## Where things live

| Path | Contents | In Git? |
|---|---|---|
| `.env` | Secrets: session key, dashboard password hash, API keys later | **No** |
| `config.yaml` | Non-personal app settings | Yes |
| `data/private/` | Resume, profile, answers, SQLite database, screenshots, email outbox | **No** |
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
