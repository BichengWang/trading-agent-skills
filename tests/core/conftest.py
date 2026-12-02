"""Core-runtime test isolation: every test gets its own runs, reports, results and memory-log directories."""

from copy import deepcopy

import pytest

from ta_skills import config


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """A private process-wide config: nothing a test writes reaches the user's home directory."""
    cfg = deepcopy(config.DEFAULT_CONFIG)
    cfg.update(
        runs_dir=str(tmp_path / "runs"),
        reports_dir=str(tmp_path / "reports"),
        results_dir=str(tmp_path / "logs"),
        data_cache_dir=str(tmp_path / "cache"),
        memory_log_path=str(tmp_path / "memory" / "trading_memory.md"),
    )
    monkeypatch.setattr(config, "_config", cfg)
    monkeypatch.delenv("TRADINGAGENTS_MAX_DEBATE_ROUNDS", raising=False)
    monkeypatch.delenv("TRADINGAGENTS_MAX_RISK_ROUNDS", raising=False)
    return cfg


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    """No network: the identity lookup and the sentiment sources are stubbed."""
    from .helpers import IDENTITY, SENTIMENT_INPUTS

    monkeypatch.setattr("ta_skills.identity.resolve_instrument_identity", lambda *a, **k: IDENTITY)
    monkeypatch.setattr(
        "ta_skills.sentiment_sources.build_sentiment_inputs", lambda *a, **k: SENTIMENT_INPUTS
    )


@pytest.fixture
def offline_skill_install(tmp_path, monkeypatch):
    """Exercise real routing without network access or changes to the installed skill cache."""
    from ta_skills import published_skills

    requests = []

    def skill_path(name):
        return tmp_path / "published" / name / "SKILL.md"

    def ensure(names):
        requests.append(tuple(names))
        for name in names:
            path = skill_path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {name} test fixture\n", encoding="utf-8")

    monkeypatch.setattr(published_skills, "ensure_skills", ensure)
    monkeypatch.setattr(published_skills, "skill_path", skill_path)
    return requests
