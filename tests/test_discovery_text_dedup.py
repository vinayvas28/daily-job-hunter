from datetime import timezone

from app.services.job_discovery.dedup import canonical_url, dedup_key
from app.services.job_discovery.text import html_to_text, parse_epoch_millis, parse_iso_datetime


def test_html_to_text_handles_double_escaped_greenhouse_content():
    raw = "&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;&lt;ul&gt;&lt;li&gt;One&lt;/li&gt;&lt;li&gt;Two&lt;/li&gt;&lt;/ul&gt;"
    assert html_to_text(raw, unescape_first=True) == "Hello & welcome\n\n- One\n- Two"


def test_html_to_text_drops_scripts_and_styles():
    assert html_to_text("<p>Hi</p><script>alert(1)</script><style>p{}</style>") == "Hi"


def test_html_to_text_br_and_nbsp():
    assert html_to_text("a<br>b&nbsp;&nbsp;c") == "a\nb c"


def test_parse_iso_to_utc():
    dt = parse_iso_datetime("2026-11-19T09:05:15-05:00")
    assert dt.tzinfo == timezone.utc and dt.hour == 14
    assert parse_iso_datetime("2026-11-25T20:53:40.125+00:00").minute == 53
    assert parse_iso_datetime("not a date") is None
    assert parse_iso_datetime(None) is None


def test_parse_epoch_millis():
    assert parse_epoch_millis(1757916149833).year == 2025
    assert parse_epoch_millis(None) is None


def test_canonical_url_keeps_job_id_params_and_drops_tracking():
    url = "HTTPS://WWW.MongoDB.com/careers/job/?utm_source=li&gh_src=abc&gh_jid=8346138#apply"
    assert canonical_url(url) == "https://www.mongodb.com/careers/job?gh_jid=8346138"


def test_canonical_url_distinguishes_different_job_ids():
    a = canonical_url("https://x.test/careers/job/?gh_jid=1")
    b = canonical_url("https://x.test/careers/job/?gh_jid=2")
    assert a != b


def test_canonical_url_trailing_slash_and_lever_source():
    assert canonical_url("https://jobs.lever.co/acme/123/?lever-source=LinkedIn") == "https://jobs.lever.co/acme/123"


def test_dedup_key_normalises():
    assert dedup_key("Example Co.", "Sr. Tech Support Engg") == dedup_key("example co", "Senior Technical Support Engineer")
    assert dedup_key("A", "Support Engineer") != dedup_key("B", "Support Engineer")
