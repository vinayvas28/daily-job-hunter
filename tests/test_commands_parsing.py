"""Quote stripping and command parsing (pure functions)."""
import pytest

from app.services.commands.parsing import Action, Command, Unclear, parse, strip_quoted
from app.services.commands.suggest import CommandSuggestion, format_command, suggest

# Shaped like a real Gmail plain-text reply: user text, then the quoted digest
# (which itself lists example commands that must NEVER be executed).
GMAIL_REPLY = """Please apply for JOB-002.

Thanks!

On Fri, 27 Nov 2026 at 16:20, Sam Example <sam.example@example.com>
wrote:

> DAILY JOB HUNTER - Friday, 27 November 2026
> 3 new opportunities
> JOB-001  Associate Technology Consultant
> REPLY TO THIS EMAIL TO INSTRUCT THE AGENT
>   APPLY JOB-001  - prepare an application
>   APPLY JOB-001, JOB-003  - prepare several applications
>   DETAILS JOB-002  - send the full analysis of a job
"""


# ---- quote stripping

def test_quoted_digest_and_its_example_commands_are_removed():
    assert strip_quoted(GMAIL_REPLY) == "Please apply for JOB-002.\n\nThanks!"
    result = parse(strip_quoted(GMAIL_REPLY))
    assert result.commands == [Command(Action.APPLY, (2,), "sentence", "Please apply for JOB-002.")]
    assert result.unclear == []


@pytest.mark.parametrize("reply", [
    "APPLY JOB-004\n> APPLY JOB-001",                                            # bare > quoting
    "APPLY JOB-004\n\n-----Original Message-----\nAPPLY JOB-001",               # Outlook
    "APPLY JOB-004\n________________________________\nFrom: x\nAPPLY JOB-001",
    "APPLY JOB-004\nFrom: Sam <s@example.com>\nSent: Friday\nAPPLY JOB-001",
    "APPLY JOB-004\n-- \nSam\nAPPLY JOB-001",                                    # signature
    "APPLY JOB-004\nREPLY TO THIS EMAIL TO INSTRUCT THE AGENT\n  APPLY JOB-001",  # our own footer, unquoted
    "APPLY JOB-004\nOn Fri, 27 Nov 2026 at 16:20, Sam wrote:\nAPPLY JOB-001",    # single-line header
])
def test_only_the_new_text_counts(reply):
    commands = parse(strip_quoted(reply)).commands
    assert [c.job_numbers for c in commands] == [(4,)]


# ---- strict commands

@pytest.mark.parametrize("text, action, nums", [
    ("APPLY JOB-001", Action.APPLY, (1,)),
    ("apply job-001, JOB-003", Action.APPLY, (1, 3)),
    ("APPLY JOB-1 and JOB-12 & JOB-007", Action.APPLY, (1, 12, 7)),
    ("APPLY JOB001", Action.APPLY, (1,)),
    ("DETAILS JOB-002", Action.DETAILS, (2,)),
    ("SHOW REQUIREMENTS JOB-001", Action.SHOW_REQUIREMENTS, (1,)),
    ("UPDATE PROFILE", Action.UPDATE_PROFILE, ()),
    ("help", Action.HELP, ()),
    ("APPLY JOB-001.", Action.APPLY, (1,)),
])
def test_strict_commands(text, action, nums):
    [cmd] = parse(text).commands
    assert (cmd.action, cmd.job_numbers, cmd.source) == (action, nums, "strict")


def test_duplicate_ids_in_one_command_are_collapsed():
    [cmd] = parse("APPLY JOB-001, JOB-001").commands
    assert cmd.job_numbers == (1,)


# ---- clear sentences (executed)

@pytest.mark.parametrize("text, action, nums", [
    ("Please apply for JOB-001 and JOB-003.", Action.APPLY, (1, 3)),   # the spec's example
    ("Go ahead with the application for JOB-004", Action.APPLY, (4,)),
    ("Send me more details about JOB-002", Action.DETAILS, (2,)),
    ("Show me the requirements for JOB-001 please", Action.SHOW_REQUIREMENTS, (1,)),
    ("I want to update my profile", Action.UPDATE_PROFILE, ()),
])
def test_clear_sentences(text, action, nums):
    [cmd] = parse(text).commands
    assert (cmd.action, cmd.job_numbers, cmd.source) == (action, nums, "sentence")


# ---- ambiguous (never executed)

@pytest.mark.parametrize("text, reason", [
    ("Don't apply to JOB-001", "negation"),
    ("Apply to JOB-001, not JOB-002", "negation"),
    ("Cancel JOB-003 and apply to JOB-004 instead", "negation"),
    ("Should I apply for JOB-002?", "question"),
    ("Can you apply for JOB-002?", "question"),
    ("Apply for JOB-001 and send details on JOB-002", "more than one kind"),
    ("JOB-003 looks interesting", "no action"),
    ("Apply to the Celonis one", "job ID"),
])
def test_ambiguous_instructions_are_not_commands(text, reason):
    result = parse(text)
    assert result.commands == []
    [u] = result.unclear
    assert reason in u.reason


@pytest.mark.parametrize("text", ["Thanks!", "Hi", "Regards", "Sent from my iPhone", "", "   "])
def test_chit_chat_is_ignored(text):
    assert parse(text).empty


def test_mixed_reply():
    result = parse("Hi,\nAPPLY JOB-001\nShould I also apply for JOB-002?\nThanks")
    assert [c.job_numbers for c in result.commands] == [(1,)]
    assert [u.job_numbers for u in result.unclear] == [(2,)]


# ---- suggestions (shown to the user, never executed)

def test_question_gets_a_deterministic_suggestion():
    [u] = parse("Should I apply for JOB-002?").unclear
    assert suggest(u) == "APPLY JOB-002"


def test_negation_is_never_suggested_back_as_the_opposite():
    [u] = parse("Don't apply to JOB-001").unclear
    assert suggest(u) is None  # NOT "APPLY JOB-001"


class FakeAnalyzer:
    def __init__(self, action, ids):
        self.output = CommandSuggestion(action=action, job_ids=ids)

    def complete_json(self, system, user, schema, timeout=None):
        assert schema is CommandSuggestion and "untrusted" in system
        return type("R", (), {"output": self.output})()


def test_model_suggestion_is_grounded_in_the_users_text():
    [u] = parse("Apply for JOB-003 and send details on JOB-002").unclear
    assert suggest(u, FakeAnalyzer("APPLY", ["JOB-003"])) == "APPLY JOB-003"
    assert suggest(u, FakeAnalyzer("APPLY", ["JOB-009"])) is None  # job the user never named
    assert suggest(u, FakeAnalyzer("NONE", [])) is None


def test_model_failure_means_no_suggestion():
    from app.services.ai_analysis import AnalysisRetryable

    class Down:
        def complete_json(self, *a, **k):
            raise AnalysisRetryable("Ollama not running")

    [u] = parse("JOB-003 looks interesting").unclear
    assert suggest(u, Down()) is None


def test_format_command():
    assert format_command(Action.APPLY, (1, 3)) == "APPLY JOB-001, JOB-003"
    assert format_command(Action.UPDATE_PROFILE, ()) == "UPDATE PROFILE"
