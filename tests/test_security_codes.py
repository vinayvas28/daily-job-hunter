"""Reading the emailed security code: only from the right, authenticated, NEW email."""
from datetime import datetime, timedelta, timezone

import pytest

from app.services.commands.inbox import IncomingEmail
from app.services.tracking.security_codes import SecurityCodeReader, extract_code

CLICK = datetime(2026, 11, 27, 16, 21, 0, tzinfo=timezone.utc)
ME = "sam@example.com"
AUTH = "mx.google.com; dkim=pass header.i=@us.greenhouse-mail.io; spf=pass; dmarc=pass"
# The real Greenhouse email (code changed)
BODY = ("Copy and paste this code into the security code field on your application:\n# 51840627\n\n"
        "After you enter the code, resubmit your application.\n\n© 2026 Greenhouse\n"
        "18 West 18th Street, 11th Floor, New York, NY 10011, USA")


def mail(gid="g1", subject="Security code for your application to GitLab", text=BODY,
         sender="no-reply@us.greenhouse-mail.io", received=CLICK + timedelta(seconds=7), auth=AUTH, labels=("INBOX",)):
    return IncomingEmail(gid, "t", sender, subject, "<m>", "", received, labels, auth, False, text)


def test_real_greenhouse_format():
    assert extract_code(mail(), "GitLab", CLICK, ME) == ("51840627", 'from "Security code for your application to GitLab"')


@pytest.mark.parametrize("change, why", [
    (dict(received=CLICK - timedelta(minutes=5)), "older than this submission"),       # an earlier attempt's code
    (dict(sender="no-reply@phish.example"), "not a job-application system"),
    (dict(auth="dkim=fail; spf=fail"), "could not authenticate"),
    (dict(subject="Security code for your application to Zscaler"), "doesn't name the company"),
    (dict(text="Your security code is ready. See the portal."), "no code found"),       # words only, no digits
    (dict(sender=ME, labels=("SENT",)), "sent by you"),
])
def test_anything_doubtful_is_ignored(change, why):
    code, reason = extract_code(mail(**change), "GitLab", CLICK, ME)
    assert code is None and why in reason


class Inbox:
    def __init__(self, batches):
        self.batches, self.queries = list(batches), []

    def search(self, query, limit=10):
        self.queries.append(query)
        current = self.batches.pop(0) if len(self.batches) > 1 else self.batches[0]
        self.current = {m.gmail_id: m for m in current}
        return list(self.current)

    def get(self, gid):
        return self.current[gid]


def test_reader_polls_until_the_code_arrives():
    inbox, naps = Inbox([[], [mail(gid="old", received=CLICK - timedelta(minutes=9))], [mail(gid="new")]]), []
    t = iter(range(0, 1000, 5))
    reader = SecurityCodeReader(inbox, ME, "GitLab", wait_seconds=60, sleep=naps.append, clock=lambda: next(t))
    assert reader(CLICK) == "51840627" and len(naps) == 2
    assert inbox.queries[0] == f'("security code" OR "verification code") after:{int(CLICK.timestamp()) - 30} -from:me'


def test_reader_gives_up_after_the_wait():
    t = iter(range(0, 1000, 30))
    reader = SecurityCodeReader(Inbox([[]]), ME, "GitLab", wait_seconds=60, sleep=lambda s: None, clock=lambda: next(t))
    assert reader(CLICK) is None
