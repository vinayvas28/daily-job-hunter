"""Helpers for analysis tests.

DEVELOPMENT TEST DATA ONLY: fictional resume and canned Claude responses.
These prove our request-building, error handling and storage, not Claude's
judgment. Real-API behaviour is verified separately with a real key.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.services.ai_analysis.schema import LanguageAnalysisOutput

FICTIONAL_RESUME_LINES = [
    "Test Candidate",
    "Pune, India",
    "+91-9000000000 | test.candidate@example.com | linkedin.com/in/test-candidate-123",
    "SUMMARY",
    "Support engineer with 1.5 years of experience troubleshooting production systems using SQL and Python.",
    "EXPERIENCE",
    "Support Engineer, Example Corp, Jul 2024 - Present",
    "- Resolved customer incidents by analysing application logs and SQL data.",
    "- Wrote Python scripts to automate routine checks.",
    "EDUCATION",
    "B.Tech in Computer Science, Example Institute, 2020 - 2024",
    "SKILLS",
    "Python, SQL, Docker, Git, ServiceNow, log analysis",
]


def make_text_pdf(path: Path, lines: list[str] = FICTIONAL_RESUME_LINES) -> Path:
    """Write a minimal, valid one-page PDF containing the given text lines."""
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    ops = ["BT", "/F1 10 Tf", "12 TL", "50 780 Td"]
    for line in lines:
        ops += [f"({esc(line)}) Tj", "T*"]
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))
    return path


def sample_output(responsibilities=None, similarities=None, summary="Front-line support for customers.") -> LanguageAnalysisOutput:
    """A well-behaved language-model answer about the fictional support job used in tests."""
    return LanguageAnalysisOutput.model_validate({
        "summary": summary,
        "responsibilities": responsibilities if responsibilities is not None else ["Help customers resolve issues"],
        "contextual_similarities": similarities if similarities is not None else [{
            "job_aspect": "Help customers",
            "candidate_experience": "Resolved customer incidents by analysing application logs",
            "explanation": "Both involve diagnosing customer problems from logs.",
        }],
    })


def fake_response(output=None, stop_reason="end_turn", usage=None, category=None, request_id="req_test"):
    return SimpleNamespace(
        stop_reason=stop_reason,
        parsed_output=output,
        stop_details=SimpleNamespace(category=category) if stop_reason == "refusal" else None,
        usage=usage or SimpleNamespace(input_tokens=1000, output_tokens=800,
                                       cache_read_input_tokens=3000, cache_creation_input_tokens=0),
        _request_id=request_id,
    )


class FakeMessages:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, BaseException):
            raise item
        return item


class FakeAnthropic:
    def __init__(self, *responses):
        self.messages = FakeMessages(responses or [fake_response(sample_output())])
