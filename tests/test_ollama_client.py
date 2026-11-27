"""OllamaAnalyzer against a simulated Ollama server (httpx.MockTransport).

DEVELOPMENT TEST DATA ONLY: these responses are hand-written in Ollama's
/api/chat response shape. They prove our request and error handling, not the
local model's judgment, which is checked with the real server.
"""
import json

import httpx
import pytest

from app.services.ai_analysis import AnalysisFailed, AnalysisRetryable, LanguageAnalysisOutput
from app.services.ai_analysis.ollama_client import OllamaAnalyzer, is_local
from app.services.ai_analysis.prompts import PromptParts
from app.settings import OllamaProviderSection
from tests.analysis_helpers import sample_output

CFG = OllamaProviderSection()  # defaults: qwen2.5:3b, num_ctx 12288, temperature 0, seed 42
PROMPT = PromptParts(system="SYS", candidate="<candidate>C</candidate>", job="<job_posting>J</job_posting>")


def ok_body(content=None, **extra):
    body = {
        "model": "qwen2.5:3b", "done": True, "done_reason": "stop",
        "message": {"role": "assistant", "content": content if content is not None else sample_output().model_dump_json()},
        "prompt_eval_count": 4100, "eval_count": 900, "total_duration": 95_000_000_000,
    }
    body.update(extra)
    return body


def analyzer(handler, cfg=CFG):
    return OllamaAnalyzer(cfg, transport=httpx.MockTransport(handler))


def respond(status=200, body=None, text=None):
    def handler(request):
        if text is not None:
            return httpx.Response(status, text=text)
        return httpx.Response(status, json=body if body is not None else ok_body())
    return handler


def test_request_shape_and_success():
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=ok_body())

    result = analyzer(handler).analyse(PROMPT)
    body = seen["body"]
    assert seen["url"] == "http://127.0.0.1:11434/api/chat"
    assert body["model"] == "qwen2.5:3b" and body["stream"] is False
    assert body["format"] == LanguageAnalysisOutput.model_json_schema()  # grammar-constrained JSON
    assert body["options"] == {"num_ctx": 12288, "temperature": 0.0, "seed": 42}
    assert body["keep_alive"] == "10m"
    assert "think" not in body  # only sent when configured
    system, user = body["messages"]
    assert system["role"] == "system" and system["content"].startswith("SYS")
    assert '"contextual_similarities"' in system["content"]  # schema also stated in the prompt
    assert user["content"] == "<candidate>C</candidate>\n\n<job_posting>J</job_posting>"
    # Shared prefix (system + candidate) comes first, so Ollama can reuse its cache across jobs.
    assert result.output == sample_output()
    assert result.usage.input_tokens == 4100 and result.usage.output_tokens == 900
    assert result.duration_seconds == pytest.approx(95.0)


def test_think_flag_sent_when_configured():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=ok_body())

    analyzer(handler, OllamaProviderSection(model="qwen3:4b", think=False)).analyse(PROMPT)
    assert seen["think"] is False and seen["model"] == "qwen3:4b"


def test_local_model_is_free_and_identified():
    a = analyzer(respond())
    assert a.model_id == "ollama:qwen2.5:3b"
    assert a.estimate_cost(a.analyse(PROMPT).usage) == 0.0


def test_prompt_too_large_for_context_fails_before_calling():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=ok_body())

    small = OllamaProviderSection(num_ctx=2048)
    big = PromptParts(system="S", candidate="x" * 9000, job="y")
    with pytest.raises(AnalysisFailed, match="won't fit num_ctx=2048"):
        analyzer(handler, small).analyse(big)
    assert calls == []  # never sent: Ollama would have silently dropped part of the resume


def test_real_sized_prompt_fits_default_context():
    """System prompt + schema + ~5.7K-char resume block + 10K-char job must fit the default num_ctx."""
    from app.services.ai_analysis.prompts import SYSTEM_PROMPT

    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=ok_body())

    analyzer(handler).analyse(PromptParts(SYSTEM_PROMPT, "c" * 5800, "j" * 10000))
    assert len(calls) == 1


@pytest.mark.parametrize(
    "handler, error, match",
    [
        (respond(404, {"error": "model 'qwen2.5:3b' not found"}), AnalysisFailed, "ollama pull qwen2.5:3b"),
        (respond(500, {"error": "model requires more system memory (5.1 GiB) than is available"}),
         AnalysisFailed, "more system memory"),
        (respond(503, {"error": "server busy"}), AnalysisRetryable, "busy"),
        (respond(400, text="<html>bad</html>"), AnalysisFailed, "Ollama error 400"),
        (respond(body=ok_body(done_reason="length")), AnalysisFailed, "cut off"),
        (respond(body=ok_body(content="")), AnalysisFailed, "empty answer"),
        (respond(body=ok_body(content='{"job_title": "x"}')), AnalysisFailed, "did not match the schema"),
        (respond(body=ok_body(content="not json at all")), AnalysisFailed, "did not match the schema"),
        (respond(text="not json"), AnalysisFailed, "non-JSON"),
    ],
)
def test_error_responses(handler, error, match):
    with pytest.raises(error, match=match):
        analyzer(handler).analyse(PROMPT)


def test_failed_output_still_reports_usage():
    with pytest.raises(AnalysisFailed) as exc:
        analyzer(respond(body=ok_body(done_reason="length"))).analyse(PROMPT)
    assert exc.value.usage.output_tokens == 900


@pytest.mark.parametrize(
    "exc, match",
    [
        (httpx.ConnectError("refused"), "Start the Ollama app"),
        (httpx.ReadTimeout("slow"), "took longer than 900s"),
        (httpx.RemoteProtocolError("dropped"), "network error"),
    ],
)
def test_transport_errors_are_retryable(exc, match):
    def handler(request):
        raise exc

    with pytest.raises(AnalysisRetryable, match=match):
        analyzer(handler).analyse(PROMPT)


def test_installed_models():
    def handler(request):
        assert request.url.path == "/api/tags"
        return httpx.Response(200, json={"models": [{"name": "qwen2.5:3b"}, {"name": "llama3.2:latest"}]})

    assert analyzer(handler).installed_models() == ["qwen2.5:3b", "llama3.2:latest"]


def test_installed_models_when_server_down():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(AnalysisRetryable):
        analyzer(handler).installed_models()


@pytest.mark.parametrize("url, local", [
    ("http://127.0.0.1:11434", True), ("http://localhost:11434", True),
    ("http://192.168.1.20:11434", False), ("https://ollama.example.com", False),
])
def test_is_local(url, local):
    assert is_local(url) is local


@pytest.mark.parametrize("url", ["127.0.0.1:11434", "ftp://x", "http://a b", "http://host/path"])
def test_base_url_validation(url):
    with pytest.raises(ValueError):
        OllamaProviderSection(base_url=url)
