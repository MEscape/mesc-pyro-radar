"""Prüft die GitHub-Actions-Konfiguration statisch (ersetzt KEINEN Lauf auf GitHub)."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WF = yaml.safe_load((ROOT / ".github/workflows/monitor.yml").read_text(encoding="utf-8"))


def _on():
    return WF.get("on", WF.get(True))     # PyYAML liest `on:` als True


def test_schedule_is_valid_and_not_faster_than_github_allows():
    cron = _on()["schedule"][0]["cron"]
    minutes = cron.split()[0].split(",")
    assert len(cron.split()) == 5
    vals = sorted(int(m) for m in minutes)
    gaps = [b - a for a, b in zip(vals, vals[1:] + [vals[0] + 60])]
    assert min(gaps) >= 5, "GitHub-Minimum: 5 Minuten"
    assert "workflow_dispatch" in _on()


def test_no_overlap_timeout_and_state_handling():
    assert WF["concurrency"]["group"] and WF["concurrency"]["cancel-in-progress"] is False
    job = WF["jobs"]["monitor"]
    assert job["timeout-minutes"] <= 30
    steps = " ".join(str(s.get("uses", "")) + str(s.get("run", "")) for s in job["steps"])
    assert "actions/cache/restore" in steps and "actions/cache/save" in steps and "python -m app" in steps
    save = next(s for s in job["steps"] if "cache/save" in str(s.get("uses", "")))
    assert "always()" in save["if"], "State muss auch nach Fehlern gespeichert werden"
    assert WF["permissions"]["contents"] == "write" and WF["permissions"]["actions"] == "write"


def test_all_secrets_documented_and_none_hardcoded():
    text = (ROOT / ".github/workflows/monitor.yml").read_text(encoding="utf-8")
    used = set(re.findall(r"secrets\.([A-Z_]+)", text))
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert {"OPENROUTER_API_KEY", "NTFY_TOPIC", "NTFY_SERVER", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "SMTP_EMAIL", "SMTP_APP_PASSWORD", "OPENROUTER_MODEL"} <= used
    for name in used:
        assert name in example, f"{name} fehlt in .env.example"
    for f in list(ROOT.rglob("*.py")) + list(ROOT.rglob("*.yml")) + list(ROOT.rglob("*.yaml")):
        t = f.read_text(encoding="utf-8")
        assert not re.search(r"sk-or-v1-[0-9a-f]{20,}", t), f"API-Key in {f}"


def test_gitignore_protects_secrets_and_data():
    g = (ROOT / ".gitignore").read_text(encoding="utf-8")
    assert ".env" in g and "*.sqlite" in g


def test_sources_registry_is_valid(cfg):
    ids = [s.id for s in cfg.sources]
    assert len(ids) == len(set(ids))
    from app.scrapers import REGISTRY
    assert all(s.type in REGISTRY for s in cfg.sources)
    # Unverifizierte YouTube-Kanal-IDs sind nur mit Titel-Schutz erlaubt (Feed-Titel muss zum erwarteten Namen passen)
    for s in cfg.sources:
        if s.type == "youtube_channel" and s.channel_id and not s.verified:
            assert s.expected_title, f"{s.id}: ungeprüfte ID ohne expected_title"


def test_turbo_loop_and_injection_safe_inputs():
    text = (ROOT / ".github/workflows/monitor.yml").read_text(encoding="utf-8")
    assert "vars.RADAR_LOOP_MINUTES" in text and "LOOP_MINUTES" in (ROOT / ".env.example").read_text(encoding="utf-8")
    run_step = next(s for s in WF["jobs"]["monitor"]["steps"] if s.get("name") == "Monitor ausführen")
    assert "${{" not in run_step["run"], "Workflow-Eingaben dürfen nicht direkt in die Shell eingesetzt werden"
    assert {"INPUT_COMMAND", "INPUT_URL", "INPUT_DRY_RUN"} <= set(run_step["env"])
    assert WF["jobs"]["monitor"]["timeout-minutes"] >= 20
