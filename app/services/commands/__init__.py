"""Module F: email command processing (read replies, verify, parse, act, reply, audit)."""
from app.services.commands.executor import CommandExecutor
from app.services.commands.inbox import GmailInbox, IncomingEmail, parse_gmail_message, verify_sender
from app.services.commands.parsing import Action, Command, ParseResult, Unclear, parse, strip_quoted
from app.services.commands.service import ProcessReport, ReplyProcessor

__all__ = [
    "Action",
    "Command",
    "CommandExecutor",
    "GmailInbox",
    "IncomingEmail",
    "ParseResult",
    "ProcessReport",
    "ReplyProcessor",
    "Unclear",
    "parse",
    "parse_gmail_message",
    "strip_quoted",
    "verify_sender",
]
