"""Suite-wide safety rails."""
import pytest


@pytest.fixture(autouse=True)
def _no_live_writer(monkeypatch):
    """No test may reach the Claude API. The live watcher defaults to the
    Claude writer, and a developer machine may well have ANTHROPIC_API_KEY
    set - so every test starts with the writer off. Writer tests switch it
    back on and supply a fake client."""
    from mlb_pipeline import config
    monkeypatch.setattr(config, "CARDS_WRITER", "look")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


@pytest.fixture(autouse=True)
def _posting_as_the_tests_were_written(monkeypatch):
    """The X-posting tests were written for the thread, every at-bat and
    the listed clubs' games, and they keep covering that behaviour. The
    2026-10-03 defaults (no thread, leverage-chosen posts, all of MLB, an
    hourly cap) are switched on explicitly by the tests written for them."""
    from mlb_pipeline import config
    from mlb_pipeline.livecards import xthread
    monkeypatch.setattr(config, "CARDS_X_THREAD", True)
    monkeypatch.setattr(config, "CARDS_X_SELECT", "all")
    monkeypatch.setattr(config, "CARDS_ALL_GAMES", False)
    monkeypatch.setattr(config, "CARDS_X_MAX_PER_HOUR", 0)
    monkeypatch.setattr(xthread, "MAX_POSTS_PER_GAME", 0)
    xthread._hour_posts.clear()
