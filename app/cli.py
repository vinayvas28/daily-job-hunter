"""Command-line entry point: ``python -m app.cli <command>``.

Every scheduled task will be a command here, so Task Scheduler runs a short
process that exits with a meaningful code. It never depends on a running
Flask server or an open editor.
"""
from __future__ import annotations

import logging
import os
import secrets
import uuid
import shutil
import sys
from pathlib import Path

import click
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from dotenv import set_key
from werkzeug.security import generate_password_hash

from app.db import make_engine, make_session_factory, session_scope
from app.logging_setup import configure_logging
from app.models import record_execution
from app.settings import INSECURE_SECRET_KEYS, ConfigError, Settings, load_settings
from app.services.profile import ProfileError, check_profile, get_profile, load_profile_file, upsert_profile

logger = logging.getLogger("app.cli")


class Context:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._factory = None

    @property
    def session_factory(self):
        if self._factory is None:
            self._factory = make_session_factory(make_engine(self.settings.database_url))
        return self._factory


def alembic_config(settings: Settings) -> AlembicConfig:
    cfg = AlembicConfig(str(settings.project_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(settings.project_root / "database" / "migrations"))
    cfg.attributes["database_url"] = settings.database_url
    return cfg


def _env_file(settings: Settings) -> Path:
    env_path = settings.project_root / ".env"
    if not env_path.exists():
        shutil.copyfile(settings.project_root / ".env.example", env_path)
        click.echo("Created .env from .env.example")
    return env_path


@click.group()
@click.option("--origin", hidden=True, type=click.Choice(["scheduler", "email-watcher"]), default=None,
              help="Who started this run (set by the scheduled tasks and the email watcher).")
@click.pass_context
def cli(ctx: click.Context, origin: str | None) -> None:
    """Daily Job Hunter management commands."""
    if ctx.obj is not None:  # tests inject a Context
        return
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    configure_logging(settings.log_dir, settings.log_level)
    ctx.obj = Context(settings)
    from app.models.activity import RunContext, resolve_origin, set_run_context

    command = ctx.invoked_subcommand
    set_run_context(RunContext(group_id=os.environ.get("DJH_RUN_ID") or uuid.uuid4().hex,
                               origin=resolve_origin(ctx.obj.session_factory, origin, command, os.environ),
                               command=command))


@cli.command("init-db")
@click.pass_obj
def init_db(obj: Context) -> None:
    """Create or upgrade the database schema to the latest migration."""
    alembic_command.upgrade(alembic_config(obj.settings), "head")
    click.echo("Database schema is up to date.")


@cli.command("validate-profile")
@click.option("--path", type=click.Path(path_type=Path), help="Profile YAML (default: PROFILE_PATH).")
@click.pass_obj
def validate_profile(obj: Context, path: Path | None) -> None:
    """Validate the profile YAML without touching the database."""
    try:
        data = load_profile_file(path or obj.settings.profile_path)
    except ProfileError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Profile is valid.")
    for warning in check_profile(data, obj.settings.project_root).warnings:
        click.secho(f"WARNING: {warning}", fg="yellow")


@cli.command("import-profile")
@click.option("--path", type=click.Path(path_type=Path), help="Profile YAML (default: PROFILE_PATH).")
@click.pass_obj
def import_profile(obj: Context, path: Path | None) -> None:
    """Validate profile YAML and save it to the database (idempotent)."""
    try:
        data = load_profile_file(path or obj.settings.profile_path)
    except ProfileError as exc:
        raise click.ClickException(str(exc)) from exc

    check = check_profile(data, obj.settings.project_root)
    with record_execution(obj.session_factory, "import_profile") as run:
        with session_scope(obj.session_factory) as session:
            profile = upsert_profile(session, data)
            counts = {
                "skills": len(profile.skills),
                "experience": len(profile.experience),
                "education": len(profile.education),
                "projects": len(profile.projects),
                "target_roles": len(profile.preferences.target_roles),
                "locations": len(profile.preferences.locations),
            }
        run.message = "Profile imported"
        run.details = {"counts": counts, "warnings": check.warnings}

    click.echo("Profile imported: " + ", ".join(f"{v} {k}" for k, v in counts.items()))
    for warning in check.warnings:
        click.secho(f"WARNING: {warning}", fg="yellow")


@cli.command("show-profile")
@click.pass_obj
def show_profile(obj: Context) -> None:
    """Print a summary of the stored profile."""
    with session_scope(obj.session_factory) as session:
        profile = get_profile(session)
        if profile is None:
            raise click.ClickException("No profile in the database. Run: python -m app.cli import-profile")
        pref = profile.preferences
        click.echo(f"Name:        {profile.full_name}")
        click.echo(f"Location:    {profile.location or '-'}")
        click.echo(f"Experience:  {profile.total_experience_years} years")
        click.echo(f"Skills:      {len(profile.skills)}")
        if pref:
            primary = [r.title for r in pref.target_roles if r.priority == "primary"]
            secondary = [r.title for r in pref.target_roles if r.priority == "secondary"]
            click.echo(f"Primary:     {', '.join(primary)}")
            click.echo(f"Secondary:   {', '.join(secondary) or '-'}")
            click.echo(f"Locations:   {', '.join(l.name for l in pref.locations)}")
            click.echo(
                f"Exp. range:  {pref.min_experience_years}-{pref.max_experience_years} yrs "
                f"(consider up to {pref.hard_max_experience_years})"
            )


@cli.command("discover-jobs")
@click.option("--company", "tokens", multiple=True, help="Only these board tokens (repeatable).")
@click.option("--dry-run", is_flag=True, help="Fetch and evaluate, but don't write to the database.")
@click.pass_obj
def discover_jobs(obj: Context, tokens: tuple[str, ...], dry_run: bool) -> None:
    """Fetch jobs from all configured boards and store matching ones."""
    from app.services.job_discovery import (
        BoardsConfigError, DiscoveryService, HttpClient, criteria_from_profile, load_boards,
    )

    cfg = obj.settings.app_config.discovery
    try:
        boards = load_boards(obj.settings.project_root / cfg.boards_file)
    except BoardsConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    if tokens:
        wanted = {t.lower() for t in tokens}
        boards = [b for b in boards if b.token.lower() in wanted]
        if not boards:
            raise click.ClickException(f"No configured board matches {', '.join(tokens)}")

    with session_scope(obj.session_factory) as session:
        profile = get_profile(session)
        if profile is None:
            raise click.ClickException("No profile in the database. Run: python -m app.cli import-profile")
        try:
            criteria = criteria_from_profile(profile, cfg)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc

    task = "discover_jobs_dry_run" if dry_run else "discover_jobs"
    with record_execution(obj.session_factory, task) as run, HttpClient(
        timeout=cfg.request_timeout_seconds, max_retries=cfg.max_retries
    ) as http:
        service = DiscoveryService(
            obj.session_factory, http, criteria, request_delay_seconds=cfg.request_delay_seconds
        )
        click.echo(f"Searching {len([b for b in boards if b.enabled])} boards...")
        report = service.run(boards, dry_run=dry_run)
        summary = report.summary()
        run.details = summary
        run.message = (
            f"{summary['new']} new, {summary['kept']} matching of {summary['fetched']} fetched; "
            f"{summary['boards_failed']}/{summary['boards']} boards failed"
        )
        if report.all_failed:
            raise click.ClickException("Every board failed; see errors above and logs/app.log")

    s = summary
    click.echo(f"\nFetched {s['fetched']} postings from {s['boards'] - s['boards_failed']}/{s['boards']} boards.")
    click.echo(f"Matching: {s['kept']}  (new {s['new']}, updated {s['updated']}, "
               f"duplicates collapsed {s['duplicates']}, closed {s['deactivated']})"
               + ("  [dry run: nothing saved]" if dry_run else ""))
    if s["skipped"]:
        click.echo("Skipped: " + ", ".join(f"{k}={v}" for k, v in s["skipped"].items()))
    if s["parse_errors"]:
        click.secho(f"Unparseable postings: {s['parse_errors']} (see logs/app.log)", fg="yellow")
    for board, error in s["errors"].items():
        click.secho(f"FAILED {board}: {error}", fg="red")


@cli.command("list-jobs")
@click.option("--limit", default=25, show_default=True, type=click.IntRange(1, 1000))
@click.option("--include-inactive", is_flag=True, help="Also show postings that have closed.")
@click.pass_obj
def list_jobs(obj: Context, limit: int, include_inactive: bool) -> None:
    """List stored jobs, newest posting first."""
    from sqlalchemy import select

    from app.models import Job

    stmt = select(Job).order_by(Job.posted_at.desc().nulls_last(), Job.id.desc()).limit(limit)
    if not include_inactive:
        stmt = stmt.where(Job.is_active.is_(True))
    with session_scope(obj.session_factory) as session:
        jobs = session.scalars(stmt).all()
        if not jobs:
            click.echo("No jobs stored yet. Run: python -m app.cli discover-jobs")
            return
        for job in jobs:
            posted = job.posted_at.strftime("%Y-%m-%d") if job.posted_at else "   ?      "
            exp = (f"{job.experience_min_years:g}+y" if job.experience_min_years is not None else "exp ?")
            click.echo(f"{job.public_id}  {posted}  {exp:>6}  {job.company[:16]:16}  {job.title[:60]:60}  {job.location[:40]}")


def _parse_job_ids(values: tuple[str, ...]) -> list[int]:
    from app.models import Job

    ids = []
    for value in values:
        job_id = Job.parse_public_id(value)
        if job_id is None:
            raise click.ClickException(f"{value!r} is not a job ID like JOB-007")
        ids.append(job_id)
    return ids


def _load_candidate_or_fail(obj: Context):
    from app.services.ai_analysis import ResumeError, SkillsConfigError, load_candidate

    try:
        return load_candidate(obj.session_factory, obj.settings.project_root, obj.settings.app_config.analysis)
    except (ValueError, ResumeError, SkillsConfigError) as exc:
        raise click.ClickException(str(exc)) from exc


@cli.command("analyse-jobs")
@click.option("--job", "jobs", multiple=True, help="Analyse these jobs (e.g. JOB-007), even if already analysed.")
@click.option("--limit", type=click.IntRange(1, 500), help="At most this many model calls (capped by analysis.max_jobs_per_run).")
@click.option("--force", is_flag=True, help="Re-analyse all active jobs, not only new/stale ones.")
@click.option("--no-llm", is_flag=True, help="Python-only: verified score and evidence, no summary/similarities (instant).")
@click.option("--dry-run", is_flag=True, help="Show what would be analysed; no model calls, nothing stored.")
@click.pass_obj
def analyse_jobs(obj: Context, jobs: tuple[str, ...], limit: int | None, force: bool, no_llm: bool, dry_run: bool) -> None:
    """Score jobs against your resume: Python verifies and scores; the language model only describes."""
    from app.services.ai_analysis import AnalysisService, ConfigurationError, configured_model_id, make_analyzer

    cfg = obj.settings.app_config.analysis
    if no_llm:
        cfg = cfg.model_copy(update={"use_llm": False})
    candidate = _load_candidate_or_fail(obj)
    job_ids = _parse_job_ids(jobs) or None
    local = cfg.provider == "ollama"

    if dry_run:
        service = AnalysisService(obj.session_factory, analyzer=None, cfg=cfg,
                                  model_id=configured_model_id(cfg) if cfg.use_llm else None)
        with session_scope(obj.session_factory) as session:
            selected = service.select_jobs(session, candidate, job_ids, force)
            click.echo(f"Scoring: Python ({len(candidate.facts.skills)} resume skills recognised); "
                       f"text: {service.model_id}")
            click.echo(f"Would analyse {len(selected)} job(s)")
            for j in selected:
                click.echo(f"  {j.public_id}  {j.company[:18]:18}  {j.title[:60]}")
        if selected and cfg.use_llm and local:
            click.echo("Local model: no cost. On this laptop's CPU expect a few minutes per job for the text part.")
        return

    analyzer = None
    if cfg.use_llm:
        try:
            analyzer = make_analyzer(cfg, obj.settings.anthropic_api_key)
        except ConfigurationError as exc:
            raise click.ClickException(str(exc)) from exc

    service = AnalysisService(obj.session_factory, analyzer, cfg)
    click.echo(f"Analysing with Python scoring + {service.model_id}"
               + (" (local; the text part can take a few minutes per job)" if analyzer and local else ""))
    with record_execution(obj.session_factory, "analyse_jobs") as run:
        report = service.run(candidate, job_ids, limit, force)
        run.details = report.summary()
        run.message = (f"{report.analysed} analysed ({report.failed} failed); language model: "
                       f"{report.llm_ok} ok, {report.llm_pending} pending, {report.llm_failed} failed"
                       + ("" if local or not analyzer else f"; est. ${report.estimated_cost_usd:.4f}"))

    for r in report.results:
        line = f"  {r['job']}  {r['status']:6}"
        if r.get("score") is not None:
            line += f"  {r['score']:>3}/100  coverage {r['coverage']:.0%}"
        if r.get("llm"):
            line += f"  text: {r['llm']}"
        if r.get("seconds"):
            line += f" ({r['seconds']:.0f}s)"
        if r.get("error"):
            line += f"  {r['error'][:90]}"
        ok_line = r["status"] == "OK" and r.get("llm") in (None, "OK", "SKIPPED")
        click.secho(line, fg=None if ok_line else "yellow")
    click.echo(f"\nAnalysed {report.analysed} job(s), {report.failed} failed. Language model: {report.llm_ok} ok, "
               f"{report.llm_pending} pending (retried next run), {report.llm_failed} failed, {report.llm_refused} refused"
               + (f"; {report.skipped_over_limit} left for the next run (cap {cfg.max_jobs_per_run})"
                  if report.skipped_over_limit else ""))
    if analyzer and not local:
        click.echo(f"Estimated cost: ${report.estimated_cost_usd:.4f} (check the Anthropic Console for billed amounts)")
    if report.failed and not report.analysed:
        raise click.ClickException("No job could be analysed; see messages above and logs/app.log")


@cli.command("show-analysis")
@click.argument("job")
@click.option("--all-evidence", is_flag=True, help="Also list NOT_SPECIFIED and 'mentioned' items.")
@click.pass_obj
def show_analysis(obj: Context, job: str, all_evidence: bool) -> None:
    """Explain one job's score: breakdown, every verified requirement, and the model's text."""
    from app.models import Job
    from app.services.ai_analysis import current_analysis
    from app.services.ai_analysis.scoring import LABELS

    [job_id] = _parse_job_ids((job,))
    with session_scope(obj.session_factory) as session:
        j = session.get(Job, job_id)
        if j is None:
            raise click.ClickException(f"{job} not found")
        a = current_analysis(session, job_id)
        if a is None:
            raise click.ClickException(f"{job} has no analysis yet. Run: python -m app.cli analyse-jobs --job {job}")
        click.echo(f"{j.public_id}  {j.title} - {j.company}")
        click.echo(f"Score: {a.overall_score}/100 (Python-verified; coverage {a.coverage:.0%}; {a.scoring_version})")
        click.echo("Breakdown:")
        for name, comp in a.score_breakdown.get("components", {}).items():
            state = f"{comp['points']:5.1f} pts  credit {comp['credit']:.0%}" if comp["included"] else "  not scored (not specified)"
            c = comp["counts"]
            click.echo(f"  {LABELS[name]:17} weight {comp['weight']:>4g}  {state}   "
                       f"[{c['MATCHED']} matched, {c['PARTIAL']} partial, {c['MISSING']} missing]")
        click.echo("\nEvidence (status | requirement | importance | confidence | job evidence -> candidate evidence):")
        for e in a.evidence:
            if not all_evidence and (e.status == "NOT_SPECIFIED" or e.importance == "mentioned"):
                continue
            click.echo(f"  {e.status:13} {e.requirement[:32]:32} {e.importance:9} {e.confidence:.1f}  "
                       f"{e.job_evidence[:70]!r} [{e.job_source}]")
            if e.candidate_evidence or e.notes:
                click.echo(f"  {'':13} -> {e.candidate_evidence[:80]!r} [{e.candidate_source}] {e.notes}")
        click.echo(f"\nWhy: {a.score_explanation}")
        click.echo(f"\nLanguage model ({a.model}, status {a.llm_status}) - descriptive only, does not affect the score:")
        if a.llm_status == "OK":
            click.echo(f"  Summary: {a.summary}")
            for sim in a.contextual_similarities:
                click.echo(f"  Link: {sim['job_aspect']} <- {sim['candidate_experience']}")
        elif a.llm_error:
            click.echo(f"  {a.llm_error}")
        if a.warnings:
            click.secho("Warnings: " + "; ".join(a.warnings), fg="yellow")


@cli.command("check-consistency")
@click.option("--job", "job", required=True, help="Job to analyse repeatedly, e.g. JOB-007.")
@click.option("--runs", type=click.IntRange(2, 10), default=3, show_default=True)
@click.option("--sampled", is_flag=True,
              help="Local model only: sample at temperature 0.7 with a new seed per run, to stress-test the text part.")
@click.pass_obj
def check_consistency(obj: Context, job: str, runs: int, sampled: bool) -> None:
    """Analyse one job several times (not stored): the score must be identical; shows how the text varies."""
    from app.models import Job
    from app.services.ai_analysis import AnalysisError, ConfigurationError, make_analyzer
    from app.services.ai_analysis.grounding import ground
    from app.services.ai_analysis.prompts import SYSTEM_PROMPT, PromptParts, build_job_block
    from app.services.ai_analysis.requirements import extract_requirements
    from app.services.ai_analysis.scoring import JobFacts, compute_score, evaluate

    cfg = obj.settings.app_config.analysis
    candidate = _load_candidate_or_fail(obj)
    [job_id] = _parse_job_ids((job,))
    with session_scope(obj.session_factory) as session:
        j = session.get(Job, job_id)
        if j is None:
            raise click.ClickException(f"{job} not found")
        facts = JobFacts(j.title, j.description or "", j.location or "", j.location_category,
                         j.preferred_location_rank, j.matched_role, j.role_priority)
        prompt = PromptParts(SYSTEM_PROMPT, candidate.block, build_job_block(j))
    if sampled and cfg.provider != "ollama":
        raise click.ClickException("--sampled applies to the local Ollama provider only")

    def analyzer_for(run_index: int):
        run_cfg = cfg
        if sampled:
            run_cfg = cfg.model_copy(update={"ollama": cfg.ollama.model_copy(
                update={"temperature": 0.7, "seed": (cfg.ollama.seed or 0) + run_index})})
        return make_analyzer(run_cfg, obj.settings.anthropic_api_key)

    try:
        analyzer_for(0)
    except ConfigurationError as exc:
        raise click.ClickException(str(exc)) from exc

    with record_execution(obj.session_factory, "check_consistency") as run:
        scores, kept, dropped, cost = [], [], [], 0.0
        for i in range(runs):
            items = evaluate(extract_requirements(facts.title, facts.description, candidate.matcher), facts,
                             candidate.facts, candidate.matcher, cfg.scoring)
            scores.append(compute_score(items, cfg.scoring).overall)
            if cfg.use_llm:
                analyzer = analyzer_for(i)
                click.echo(f"run {i + 1}/{runs}: language model...")
                try:
                    resp = analyzer.analyse(prompt)
                except AnalysisError as exc:
                    raise click.ClickException(f"run {i + 1} failed: {exc}") from exc
                cost += analyzer.estimate_cost(resp.usage)
                checked = ground(resp.output, f"{facts.title}\n{facts.description}", candidate.resume_text)
                kept.append(len(checked.similarities))
                dropped.append(len(checked.warnings))
        run.details = {"job": job, "scores": scores, "similarities_kept": kept, "items_dropped": dropped,
                       "sampled": sampled, "cost_usd": round(cost, 6)}
        run.message = f"{job}: scores {scores}; similarities kept {kept}"

    click.echo(f"{job}: Python scores {scores} -> {'identical (deterministic)' if len(set(scores)) == 1 else 'DIFFERENT: bug!'}")
    if kept:
        click.echo(f"Language model: grounded similarities kept per run {kept}; ungrounded items dropped {dropped}"
                   + ("  [sampled]" if sampled else ""))
    if cfg.provider != "ollama" and cost:
        click.echo(f"Estimated cost: ${cost:.4f}")


# ---------------------------------------------------------------- Gmail (Phase 4)
def _token_store(settings: Settings):
    from app.services.health import token_store

    return token_store(settings)


def _gmail_sender(settings: Settings):
    """Returns a zero-arg function that connects to Gmail and yields a send function."""
    from app.services.email import GmailClient

    g = settings.app_config.gmail

    def connect():
        client = GmailClient.connect(settings.project_root / g.client_secret_path, g.scopes,
                                     _token_store(settings), g.send_retries)
        return client.send

    return connect


def _notification_sender(settings: Settings, label: str):
    """Gmail sender for one-off notifications: a failed send is kept in the outbox and retried
    by monitor-applications (never used for the digest or replies, which retry on their own)."""
    from app.services.tracking import Outbox, outbox_sender

    t = settings.app_config.tracking
    return outbox_sender(_gmail_sender(settings)(), Outbox(settings.project_root / t.outbox_dir,
                                                           t.outbox_max_attempts), label)


@cli.command("gmail-auth")
@click.pass_obj
def gmail_auth(obj: Context) -> None:
    """One-time Google sign-in (opens your browser). Stores the refresh token securely."""
    from app.services.email import GmailError, run_oauth_flow

    g = obj.settings.app_config.gmail
    store = _token_store(obj.settings)
    click.echo(f"Requesting Gmail permission(s): {', '.join(s.rsplit('/', 1)[-1] for s in g.scopes)}")
    try:
        token = run_oauth_flow(obj.settings.project_root / g.client_secret_path, g.scopes, store)
    except GmailError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Authorised. Granted: {', '.join(s.rsplit('/', 1)[-1] for s in token.scopes)}. "
               f"Refresh token stored in {store.describe()}.")


@cli.command("gmail-check")
@click.pass_obj
def gmail_check(obj: Context) -> None:
    """Verify Gmail authorisation works (refreshes the token; sends nothing)."""
    from app.services.email import GmailError, load_credentials

    g = obj.settings.app_config.gmail
    try:
        creds = load_credentials(obj.settings.project_root / g.client_secret_path, g.scopes, _token_store(obj.settings))
    except GmailError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Gmail authorisation OK (scopes: {', '.join(s.rsplit('/', 1)[-1] for s in creds.scopes or g.scopes)}).")


@cli.command("send-test-email")
@click.pass_obj
def send_test_email(obj: Context) -> None:
    """Send a short test email to AUTHORISED_EMAIL and record it."""
    from app.models import EmailKind, EmailMessage, EmailStatus
    from app.services.email import GmailError, build_message

    to = obj.settings.authorised_email
    if not to:
        raise click.ClickException("Set AUTHORISED_EMAIL in .env first.")
    subject = "Daily Job Hunter – test email"
    msg = build_message(to, subject, "This is a test from Daily Job Hunter. Gmail sending works.\n")
    with record_execution(obj.session_factory, "send_test_email") as run:
        try:
            sent = _gmail_sender(obj.settings)()(msg)
        except GmailError as exc:
            with session_scope(obj.session_factory) as s:
                s.add(EmailMessage(kind=EmailKind.TEST, status=EmailStatus.FAILED, to_address=to, subject=subject,
                                   error=str(exc)[:2000]))
            raise click.ClickException(str(exc)) from exc
        with session_scope(obj.session_factory) as s:
            from app.db import utcnow

            s.add(EmailMessage(kind=EmailKind.TEST, status=EmailStatus.SENT, to_address=to, subject=subject,
                               gmail_message_id=sent.message_id, gmail_thread_id=sent.thread_id, sent_at=utcnow()))
        run.message = "test email sent"
    click.echo("Test email sent. Check your Gmail inbox.")


@cli.command("send-daily-digest")
@click.option("--dry-run", is_flag=True, help="Render to data/private/email_previews; send nothing, change nothing.")
@click.pass_obj
def send_daily_digest(obj: Context, dry_run: bool) -> None:
    """Email today's top jobs (verified scores) to AUTHORISED_EMAIL."""
    from app.services.email import DailyDigestService, GmailError

    service = DailyDigestService(obj.session_factory, obj.settings, connect_sender=_gmail_sender(obj.settings))
    task = "send_daily_digest_dry_run" if dry_run else "send_daily_digest"
    with record_execution(obj.session_factory, task) as run:
        try:
            report = service.run(dry_run=dry_run)
        except GmailError as exc:
            raise click.ClickException(str(exc)) from exc
        run.details = {"subject": report.subject, "jobs": report.public_ids, "sent": report.sent,
                       "below_min_score": report.below_min_score, "not_analysed": report.not_analysed,
                       "error": report.error}
        run.message = (report.error and f"FAILED: {report.error}") or report.skipped_reason or (
            f"{'previewed' if dry_run else 'sent'}: {report.subject}")

    click.echo(f"Subject: {report.subject}")
    click.echo(f"Jobs: {', '.join(report.public_ids) or 'none'}"
               + (f"  ({report.below_min_score} below min score" if report.below_min_score else "  (")
               + (f", {report.not_analysed} not analysed yet)" if report.not_analysed else ")"))
    if report.skipped_reason:
        click.echo(f"Nothing sent: {report.skipped_reason}")
    elif dry_run:
        for path in report.preview_paths:
            click.echo(f"Preview: {path}")
    elif report.error:
        raise click.ClickException(f"Not sent (jobs stay eligible for the next run): {report.error}")
    else:
        click.echo("Sent. Jobs marked EMAILED (they won't be sent again).")


# ---------------------------------------------------------------- Email commands (Phase 5)
@cli.command("process-replies")
@click.option("--dry-run", is_flag=True, help="Read and decide, but record nothing, queue nothing and send no replies.")
@click.pass_obj
def process_replies(obj: Context, dry_run: bool) -> None:
    """Read your emailed commands (APPLY JOB-001, ...), act on them and reply."""
    from app.services.ai_analysis import make_analyzer
    from app.services.commands import GmailInbox, ReplyProcessor
    from app.services.email import GmailClient, GmailError

    s = obj.settings
    g = s.app_config.gmail
    try:
        client = GmailClient.connect(s.project_root / g.client_secret_path, g.scopes, _token_store(s), g.send_retries)
    except GmailError as exc:
        raise click.ClickException(str(exc)) from exc

    def suggestion_analyzer():
        return make_analyzer(s.app_config.analysis, s.anthropic_api_key)

    processor = ReplyProcessor(obj.session_factory, s, GmailInbox(client.service), client.send,
                               suggestion_analyzer if s.app_config.analysis.use_llm else None)
    task = "process_replies_dry_run" if dry_run else "process_replies"
    with record_execution(obj.session_factory, task) as run:
        try:
            report = processor.run(dry_run=dry_run)
        except GmailError as exc:
            raise click.ClickException(str(exc)) from exc
        run.details = {k: v for k, v in report.__dict__.items() if k != "messages"}
        run.message = (f"{report.processed} processed, {report.applications_queued} application(s) queued, "
                       f"{report.unauthorised} unauthorised, {report.no_command} without commands, "
                       f"{report.reply_failed} reply failures, {report.errors} errors")

    click.echo(f"Checked {report.listed} recent message(s) from you ({report.skipped_known} already handled or sent by the app)."
               + ("  [dry run: nothing recorded or sent]" if dry_run else ""))
    for m in report.messages:
        line = f"  {m['status']:13} {m.get('subject', '')[:50]!r}"
        if m.get("results"):
            line += "  " + "; ".join(f"{c}{f' JOB-{n:03d}' if n else ''} -> {o}" for c, n, o in m["results"])
        if m.get("why"):
            line += f"  ({m['why']})"
        if m.get("error"):
            line += f"  {m['error'][:80]}"
        click.echo(line)
    if report.replies_retried:
        click.echo(f"Re-sent {report.replies_retried} earlier reply(ies).")
    if report.errors or report.reply_failed:
        raise click.ClickException(f"{report.errors} error(s), {report.reply_failed} failed reply(ies); see logs/app.log")


@cli.command("show-commands")
@click.option("--limit", default=20, show_default=True, type=click.IntRange(1, 500))
@click.pass_obj
def show_commands(obj: Context, limit: int) -> None:
    """Audit log of emailed commands: what arrived, how it was verified and what was done."""
    from sqlalchemy import select

    from app.models import InboundMessage

    localtime = __import__("app.template_filters", fromlist=["make_localtime"]).make_localtime(
        obj.settings.app_config.app.timezone)
    with session_scope(obj.session_factory) as session:
        rows = session.scalars(select(InboundMessage).order_by(InboundMessage.id.desc()).limit(limit)).all()
        if not rows:
            click.echo("No emailed commands processed yet.")
            return
        for m in rows:
            click.echo(f"{localtime(m.processed_at)}  {m.status:13} {m.subject[:50]!r}  [{m.verification}]")
            for a in m.actions:
                click.echo(f"    {a.command:18} {a.job_ref:8} {a.outcome:20} ({a.source}) {a.detail[:70]}")
            if m.error:
                click.echo(f"    error: {m.error[:100]}")


# ---------------------------------------------------------------- Applications (Phase 6a)
def _answer_book(obj: Context):
    from app.services.applications import AnswerBook, AnswersError, load_answers
    from app.services.profile import get_profile

    cfg = obj.settings.app_config.applications
    try:
        answers = load_answers(obj.settings.project_root / cfg.answers_file)
    except AnswersError as exc:
        raise click.ClickException(str(exc)) from exc
    with session_scope(obj.session_factory) as session:
        profile = get_profile(session)
        if profile is None:
            raise click.ClickException("No profile in the database. Run: python -m app.cli import-profile")
        return AnswerBook.build(profile, answers, obj.settings.project_root)


def _browser(obj: Context, headed: bool, subdir: str = ""):
    from app.services.applications import ApplicationBrowser

    cfg = obj.settings.app_config.applications
    return ApplicationBrowser(headless=cfg.headless and not headed, timeout_seconds=cfg.page_timeout_seconds,
                              max_pages=cfg.max_pages, submit_wait_seconds=cfg.submit_wait_seconds,
                              screenshot_dir=obj.settings.project_root / cfg.screenshot_dir / subdir)


def _print_prepare(result) -> None:
    click.echo(f"Outcome: {result.outcome}  (pages: {result.pages}; stopped before: {result.submit_label or '-'})")
    if result.blocker:
        click.secho(f"Blocked: {result.blocker.detail}", fg="red")
    if result.error:
        click.secho(f"Error: {result.error}", fg="red")
    for f in result.fields:
        shown = f.shown or (f.value or "")
        click.echo(f"  p{f.page} {f.action:19} {f.label[:45]:45} {shown[:40]!r:42} {f.source}{'  ' + f.reason if f.reason else ''}")
    for path in result.screenshots:
        click.echo(f"Screenshot: {path}")


@cli.command("try-form")
@click.argument("url")
@click.option("--headed", is_flag=True, help="Show the browser window.")
@click.pass_obj
def try_form(obj: Context, url: str, headed: bool) -> None:
    """Fill a form with your data and STOP before submit. Records nothing, emails nothing.

    Use it on the local demo forms (tests/fixtures/forms/*.html) or to preview a real form.
    """
    from pathlib import Path

    if not url.startswith(("http://", "https://", "file://")):
        path = Path(url)
        if not path.exists():
            raise click.ClickException(f"{url} is not a URL or an existing file")
        url = path.resolve().as_uri()
    _print_prepare(_browser(obj, headed, "try").prepare(url, _answer_book(obj), tag="try"))


@cli.command("prepare-applications")
@click.option("--job", "jobs", multiple=True, help="Only these jobs (e.g. JOB-012); they must have an APPLY request.")
@click.option("--headed", is_flag=True, help="Show the browser window.")
@click.option("--no-email", is_flag=True, help="Don't send the review email.")
@click.pass_obj
def prepare_applications(obj: Context, jobs: tuple[str, ...], headed: bool, no_email: bool) -> None:
    """Prepare queued applications (fill forms, stop before submit) and email them for review."""
    from app.services.applications import ApplicationPreparer, AnswersError

    send = None
    if not no_email:
        if not obj.settings.authorised_email:
            raise click.ClickException("Set AUTHORISED_EMAIL in .env (or use --no-email).")
        send = _notification_sender(obj.settings, "prepare")
    preparer = ApplicationPreparer(obj.session_factory, obj.settings, _browser(obj, headed), send)
    with record_execution(obj.session_factory, "prepare_applications") as run:
        try:
            reports = preparer.run(_parse_job_ids(jobs) or None)
        except (ValueError, AnswersError) as exc:
            raise click.ClickException(str(exc)) from exc
        run.details = {"applications": [r.__dict__ for r in reports]}
        run.message = "; ".join(f"{r.job_ref} {r.status}" for r in reports) or "nothing queued"
    if not reports:
        click.echo("No queued application requests to prepare. (Reply APPLY JOB-xxx to a digest to queue one.)")
    for r in reports:
        line = f"  {r.job_ref}  {r.status:24} filled {r.filled}"
        if r.needs_input:
            line += f"; needs your input: {', '.join(r.needs_input)}"
        if r.detail:
            line += f"; {r.detail[:100]}"
        line += "; review email sent" if r.emailed else ""
        click.echo(line)


@cli.command("submit-approved")
@click.option("--dry-run", is_flag=True, help="Re-fill and verify against the approved review, but don't click submit.")
@click.option("--headed", is_flag=True, help="Show the browser window.")
@click.option("--no-email", is_flag=True, help="Don't send the result email.")
@click.pass_obj
def submit_approved(obj: Context, dry_run: bool, headed: bool, no_email: bool) -> None:
    """Submit applications you approved (APPROVE JOB-xxx), verifying first and confirming after."""
    from app.services.applications import AnswersError, ApplicationSubmitter

    send = inbox = None
    if not dry_run:
        if not no_email and not obj.settings.authorised_email:
            raise click.ClickException("Set AUTHORISED_EMAIL in .env (or use --no-email).")
        if not no_email:
            send = _notification_sender(obj.settings, "result")
        if obj.settings.app_config.applications.fill_email_security_codes:
            from app.services.commands import GmailInbox
            from app.services.email import GmailClient, GmailError

            g = obj.settings.app_config.gmail
            try:  # read-only: only to fetch a security code the site emails during submission
                client = GmailClient.connect(obj.settings.project_root / g.client_secret_path, g.scopes,
                                             _token_store(obj.settings), g.send_retries)
                inbox = GmailInbox(client.service)
            except GmailError as exc:
                click.echo(f"Gmail unavailable for security codes ({exc}); such sites will be left to you.")
    submitter = ApplicationSubmitter(obj.session_factory, obj.settings, _browser(obj, headed), send, inbox=inbox)
    task = "submit_approved_dry_run" if dry_run else "submit_approved"
    with record_execution(obj.session_factory, task) as run:
        try:
            reports = submitter.run(dry_run=dry_run)
        except (ValueError, AnswersError) as exc:
            raise click.ClickException(str(exc)) from exc
        run.details = {"applications": [r.__dict__ for r in reports]}
        run.message = "; ".join(f"{r.job_ref} {r.outcome}" for r in reports) or "nothing approved"
    if not reports:
        click.echo("No approved applications waiting. (Reply APPROVE JOB-xxx to a review email.)")
    for r in reports:
        line = f"  {r.job_ref}  {r.outcome:12} -> {r.status}"
        if r.confirmation_number:
            line += f"  reference {r.confirmation_number}"
        if r.detail:
            line += f"  ({r.detail[:120]})"
        line += "; result email sent" if r.emailed else ""
        click.echo(line)


@cli.command("monitor-applications")
@click.option("--no-gmail", is_flag=True, help="Only run the local recovery steps (no inbox, no email retries).")
@click.pass_obj
def monitor_applications(obj: Context, no_gmail: bool) -> None:
    """Status monitoring + error recovery (scheduled): crashed runs, interrupted submissions and
    preparations, failed emails, and employer confirmations for UNVERIFIED applications."""
    from app.services.commands import GmailInbox
    from app.services.email import GmailClient, GmailError
    from app.services.tracking import ApplicationMonitor

    s = obj.settings
    inbox = send = None
    if not no_gmail:
        g = s.app_config.gmail
        try:
            client = GmailClient.connect(s.project_root / g.client_secret_path, g.scopes, _token_store(s), g.send_retries)
            inbox, send = GmailInbox(client.service), client.send
        except GmailError as exc:
            click.echo(f"Gmail unavailable ({exc}); running the local recovery steps only.")
    with record_execution(obj.session_factory, "monitor_applications") as run:
        from app.models.activity import prune

        report = ApplicationMonitor(obj.session_factory, s, inbox, send).run(current_task_id=run.id)
        run.details = {k: (v.__dict__ if hasattr(v, "__dict__") else v) for k, v in report.__dict__.items()}
        run.details["activity_pruned"] = prune(obj.session_factory)  # Logs-page events older than 30 days
        run.message = (f"{len(report.confirmed)} confirmed, {len(report.still_unverified)} still unverified, "
                       f"{len(report.requeued)} re-queued, {len(report.interrupted_submissions)} interrupted, "
                       f"{report.stale_tasks} crashed runs closed")
    out = report.outbox
    for label, value in [
        ("Confirmed by the employer's email (now APPLIED)", ", ".join(report.confirmed)),
        ("Still unverified (check your inbox, or record-manual-application)", ", ".join(report.still_unverified)),
        ("Interrupted submissions (now UNVERIFIED; never resubmitted)", ", ".join(report.interrupted_submissions)),
        ("Interrupted preparations (queued again)", ", ".join(report.requeued)),
        ("Crashed task runs closed", str(report.stale_tasks) if report.stale_tasks else ""),
        ("Outbox", f"{out.sent} sent, {out.still_failing} still failing, gave up on {len(out.given_up)}" if out else ""),
        ("Skipped", "; ".join(report.skipped)),
    ]:
        if value:
            click.echo(f"{label}: {value}")
    click.echo("Done.")


@cli.command("show-history")
@click.argument("job_ref")
@click.pass_obj
def show_history(obj: Context, job_ref: str) -> None:
    """A job's application history: dates, attempts, evidence and every status change."""
    from app.models import Job
    from app.services.tracking import job_history
    from datetime import timezone
    from zoneinfo import ZoneInfo

    job_id = Job.parse_public_id(job_ref)
    if job_id is None:
        raise click.ClickException("Use the form JOB-012.")
    tz = ZoneInfo(obj.settings.app_config.app.timezone)

    def fmt(d):
        return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(tz).strftime("%d %b %Y %H:%M") if d else "-"

    with session_scope(obj.session_factory) as s:
        h = job_history(s, job_id)
        if h is None:
            raise click.ClickException(f"{job_ref.upper()} doesn't exist.")
        j = h.job
        click.echo(f"{j.public_id}  {j.title} at {j.company}")
        click.echo(f"  status: {j.status}")
        click.echo(f"  link: {j.url}")
        for label, d in [("discovered", h.discovered_at), ("shortlisted", h.shortlisted_at), ("emailed", h.emailed_at),
                         ("requested", h.requested_at), ("submitted", h.submitted_at)]:
            click.echo(f"  {label:12} {fmt(d)}")
        if h.confirmation:
            click.echo(f"  confirmation: {h.confirmation}" + (f"  (ref {h.confirmation_number})" if h.confirmation_number else ""))
        if h.error and j.status != "APPLIED":
            click.echo(f"  last problem: {h.error[:300]}")
        click.echo("Attempts:")
        for a in h.applications:
            click.echo(f"  #{a.attempt}  {a.status:22} prepared {fmt(a.prepared_at)}"
                       + (f", submitted {fmt(a.submitted_at)}" if a.submitted_at else ""))
        click.echo("Timeline:")
        for e in h.events:
            what = f"{e.entity}{' #' + str(e.attempt) if e.attempt else ''}: {e.from_status or '(new)'} -> {e.to_status}"
            click.echo(f"  {fmt(e.at)}  {what:55} [{e.actor}]" + (f"  {e.reason[:160]}" if e.reason else ""))


@cli.command("record-manual-application")
@click.argument("job_ref")
@click.option("--evidence", required=True, help='What proves it, e.g. "Zscaler confirmation email, 28 Nov".')
@click.option("--reference", default=None, help="Confirmation/reference number, if any.")
@click.pass_obj
def record_manual(obj: Context, job_ref: str, evidence: str, reference: str | None) -> None:
    """Record that YOU applied (or saw the confirmation yourself). Marks APPLIED, citing your evidence."""
    from app.db import utcnow
    from app.models import Job
    from app.services.tracking import record_manual_application

    job_id = Job.parse_public_id(job_ref)
    if job_id is None:
        raise click.ClickException("Use the form JOB-012.")
    with record_execution(obj.session_factory, "record_manual_application"), session_scope(obj.session_factory) as s:
        try:
            ref = record_manual_application(s, job_id, evidence, utcnow(), reference)
        except ValueError as exc:
            raise click.ClickException(str(exc)) from exc
    click.echo(f"{ref} recorded as APPLIED (evidence: {evidence}).")


def _run_steps(ctx: click.Context, steps: list[tuple[str, object, dict]]) -> None:
    """Run commands one after another; a failing step is reported and the next still runs.
    Exits non-zero if any step failed, so Task Scheduler's "Last Run Result" shows it."""
    failed = []
    for label, command, params in steps:
        click.echo(f"== {label}")
        try:
            ctx.invoke(command, **params)
        except click.ClickException as exc:
            failed.append(label)
            click.echo(f"   failed: {exc.format_message()}")
        except Exception as exc:  # noqa: BLE001 - keep going; the step's own run log has the traceback
            failed.append(label)
            logger.exception("Step %s failed", label)
            click.echo(f"   failed: {type(exc).__name__}: {exc}")
    if failed:
        raise click.ClickException("Failed step(s): " + ", ".join(failed))


@cli.command("import-naukri-alerts")
@click.option("--days", type=click.IntRange(1, 365), default=None, help="Read alerts from the last N days.")
@click.option("--dry-run", is_flag=True, help="Parse and evaluate, but save nothing.")
@click.pass_obj
def import_naukri_alerts(obj: Context, days: int | None, dry_run: bool) -> None:
    """Add jobs from your Naukri job-alert emails (read-only; Naukri.com is never visited)."""
    from app.services.commands import GmailInbox
    from app.services.email import GmailClient, GmailError
    from app.services.job_discovery import DiscoveryService, criteria_from_profile
    from app.services.job_discovery.naukri_alerts import NaukriAlertImporter
    from app.services.job_discovery.service import DiscoveryReport

    s = obj.settings
    cfg = s.app_config.naukri_alerts
    if not cfg.enabled and not days:
        click.echo("Naukri alerts are switched off (naukri_alerts.enabled in config.yaml).")
        return
    with session_scope(obj.session_factory) as session:
        profile = get_profile(session)
        if profile is None:
            raise click.ClickException("No profile in the database. Run: python -m app.cli import-profile")
        criteria = criteria_from_profile(profile, s.app_config.discovery)
    g = s.app_config.gmail
    try:
        client = GmailClient.connect(s.project_root / g.client_secret_path, g.scopes, _token_store(s), g.send_retries)
    except GmailError as exc:
        raise click.ClickException(str(exc)) from exc
    task = "import_naukri_alerts_dry_run" if dry_run else "import_naukri_alerts"
    with record_execution(obj.session_factory, task) as run:
        discovery = DiscoveryService(obj.session_factory, None, criteria)
        report = DiscoveryReport(dry_run=dry_run)
        try:
            out = NaukriAlertImporter(GmailInbox(client.service), discovery, days or cfg.lookback_days).run(report, dry_run)
        except GmailError as exc:
            raise click.ClickException(str(exc)) from exc
        r = out.result
        run.details = {"emails": out.emails, "untrusted": out.untrusted, "postings": out.postings,
                       "kept": r.kept, "new": r.new, "updated": r.updated, "duplicates": r.duplicates,
                       "skipped": r.skipped}
        run.message = f"{out.emails} alert email(s), {out.postings} jobs, {r.kept} matching, {r.new} new"
    click.echo(f"Naukri alert emails read: {out.emails} (last {days or cfg.lookback_days} days); jobs listed: {out.postings}")
    click.echo(f"Matching your preferences: {r.kept}  (new {r.new}, updated {r.updated}, already known {r.duplicates})"
               + ("  [dry run: nothing saved]" if dry_run else ""))
    if r.skipped:
        click.echo("Skipped: " + ", ".join(f"{k}={v}" for k, v in r.skipped.items()))
    for u in out.untrusted:
        click.secho(f"Ignored (not provably from Naukri): {u}", fg="yellow")
    if not out.emails:
        click.echo("No Naukri alerts found. Create job alerts for your target roles on Naukri so they reach this inbox.")


@cli.command("schedule-tasks")
@click.option("--install", "action", flag_value="install", help="Create/update the scheduled tasks.")
@click.option("--uninstall", "action", flag_value="uninstall", help="Remove them.")
@click.option("--show-xml", "action", flag_value="xml", help="Print the task definitions; change nothing.")
@click.option("--run", "run_name", type=click.Choice(["daily-search", "email-commands", "monitor", "email-watch"]),
              help="Start one task now through Task Scheduler (tests the real setup).")
@click.pass_obj
def schedule_tasks(obj: Context, action: str | None, run_name: str | None) -> None:
    """Windows Task Scheduler: status (default), --install, --uninstall, --show-xml, --run NAME."""
    from datetime import datetime

    from app.services import scheduler

    s = obj.settings
    try:
        if action == "xml":
            for spec in scheduler.task_specs(s):
                click.echo(f"---- {scheduler.full_name(s, spec)}")
                click.echo(scheduler.task_xml(s, spec, datetime.now()))
            return
        if action == "install":
            for name in scheduler.install(s, s.project_root / "data" / "private" / "tmp"):
                click.echo(f"installed {name}")
        elif action == "uninstall":
            removed = scheduler.uninstall(s)
            click.echo("\n".join(f"removed {n}" for n in removed) or "No tasks were installed.")
            return
        if run_name:
            scheduler.run_now(s, run_name)
            click.echo(f"started {run_name}; see the dashboard's Logs page or show-commands for the result")
    except scheduler.SchedulerError as exc:
        raise click.ClickException(str(exc)) from exc
    for t in scheduler.status(s):
        if not t.installed:
            click.echo(f"  {t.name:15} not installed  (python -m app.cli schedule-tasks --install)")
        else:
            click.echo(f"  {t.name:15} {t.status:8} next: {t.next_run:22} last: {t.last_run} {t.last_result}")


@cli.command("watch-replies")
@click.option("--once", is_flag=True, help="Check one time and exit (to try it out).")
@click.pass_obj
def watch_replies(obj: Context, once: bool) -> None:
    """Always-on (email-watch task): notice a new emailed command within seconds and start the
    usual reply run (run-replies) right away. The commands themselves are handled exactly as before."""
    import subprocess

    from app.services import scheduler
    from app.services.commands import GmailInbox
    from app.services.commands.watch import ReplyWatcher, reply_run_in_progress
    from app.services.email import GmailClient

    s = obj.settings
    if not s.authorised_email:
        raise click.ClickException("AUTHORISED_EMAIL is not set in .env; commands are only accepted from that address.")
    g, c = s.app_config.gmail, s.app_config.commands

    def connect():
        client = GmailClient.connect(s.project_root / g.client_secret_path, g.scopes, _token_store(s), g.send_retries)
        return GmailInbox(client.service)

    def busy() -> bool:
        return (reply_run_in_progress(obj.session_factory, s.app_config.tracking.stale_task_hours)
                or scheduler.is_running(s, "email-commands"))

    def trigger() -> str:
        try:
            scheduler.run_now(s, "email-commands")  # same task, same settings, never two at once (IgnoreNew)
            return "email-commands task"
        except scheduler.SchedulerError:
            # Task not installed (e.g. trying it from a terminal): run it here and wait for it to finish.
            subprocess.run([sys.executable, "-m", "app.cli", "--origin", "email-watcher", "run-replies"], cwd=s.project_root, check=False)
            return "run-replies, directly"

    watcher = ReplyWatcher(obj.session_factory, s.authorised_email, c.lookback_days, c.max_messages_per_run,
                           connect, trigger, busy, c.watch_every_seconds, tz_name=s.app_config.app.timezone)
    if once:
        try:
            new = watcher.poll_once()
        except Exception as exc:  # noqa: BLE001 - report it plainly
            raise click.ClickException(f"{type(exc).__name__}: {exc}") from exc
        click.echo(f"{len(new)} new reply(ies): started the reply run." if new else "No new replies.")
        return
    click.echo(f"Watching for your emailed commands every {c.watch_every_seconds}s (Ctrl+C to stop).")
    watcher.run()


@cli.command("run-daily")
@click.option("--dry-run", is_flag=True, help="Discover and preview without saving or emailing.")
@click.pass_context
def run_daily(ctx: click.Context, dry_run: bool) -> None:
    """Scheduled 09:00: discover jobs, score them, email the daily shortlist."""
    use_llm = ctx.obj.settings.app_config.schedule.daily_use_llm
    _run_steps(ctx, [
        ("Discover jobs", discover_jobs, {"tokens": (), "dry_run": dry_run}),
        *([("Jobs from your Naukri alerts", import_naukri_alerts, {"days": None, "dry_run": dry_run})]
          if ctx.obj.settings.app_config.naukri_alerts.enabled else []),
        ("Analyse jobs", analyse_jobs, {"jobs": (), "limit": None, "force": False, "no_llm": not use_llm,
                                        "dry_run": dry_run}),
        ("Send the daily email", send_daily_digest, {"dry_run": dry_run}),
    ])


@cli.command("run-replies")
@click.option("--dry-run", is_flag=True, help="Only read and decide; record, prepare and submit nothing.")
@click.pass_context
def run_replies(ctx: click.Context, dry_run: bool) -> None:
    """Scheduled every 15 min: act on your emailed commands, prepare requested applications,
    submit the ones you approved (each re-checked first)."""
    steps = [("Process your replies", process_replies, {"dry_run": dry_run})]
    if not dry_run:
        steps.append(("Prepare requested applications", prepare_applications,
                      {"jobs": (), "headed": False, "no_email": False}))
        if ctx.obj.settings.app_config.applications.submission_enabled:
            steps.append(("Submit approved applications", submit_approved,
                          {"dry_run": False, "headed": False, "no_email": False}))
    _run_steps(ctx, steps)


@cli.command("set-dashboard-password")
@click.password_option("--password", prompt="New dashboard password", confirmation_prompt=True)
@click.pass_obj
def set_dashboard_password(obj: Context, password: str) -> None:
    """Hash a dashboard password and store only the hash in .env."""
    if len(password) < 12:
        raise click.ClickException("Use at least 12 characters.")
    env_path = _env_file(obj.settings)
    # quote_mode="always" so the '$' characters in the hash survive dotenv parsing.
    set_key(str(env_path), "DASHBOARD_PASSWORD_HASH", generate_password_hash(password), quote_mode="always")
    click.echo("Password hash saved to .env. Restart the dashboard to apply.")


@cli.command("generate-secret-key")
@click.option("--force", is_flag=True, help="Replace an existing strong key (logs everyone out).")
@click.pass_obj
def generate_secret_key(obj: Context, force: bool) -> None:
    """Write a random FLASK_SECRET_KEY to .env."""
    current = obj.settings.secret_key
    if current not in INSECURE_SECRET_KEYS and len(current) >= 32 and not force:
        click.echo("A strong FLASK_SECRET_KEY already exists; use --force to replace it.")
        return
    set_key(str(_env_file(obj.settings)), "FLASK_SECRET_KEY", secrets.token_hex(32))
    click.echo("FLASK_SECRET_KEY written to .env.")


@cli.command("check-config")
@click.pass_obj
def check_config(obj: Context) -> None:
    """Report what is configured and what is still missing."""
    from app.services.health import config_checks

    click.echo(f"Environment:        {obj.settings.env}")
    for c in config_checks(obj.settings):
        status = click.style("OK     ", fg="green") if c.ok else click.style("MISSING", fg="red")
        click.echo(f"[{status}] {c.name}" + ("" if c.ok or not c.hint else f"  -> {c.hint}"))
        for w in c.warnings:
            click.secho(f"          {'' if w.startswith('ERROR') else 'WARNING: '}{w}",
                        fg="red" if w.startswith("ERROR") else "yellow")


def main() -> None:
    # Scheduled tasks run windowless (pythonw.exe): there is no console, so print to nowhere.
    # Everything that matters is in logs/app.log and the execution history.
    import os

    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    try:
        cli(standalone_mode=True)
    except Exception:  # pragma: no cover - last-resort guard for scheduled runs
        logger.exception("Unhandled error in CLI")
        sys.exit(1)


if __name__ == "__main__":
    main()
