"""Benachrichtigungen: ntfy-Payload, Topic-Sicherheit, Secret-Hygiene, Provider-Logik (alles mit Fake-Sessions = gemockt)."""
import smtplib
from datetime import datetime, timezone

import pytest
import requests

from app.config import Env
from app.notifications.base import Notification, NotifyError, check_topic, format_item_message, generate_topic
from app.notifications.discord import DiscordNotifier
from app.notifications.email import EmailNotifier
from app.notifications.manager import NotificationManager, build_providers
from app.notifications.ntfy import NtfyNotifier
from app.notifications.telegram import TelegramNotifier
from app.utils.logging import redact
from tests.conftest import FakeProvider

TOPIC = generate_topic()


class R:
    def __init__(self, code=200):
        self.status_code = code


class S:
    def __init__(self, *codes, exc=None):
        self.codes, self.exc, self.calls = list(codes), exc, []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        if self.exc:
            raise self.exc
        return R(self.codes.pop(0) if len(self.codes) > 1 else self.codes[0])


def _n(**kw):
    return Notification(title="[HIGH PRIORITY] Test ä ö ü ß", message="Zeile 1\nZeile 2", priority=4, click_url="https://x.de/t",
                        tags=["fire"], **kw)


def test_ntfy_json_payload_priority_click_and_utf8():
    s = S(200)
    NtfyNotifier(TOPIC, "https://ntfy.sh", session=s).send(_n())
    url, kw = s.calls[0]
    p = kw["json"]
    assert url == "https://ntfy.sh" and p["topic"] == TOPIC and p["priority"] == 4 and p["click"] == "https://x.de/t"
    assert p["actions"][0]["action"] == "view" and "ä" in p["title"] and p["tags"] == ["fire"]


def test_ntfy_message_limit():
    p = NtfyNotifier(TOPIC).payload(Notification(title="t", message="ä" * 5000))
    assert len(p["message"].encode()) <= 3900


def test_ntfy_rejects_weak_topic_and_never_leaks_topic_in_errors():
    with pytest.raises(NotifyError):
        NtfyNotifier("mesc", session=S(200)).send(_n())
    s = S(500)
    with pytest.raises(NotifyError) as e:
        NtfyNotifier(TOPIC, session=s, sleep=lambda x: None).send(_n())
    assert TOPIC not in str(e.value) and len(s.calls) == 3          # 3 Versuche (Backoff)
    s2 = S(exc=requests.ConnectionError(f"https://ntfy.sh/{TOPIC} unreachable"))
    with pytest.raises(NotifyError) as e2:
        NtfyNotifier(TOPIC, session=s2, sleep=lambda x: None).send(_n())
    assert TOPIC not in str(e2.value)


def test_ntfy_auth_header_and_no_retry_on_client_error():
    s = S(200)
    NtfyNotifier(TOPIC, token="tk_secret", session=s).send(_n())
    assert s.calls[0][1]["headers"]["Authorization"] == "Bearer tk_secret"
    s2 = S(403)
    with pytest.raises(NotifyError):
        NtfyNotifier(TOPIC, session=s2, sleep=lambda x: None).send(_n())
    assert len(s2.calls) == 1


def test_topic_generation_is_unpredictable_and_valid():
    a, b = generate_topic(), generate_topic()
    assert a != b and check_topic(a)[0] and len(a) >= 30
    assert not check_topic("feuerwerk")[0] and not check_topic("kurz123")[0]


def test_secrets_are_redacted_in_logs(monkeypatch):
    monkeypatch.setenv("NTFY_TOPIC", TOPIC)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-abcdef123456")
    assert TOPIC not in redact(f"fehler bei {TOPIC}") and "sk-or" not in redact("key sk-or-v1-abcdef123456")


def test_telegram_discord_email():
    s = S(200)
    TelegramNotifier("123:abc", "42", session=s).send(_n())
    assert "bot123:abc/sendMessage" in s.calls[0][0] and s.calls[0][1]["json"]["chat_id"] == "42"
    with pytest.raises(NotifyError) as e:
        TelegramNotifier("123:abc", "42", session=S(401)).send(_n())
    assert "123:abc" not in str(e.value)
    d = S(204)
    DiscordNotifier("https://discord.com/api/webhooks/1/x", session=d).send(_n())
    assert d.calls[0][1]["json"]["allowed_mentions"] == {"parse": []}          # kein @everyone durch gescrapten Text
    assert not DiscordNotifier("https://evil.example/hook").is_configured()

    sent = {}

    class SMTP:
        def __init__(self, h, p): sent["host"] = h
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def login(self, u, p): sent["login"] = (u, p)
        def send_message(self, m): sent["msg"] = m

    EmailNotifier("me@gmail.com", "app-pass", smtp_factory=SMTP).send(Notification(title="T", message="M", long_message="LANG"))
    assert sent["host"] == "smtp.gmail.com" and sent["msg"]["To"] == "me@gmail.com" and "LANG" in sent["msg"].get_content()

    class BadSMTP(SMTP):
        def login(self, u, p): raise smtplib.SMTPAuthenticationError(535, b"bad")
    with pytest.raises(NotifyError) as e2:
        EmailNotifier("me@gmail.com", "pw", smtp_factory=BadSMTP).send(_n())
    assert "pw" not in str(e2.value)


def test_only_configured_providers_are_enabled_and_email_is_fallback():
    assert build_providers(Env()) == []
    env = Env(ntfy_topic=TOPIC, smtp_email="a@gmail.com", smtp_app_password="x")
    names = {p.name: p for p in build_providers(env)}
    assert set(names) == {"ntfy", "email"} and names["email"].fallback_only
    env.notify_providers = ["email"]
    assert [p.name for p in build_providers(env)] == ["email"] and not build_providers(env)[0].fallback_only
    env2 = Env(ntfy_topic=TOPIC, smtp_email="a@gmail.com", smtp_app_password="x", email_always=True)
    assert not {p.name: p for p in build_providers(env2)}["email"].fallback_only


def test_manager_isolation_and_fallback():
    good, bad = FakeProvider(), FakeProvider(fail=True)
    bad.name = "bad"
    mail = FakeProvider()
    mail.name, mail.fallback_only = "mail", True
    mgr = NotificationManager([bad, good, mail])
    assert mgr.send(_n()) == ["fake"] and not mail.sent                        # Fallback nicht nötig
    mgr2 = NotificationManager([bad, mail])
    assert mgr2.send(_n()) == ["mail"]                                         # alle Push-Kanäle down -> E-Mail
    assert NotificationManager([good], dry_run=True).send(_n()) == ["dry-run"]


def test_message_format_is_phone_sized_and_marks_uncertainty():
    msg = format_item_message(source="FEUERWERK.net Forum", title="X" * 300, categories=["PRODUCT_NEWS"], score=94, hype=60,
                              hype_basis="measured_growth", status="rumor", why="W" * 500, summary="S" * 900, summary_is_ai=True,
                              opportunity="O" * 500, url="https://x.de/t", detected=datetime(2026, 12, 1, 14, 40, tzinfo=timezone.utc))
    assert len(msg.encode()) <= 1500 and "Gerücht" in msg and "94/100" in msg and "gemessen" in msg
    assert "15:40:00 (Europe/Berlin)" in msg                                    # UTC+1 im Dezember
    no_ai = format_item_message(source="s", title="t", categories=[], score=50, hype=0, hype_basis="signals_only", status="unclear",
                                why="", summary="roh", summary_is_ai=False, opportunity="", url="u", detected=datetime.now(timezone.utc))
    assert "ohne KI" in no_ai and "geschätzt" in no_ai
