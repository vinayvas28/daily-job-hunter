"""Command-line entry point: ``python -m app.cli <command>``.

Every scheduled task will be a command here, so Task Scheduler runs a short
process that exits with a meaningful code. It never depends on a running
Flask server or an open editor.
"""
from __future__ import annotations

import logging
import secrets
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
@click.pass_context
def cli(ctx: click.Context) -> None:
    """Daily Job Hunter management commands."""
    if ctx.obj is not None:  # tests inject a Context
        return
    try:
        settings = load_settings()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    configure_logging(settings.log_dir, settings.log_level)
    ctx.obj = Context(settings)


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
    s = obj.settings
    ok = lambda b: click.style("OK     ", fg="green") if b else click.style("MISSING", fg="red")  # noqa: E731
    click.echo(f"Environment:        {s.env}")
    click.echo(f"[{ok((s.project_root / '.env').exists())}] .env file")
    click.echo(f"[{ok(s.secret_key not in INSECURE_SECRET_KEYS and len(s.secret_key) >= 32)}] FLASK_SECRET_KEY")
    click.echo(f"[{ok(bool(s.dashboard_password_hash))}] DASHBOARD_PASSWORD_HASH")
    click.echo(f"[{ok(s.profile_path.exists())}] Profile file ({s.profile_path.relative_to(s.project_root) if s.profile_path.is_relative_to(s.project_root) else s.profile_path})")
    if s.profile_path.exists():
        try:
            data = load_profile_file(s.profile_path)
            for warning in check_profile(data, s.project_root).warnings:
                click.secho(f"          WARNING: {warning}", fg="yellow")
        except ProfileError as exc:
            click.secho(f"          ERROR: {exc}", fg="red")


def main() -> None:
    try:
        cli(standalone_mode=True)
    except Exception:  # pragma: no cover - last-resort guard for scheduled runs
        logger.exception("Unhandled error in CLI")
        sys.exit(1)


if __name__ == "__main__":
    main()
