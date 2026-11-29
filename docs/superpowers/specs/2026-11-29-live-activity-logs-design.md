# Live activity logs — design

Date: 2026-11-29 · Status: draft for approval

## Why

Today everything goes into one file, `logs/app.log` (2,789 lines on 2026-11-29). About 14% of it is raw `httpx`
request lines, and another chunk is "Board ashby/xyz: fetched=…" lines. The events the user cares about, like
"Daily digest sent", get lost in that. The Logs page shows a table of task runs and the last 150 raw lines. It
can't answer **"what is the project doing right now, and what happens next?"** In particular:

- When nothing is running, the page should say so plainly: it's waiting for Task Scheduler, with the next run
  times.
- It should be clear whether an email has been sent, and when, or when the next one is due.
- The email watcher checks every ~20 seconds. Those checks should be kept separate from the important events
  (mail sent, jobs analysed, applications prepared or submitted).

## Goals

1. A **Now panel** at the top of the Logs page that refreshes itself every ~5 s. It shows:
   - the overall state: *Running* (which run, which step, since when) or *Idle — waiting for Task Scheduler*
   - each scheduled task's next run time in IST, with a live countdown ("in 4 m")
   - the email watcher: running or not, last check time with "x s ago", checks today, and the last error. If the
     last check is older than about 3 × the poll interval (60 s by default), it shows a clear warning
   - the daily digest: "sent today 11:37:28 (3 jobs)" or "not sent yet today", plus the next due time
2. **Tabs** below the panel: **Activity** · **Email checks** · **Errors** · **Raw log**.
   - **Activity**: plain-language events **grouped by run**. Each run is a block with what it was, who started
     it, its start and end times, how long it took, and its result. The newest run is expanded and older ones
     are collapsed to one line.
   - **Email checks**: watcher events only (started, reply found, reply run triggered, busy so it skipped, check
     failed, retrying in N s, recovered). A quiet check never adds a line. Proof that the watcher is alive comes
     from the heartbeat in the Now panel (the user chose this over one line per check).
   - **Errors**: warnings and failures from runs and from the watcher, newest first.
   - **Raw log**: the existing `app.log` tail, unchanged.
3. **Every email the app sends is an Activity event** (digest, command reply, application review, application
   result, notification, test), with its time, kind, subject and SENT/FAILED.
4. Timestamps are in IST everywhere, with a relative time ("8 s ago") next to them.

## Non-goals

- Changing how tasks are scheduled or run.
- Replacing `app.log`. It stays as the raw debug log, with the same redaction.
- Push notifications or email alerts about log events.
- Showing every 20-second check (the user declined this).

## Anti-goals (would count as failure even if it works)

- The Activity tab gets as noisy as `app.log`. Events must be few and meaningful: roughly one per step outcome
  plus one per email or application, **not** one per job board or HTTP call.
- Personal data shows up on the page or in the database. Every event message goes through the existing
  `redact()` before it is stored.
- The dashboard slows down or stops loading because `schtasks` hangs. The existing 60 s cache and the
  try/except stay in place.
- The watcher's heartbeat writes slow it down or stop it. A failed heartbeat write is logged and ignored.

## Constraints

- Windows, Flask, SQLAlchemy, SQLite, and Alembic migrations in `database/migrations/versions/`.
- Scheduled runs are separate short-lived `pythonw` processes started by Task Scheduler. Nothing runs between
  them. The only always-on process is `watch-replies`. So "waiting for Task Scheduler" is **worked out** from
  `scheduler.status()` (next run times) plus "no RUNNING execution rows". No process has to report it.
- No new front-end libraries. Plain JavaScript `fetch` against a JSON endpoint, matching the current
  Bootstrap + `app.css` look from the 2026-11-29 redesign.
- Tests must run without Gmail, Task Scheduler or a browser (stubs, as the existing tests already do).

## Approaches considered

1. **New activity table in the database (chosen).** Steps record short plain-language events tied to their run.
   The watcher keeps a single status row. The page fetches JSON every 5 s. It fits the existing
   `execution_logs` + `record_execution` pattern, and grouping by run comes naturally. Cost: ~10–15 small calls
   across services, plus a migration.
2. **Separate log files per stream** (`activity.log`, `email-watch.log`, `errors.log`) using logging filters.
   Rejected: grouping by run would mean matching up lines of text, which breaks easily, and the heartbeat would
   need somewhere to live anyway.
3. **Build the view from existing tables only** (execution_logs, inbound messages, email_messages,
   applications). Rejected: it can't show what a run is doing mid-run and has no watcher heartbeat, which loses
   the "right now" part.

The user picked approach 1.

## Design

### Data (one Alembic migration)

**`execution_logs` gets two new columns:**
- `group_id` (string, indexed): ties together the steps of one top-level command. For example, one `run-daily`
  gives the same `group_id` to `discover_jobs`, `import_naukri_alerts`, `analyse_jobs` and `send_daily_digest`.
  It is set once per process: `DJH_RUN_ID` when started from the dashboard, otherwise a new UUID made when the
  CLI starts.
- `origin` (string): one of `scheduler`, `dashboard`, `email-watcher`, `terminal`.
  - `dashboard` = `DJH_RUN_ID` is set.
  - `scheduler` = the process was started with a new hidden CLI option `--origin scheduler`, which the task XML
    now passes (`-m app.cli --origin scheduler run-daily`). **The scheduled tasks must be reinstalled once**
    with `schedule-tasks --install`. The page says so if a scheduled run still arrives as `terminal`.
  - `email-watcher` = a `scheduler` run of `email-commands` that starts within 2 minutes of the watcher
    recording a trigger (see the watcher status row below). Otherwise it stays `scheduler`.
  - `terminal` = everything else.
- Older rows have no `group_id`. Each of them is shown as a one-step run of its own.

**New table `activity_events`:**
`id, at (UTC, indexed), execution_log_id (FK, nullable, indexed), group_id (nullable, indexed), stream
('activity' | 'email_watch'), level ('info' | 'success' | 'warning' | 'error'), kind (short slug, e.g.
'step_started', 'jobs_found', 'email_sent', 'application_prepared', 'watch_trigger'), message (≤ 500 chars,
redacted), details (JSON, small)`.

**New single-row table `watcher_status`:**
`id=1, started_at, last_check_at, last_result ('nothing new' | 'triggered' | 'busy' | 'error'), checks_today,
checks_day (IST date the counter belongs to), last_error, last_error_at, last_trigger_at, pid`.
It is updated on every poll: one UPDATE every ~20 s. The counter resets when `checks_day` changes.

**Retention:** `activity_events` older than 30 days are deleted. The cleanup runs inside the existing
`monitor-applications` task, so no new task is needed. The `execution_logs` retention is unchanged.

### Recording

- A new module, `app/services/activity.py`, with `note(message, *, kind, level='info', details=None)`. It finds
  the current run (the active `record_execution` sets a context variable holding its id and group_id) and writes
  one row in its own short session. Like the audit hook, **it never raises**: a failure is logged to `app.log`
  and ignored.
- `record_execution` automatically writes `step_started` and then `step_finished` (success, with the run's
  `message`) or `step_failed` (error, with the redacted exception text). This gives every task a basic
  timeline without touching it.
- **Emails:** a SQLAlchemy hook on `EmailMessage`, the same mechanism `app/models/events.py` uses for job
  status. When a row is flushed with status SENT or FAILED, it records an `email_sent` / `email_failed` event
  with the kind and subject. This covers all six send sites without editing them.
- **Explicit `note()` calls** go only at meaningful outcomes (the builder picks the exact wording):
  - discovery totals: "Found N jobs on M boards (K new)". Per-board lines stay in `app.log` only.
  - Naukri alerts imported
  - jobs analysed (count, and how many shortlisted)
  - digest: "No new jobs, digest skipped", if that path exists
  - emailed commands received and what each became
  - application prepared / needs your input / blocked
  - application submitted / failed / unverified
  - monitor: confirmations found, runs recovered
- **Watcher** (`ReplyWatcher`): writes the heartbeat on every poll. It records `email_watch` events only for
  started, reply found plus run triggered (and sets `last_trigger_at`), busy so it skipped, check failed /
  retrying in N s (warning), and recovered after a failure. Quiet polls write only the heartbeat.

### Page

- `/logs` keeps its URL and login. The server renders the first view, so it works without JavaScript.
- New endpoint `GET /logs/live.json` (login required) returns `now` (state, current run + step, scheduled tasks
  with next run in ISO, watcher status, digest status), `runs` (latest 30 groups with their events), and the
  latest 100 `email_watch` and error events. The page JavaScript fetches it every 5 s and updates in place.
  Polling pauses while the tab is hidden, and the expand/collapse state is kept.
- How the Now state is worked out:
  - **Running** = any `execution_logs` row RUNNING and not stale (reuse the `stale_task_hours` setting). Shows
    the group's label (from `task_runner.TASKS` or the CLI command), the current step, the start time, and the
    latest event message.
  - **Stuck?** = running longer than `schedule.max_run_minutes`. Shown as a warning.
  - **Idle — waiting for Task Scheduler** otherwise, followed by the next-run list. If the tasks aren't
    installed: "Task Scheduler tasks aren't installed. Nothing will run on its own."
  - The `email-watch` task has no next-run time because it starts at sign-in. Its row shows "always on"
    together with the watcher heartbeat instead.
  - **Digest**: today's (IST) latest `DAILY_DIGEST` email row, and the next due time from the `daily-search`
    next-run time.
- The Activity tab keeps the existing task and status filters, now applied to groups.
- Run blocks show:
  `▼ daily-search · started by Task Scheduler · 11:36:58 → 11:37:28 · ✓ 30 s`
  with the event lines below, and ✉ for email events.

### Mockup

```
NOW                                            refreshes every 5 s
● Idle — waiting for Task Scheduler
  Next: daily-search    tomorrow 09:00 IST   (in 21 h 12 m)
        email-commands  today 12:00 IST      (in 4 m)
        monitor         today 12:10 IST      (in 14 m)
● Email watcher: running · last check 11:55:42 (8 s ago) · 412 checks today · nothing new
  Daily digest: sent today 11:37:28 (3 jobs) · next due tomorrow 09:00

[ Activity ]  [ Email checks ]  [ Errors ]  [ Raw log ]
▼ email-commands · started by email watcher · 11:40:05 → 11:40:07 · ✓ 2 s
    11:40:06 Processed 1 emailed command: APPLY 42 → application requested
    11:40:06 Application prepared for Backend Engineer at Acme (needs your review)
    11:40:06 ✉ Sent: Review your application to Acme
► daily-search · started by Task Scheduler · 11:36:58 → 11:37:28 · ✓ 30 s
```

## Testing

- Unit: `note()` attaches to the current run and never raises. `record_execution` sets group_id and origin and
  writes the start/finish/fail events. The EmailMessage hook records SENT and FAILED. The watcher heartbeat
  counter resets at IST midnight. Idle/running/stuck work out correctly from stub data. Retention deletes events
  older than 30 days.
- Route: `/logs` renders with a stub schedule provider (the existing `schedule_status` extension).
  `live.json` has the documented shape, and its messages contain no unredacted emails.
- Migration test: upgrade and downgrade (the existing `test_migrations.py` pattern).

## Decided by the user

- A live dashboard view rather than log files.
- Email checks: heartbeat plus events only.
- Activity grouped by run.
- Storage: a database table (approach 1).

## Claude's calls (open to correction)

- Refresh every 5 s with plain JS. Events kept for 30 days, cleaned up by `monitor-applications`.
- Every outgoing email counts as an Activity event, recorded through a model hook.
- Job-board and HTTP lines stay in Raw log only.
- The Errors tab merges run and watcher warnings and failures.
- The watcher warning shows once the last check is older than 3 × the poll interval.
- Run origin is detected with a hidden `--origin scheduler` CLI option. This needs a one-time
  `schedule-tasks --install`.
- The Now panel lives on the Logs page only. The Overview page isn't changed.

## Left to the builder

The exact event wording, the column sizes, the CSS details within the existing design system, and how the
`live.json` payload is split into helper functions.
