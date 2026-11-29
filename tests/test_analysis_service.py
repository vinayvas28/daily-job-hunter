"""Hybrid AnalysisService end to end: temp DB, fictional resume, fake model (no real calls)."""
import anthropic
import httpx2
import pytest
from click.testing import CliRunner
from sqlalchemy import select

from app.cli import Context, cli
from app.db import session_scope
from app.models import AnalysisEvidence, AnalysisStatus, Job, JobAnalysis, LlmStatus
from app.services.ai_analysis import PYTHON_ONLY, AnalysisService, current_analysis, load_candidate
from app.services.ai_analysis.claude_client import ClaudeAnalyzer
from app.services.profile import load_profile_file, upsert_profile
from app.settings import AnalysisSection, AnthropicProviderSection
from tests.analysis_helpers import FakeAnthropic, fake_response, make_text_pdf, sample_output

CFG = AnalysisSection(max_jobs_per_run=10)
CLAUDE = AnthropicProviderSection()  # the fake client stands in for any model provider
POSTING = "What you'll bring\n- Strong SQL and Linux skills\n- 2+ years of experience\nResponsibilities\n- Help customers"


@pytest.fixture
def candidate_setup(tmp_path, session_factory, profile_dict, write_profile):
    resume = make_text_pdf(tmp_path / "resume.pdf")
    profile_dict["resume_path"] = str(resume)
    with session_scope(session_factory) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict)))
    return resume


def _add_jobs(factory, n, description=POSTING, **extra):
    ids = []
    with session_scope(factory) as s:
        for i in range(n):
            job = Job(source="greenhouse", board_token="x", external_id=f"e{i}", url=f"https://x.test/{i}",
                      dedup_key=f"x|{i}", company="Example Co", title=f"Technical Support Engineer {i}",
                      location="Pune", location_category="india", preferred_location_rank=0,
                      matched_role="Technical Support Engineer", role_priority="primary",
                      description=description, locations=["Pune"], alternate_locations=[], **extra)
            s.add(job)
            s.flush()
            ids.append(job.id)
    return ids


def _service(factory, *responses, cfg=CFG):
    fake = FakeAnthropic(*responses)
    return AnalysisService(factory, ClaudeAnalyzer(CLAUDE, client=fake), cfg), fake


def _ctx(factory, settings, cfg=CFG):
    return load_candidate(factory, settings.project_root, cfg)


def _rows(factory):
    with session_scope(factory) as s:
        return s.scalars(select(JobAnalysis).order_by(JobAnalysis.id)).all()


def test_candidate_context(session_factory, candidate_setup, settings):
    ctx = _ctx(session_factory, settings)
    assert "test.candidate@example.com" not in ctx.block and "Test Candidate" not in ctx.block
    assert {"Python", "SQL", "Docker", "ServiceNow", "Log analysis"} <= set(ctx.facts.skills)
    assert ctx.facts.skills["SQL"].source == "resume"
    assert ctx.facts.total_years == 1.5 and ctx.facts.degree_level == 1


def test_python_scores_and_stores_evidence(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 2)
    service, fake = _service(session_factory)
    report = service.run(_ctx(session_factory, settings))
    assert report.analysed == 2 and report.llm_ok == 2 and len(fake.messages.calls) == 2

    with session_scope(session_factory) as s:
        row = s.scalars(select(JobAnalysis)).first()
        assert row.status == AnalysisStatus.OK and row.llm_status == LlmStatus.OK
        assert row.scoring_version and 0 <= row.overall_score <= 100 and 0 < row.coverage <= 1
        assert row.missing_skills == ["Linux"] and "SQL (required)" in row.strengths
        assert row.required_experience == "2+ years of experience"
        assert row.education_requirements == "Not specified"
        ev = {e.requirement: e for e in row.evidence}
        assert ev["SQL"].status == "MATCHED" and ev["SQL"].candidate_source == "resume"
        assert ev["Linux"].status == "MISSING" and ev["Linux"].job_source == "job posting: requirements section"
        assert ev["Degree"].status == "NOT_SPECIFIED"
        for e in row.evidence:
            assert e.confidence > 0 and e.job_source
        assert row.summary == "Front-line support for customers."  # model text stored separately


def test_python_only_mode(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 3)
    report = AnalysisService(session_factory, None, CFG).run(_ctx(session_factory, settings))
    assert report.analysed == 3
    rows = _rows(session_factory)
    assert {r.llm_status for r in rows} == {LlmStatus.SKIPPED} and {r.model for r in rows} == {PYTHON_ONLY}
    assert all(r.overall_score is not None for r in rows)


def test_second_run_analyses_nothing(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 2)
    ctx = _ctx(session_factory, settings)
    _service(session_factory)[0].run(ctx)
    service, fake = _service(session_factory)
    assert service.run(ctx).analysed == 0 and fake.messages.calls == []


def test_changed_candidate_or_scoring_makes_results_stale(session_factory, candidate_setup, settings,
                                                          profile_dict, write_profile):
    _add_jobs(session_factory, 1)
    _service(session_factory)[0].run(_ctx(session_factory, settings))
    profile_dict["total_experience_years"] = 3.0
    with session_scope(session_factory) as s:
        upsert_profile(s, load_profile_file(write_profile(profile_dict, "v2.yaml")))
    assert _service(session_factory)[0].run(_ctx(session_factory, settings)).analysed == 1
    new_cfg = CFG.model_copy(update={"scoring": CFG.scoring.model_copy(
        update={"weights": {**CFG.scoring.weights, "location": 30}})})
    assert _service(session_factory, cfg=new_cfg)[0].run(_ctx(session_factory, settings, new_cfg)).analysed == 1


def test_model_unavailable_keeps_score_and_retries_text_next_run(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 1)
    ctx = _ctx(session_factory, settings)
    overloaded = anthropic.OverloadedError(
        message="overloaded", body=None,
        response=httpx2.Response(529, request=httpx2.Request("POST", "https://api.anthropic.com")))
    report = _service(session_factory, overloaded)[0].run(ctx)
    assert report.analysed == 1 and report.llm_pending == 1
    [row] = _rows(session_factory)
    assert row.overall_score is not None and row.llm_status == LlmStatus.PENDING  # verified score stored anyway
    # Next run redoes the job because its text part is pending.
    report = _service(session_factory)[0].run(ctx)
    assert report.analysed == 1 and report.llm_ok == 1
    with session_scope(session_factory) as s:
        assert current_analysis(s, row.job_id).llm_status == LlmStatus.OK


def test_model_failure_and_refusal_are_recorded_not_retried(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 2)
    ctx = _ctx(session_factory, settings)
    truncated = fake_response(sample_output(), stop_reason="max_tokens")
    refused = fake_response(None, stop_reason="refusal", category="cyber")
    report = _service(session_factory, truncated, refused)[0].run(ctx)
    assert (report.analysed, report.llm_failed, report.llm_refused) == (2, 1, 1)
    assert {r.llm_status for r in _rows(session_factory)} == {LlmStatus.FAILED, LlmStatus.REFUSED}
    assert all(r.overall_score is not None for r in _rows(session_factory))
    assert _service(session_factory)[0].run(ctx).analysed == 0  # same inputs -> same outcome, not repeated


def test_python_bug_is_recorded_and_batch_continues(session_factory, candidate_setup, settings, monkeypatch):
    _add_jobs(session_factory, 2)
    import app.services.ai_analysis.service as svc

    real = svc.extract_requirements
    calls = {"n": 0}

    def flaky(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ValueError("boom")
        return real(*args, **kwargs)

    monkeypatch.setattr(svc, "extract_requirements", flaky)
    report = AnalysisService(session_factory, None, CFG).run(_ctx(session_factory, settings))
    assert (report.analysed, report.failed) == (1, 1)
    failed = [r for r in _rows(session_factory) if r.status == AnalysisStatus.FAILED]
    assert failed and "ValueError: boom" in failed[0].error


def test_model_call_cap(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 5)
    capped = AnalysisSection(max_jobs_per_run=2)
    service, fake = _service(session_factory, cfg=capped)
    report = service.run(_ctx(session_factory, settings, capped), limit=50)
    assert len(fake.messages.calls) == 2 and report.skipped_over_limit == 3


def test_inactive_jobs_are_not_analysed(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 2, is_active=False)
    assert _service(session_factory)[0].run(_ctx(session_factory, settings)).analysed == 0


def test_legacy_llm_scored_rows_are_ignored(session_factory, candidate_setup, settings):
    [job_id] = _add_jobs(session_factory, 1)
    with session_scope(session_factory) as s:
        s.add(JobAnalysis(job_id=job_id, status="OK", model="ollama:qwen2.5:3b", rubric_version="2026-11-27.1",
                          candidate_hash="old", overall_score=40))
    with session_scope(session_factory) as s:
        assert current_analysis(s, job_id) is None
    assert _service(session_factory)[0].run(_ctx(session_factory, settings)).analysed == 1


def test_deleting_an_analysis_deletes_its_evidence(session_factory, candidate_setup, settings):
    _add_jobs(session_factory, 1)
    AnalysisService(session_factory, None, CFG).run(_ctx(session_factory, settings))
    with session_scope(session_factory) as s:
        s.delete(s.scalars(select(JobAnalysis)).one())
    with session_scope(session_factory) as s:
        assert s.query(AnalysisEvidence).count() == 0


# ---- CLI (no real model calls)

def _cli_ctx(settings, factory):
    c = Context(settings)
    c._factory = factory
    return c


def _with_analysis(settings, **changes):
    from dataclasses import replace

    cfg = settings.app_config
    return replace(settings, app_config=cfg.model_copy(update={"analysis": cfg.analysis.model_copy(update=changes)}))


def test_default_provider_is_local_ollama(settings):
    assert settings.app_config.analysis.provider == "ollama" and settings.app_config.analysis.use_llm


def test_cli_anthropic_provider_requires_api_key(settings, session_factory, candidate_setup):
    _add_jobs(session_factory, 1)
    s = _with_analysis(settings, provider="anthropic")
    result = CliRunner().invoke(cli, ["analyse-jobs"], obj=_cli_ctx(s, session_factory))
    assert result.exit_code == 1 and "ANTHROPIC_API_KEY is not set" in result.output


def test_cli_ollama_not_running_still_scores(settings, session_factory, candidate_setup):
    from app.settings import OllamaProviderSection

    _add_jobs(session_factory, 1)
    s = _with_analysis(settings, ollama=OllamaProviderSection(base_url="http://127.0.0.1:9"))
    result = CliRunner().invoke(cli, ["analyse-jobs"], obj=_cli_ctx(s, session_factory))
    assert result.exit_code == 0, result.output
    assert "text: PENDING" in result.output and "Start the Ollama app" in result.output
    [row] = _rows(session_factory)
    assert row.overall_score is not None and row.llm_status == LlmStatus.PENDING


def test_cli_no_llm_and_show_analysis(settings, session_factory, candidate_setup):
    [job_id] = _add_jobs(session_factory, 1)
    ctx = _cli_ctx(settings, session_factory)
    result = CliRunner().invoke(cli, ["analyse-jobs", "--no-llm"], obj=ctx)
    assert result.exit_code == 0, result.output and "text: SKIPPED" in result.output
    shown = CliRunner().invoke(cli, ["show-analysis", f"JOB-{job_id:03d}"], obj=ctx)
    assert shown.exit_code == 0, shown.output
    assert "Python-verified" in shown.output and "MISSING" in shown.output and "Linux" in shown.output
    assert "does not affect the score" in shown.output


def test_cli_dry_run_makes_no_calls(settings, session_factory, candidate_setup):
    _add_jobs(session_factory, 2)
    result = CliRunner().invoke(cli, ["analyse-jobs", "--dry-run"], obj=_cli_ctx(settings, session_factory))
    assert result.exit_code == 0, result.output
    assert "Would analyse 2 job(s)" in result.output and "ollama:qwen2.5:3b" in result.output
    assert _rows(session_factory) == []


def test_cli_rejects_bad_job_id(settings, session_factory, candidate_setup):
    result = CliRunner().invoke(cli, ["show-analysis", "7"], obj=_cli_ctx(settings, session_factory))
    assert result.exit_code == 1 and "not a job ID" in result.output


def _notes(factory):
    from app.models import ActivityEvent

    with session_scope(factory) as s:
        return [e.message for e in s.scalars(select(ActivityEvent).where(ActivityEvent.kind == "analysing")
                                             .order_by(ActivityEvent.id))]


def test_python_only_run_notes_one_line_not_one_per_job(session_factory, candidate_setup, settings):
    from app.models import record_execution

    _add_jobs(session_factory, 3)
    with record_execution(session_factory, "analyse_jobs"):
        AnalysisService(session_factory, None, CFG).run(_ctx(session_factory, settings))
    assert _notes(session_factory) == ["Scoring 3 jobs (verified scores, no AI text)"]


def test_model_run_notes_each_job(session_factory, candidate_setup, settings):
    from app.models import record_execution

    _add_jobs(session_factory, 2)
    service, _fake = _service(session_factory)
    with record_execution(session_factory, "analyse_jobs"):
        service.run(_ctx(session_factory, settings))
    msgs = _notes(session_factory)
    assert len(msgs) == 2 and "1 of 2" in msgs[0] and "2 of 2" in msgs[1]
