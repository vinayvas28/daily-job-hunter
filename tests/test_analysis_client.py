"""ClaudeAnalyzer: request shape and every failure path (fake SDK client, no API calls)."""
import anthropic
import httpx2
import pydantic
import pytest

from app.services.ai_analysis.claude_client import ClaudeAnalyzer
from app.services.ai_analysis import (
    AnalysisFailed,
    AnalysisRefused,
    AnalysisRetryable,
    ConfigurationError,
    LanguageAnalysisOutput,
)
from app.services.ai_analysis.prompts import PromptParts
from app.settings import AnthropicProviderSection
from tests.analysis_helpers import FakeAnthropic, fake_response, sample_output

CFG = AnthropicProviderSection(model="claude-haiku-5-5", effort="medium", max_tokens=16000)
PROMPT = PromptParts(system="SYS", candidate="<candidate>C</candidate>", job="<job_posting>J</job_posting>")


def _api_error(cls, status):
    request = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    response = httpx2.Response(status, request=request, headers={"request-id": "req_err"})
    return cls(message=f"status {status}", response=response, body=None)


def test_request_shape():
    fake = FakeAnthropic()
    result = ClaudeAnalyzer(CFG, client=fake).analyse(PROMPT)
    [call] = fake.messages.calls
    assert call["model"] == "claude-haiku-5-5"
    assert call["max_tokens"] == 16000
    assert call["thinking"] == {"type": "adaptive"}
    assert call["output_config"] == {"effort": "medium"}
    assert call["output_format"] is LanguageAnalysisOutput
    assert "temperature" not in call  # Haiku 5.5 rejects non-default sampling params
    candidate_block, job_block = call["messages"][0]["content"]
    assert candidate_block["cache_control"] == {"type": "ephemeral"}  # shared prefix is cached
    assert "cache_control" not in job_block                           # per-job part is not
    assert call["messages"][-1]["role"] == "user"                     # no assistant prefill
    assert result.usage.cache_read_tokens == 3000 and result.request_id == "req_test"


def test_missing_api_key_is_a_clear_configuration_error():
    with pytest.raises(ConfigurationError, match="ANTHROPIC_API_KEY"):
        ClaudeAnalyzer(CFG, api_key=None)


def test_refusal_is_detected_before_reading_content():
    fake = FakeAnthropic(fake_response(None, stop_reason="refusal", category="general_harms"))
    with pytest.raises(AnalysisRefused, match="general_harms") as exc:
        ClaudeAnalyzer(CFG, client=fake).analyse(PROMPT)
    assert exc.value.usage.output_tokens == 800  # tokens were still billed and are recorded


def test_truncation_is_a_failure_not_a_partial_result():
    fake = FakeAnthropic(fake_response(sample_output(), stop_reason="max_tokens"))
    with pytest.raises(AnalysisFailed, match="max_tokens"):
        ClaudeAnalyzer(CFG, client=fake).analyse(PROMPT)


def test_missing_parsed_output():
    with pytest.raises(AnalysisFailed, match="no structured output"):
        ClaudeAnalyzer(CFG, client=FakeAnthropic(fake_response(None))).analyse(PROMPT)


def test_schema_mismatch_from_sdk_becomes_failure():
    try:
        LanguageAnalysisOutput.model_validate({"job_title": 1})
    except pydantic.ValidationError as err:
        validation_error = err
    with pytest.raises(AnalysisFailed, match="did not match schema"):
        ClaudeAnalyzer(CFG, client=FakeAnthropic(validation_error)).analyse(PROMPT)


@pytest.mark.parametrize(
    "error, expected",
    [
        (_api_error(anthropic.RateLimitError, 429), AnalysisRetryable),
        (_api_error(anthropic.InternalServerError, 500), AnalysisRetryable),
        (_api_error(anthropic.OverloadedError, 529), AnalysisRetryable),
        (anthropic.APIConnectionError(request=httpx2.Request("POST", "https://x")), AnalysisRetryable),
        (anthropic.APITimeoutError(request=httpx2.Request("POST", "https://x")), AnalysisRetryable),
        (_api_error(anthropic.BadRequestError, 400), AnalysisFailed),
        (_api_error(anthropic.AuthenticationError, 401), AnalysisFailed),
        (_api_error(anthropic.PermissionDeniedError, 403), AnalysisFailed),
        (_api_error(anthropic.NotFoundError, 404), AnalysisFailed),
    ],
)
def test_api_errors_are_classified(error, expected):
    with pytest.raises(expected):
        ClaudeAnalyzer(CFG, client=FakeAnthropic(error)).analyse(PROMPT)


def test_non_retryable_error_keeps_request_id():
    with pytest.raises(AnalysisFailed) as exc:
        ClaudeAnalyzer(CFG, client=FakeAnthropic(_api_error(anthropic.BadRequestError, 400))).analyse(PROMPT)
    assert exc.value.request_id == "req_err"


def test_cost_estimate():
    from app.services.ai_analysis import Usage
    from app.settings import PricingSection

    usage = Usage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000, cache_write_tokens=1_000_000)
    p = PricingSection(input_per_mtok=0.10, output_per_mtok=0.50, cache_read_multiplier=0.1, cache_write_multiplier=1.25)
    analyzer = ClaudeAnalyzer(AnthropicProviderSection(pricing=p), client=FakeAnthropic())
    assert analyzer.estimate_cost(usage) == pytest.approx(0.10 + 0.50 + 0.01 + 0.125)
    assert analyzer.model_id == "claude-haiku-5-5"
