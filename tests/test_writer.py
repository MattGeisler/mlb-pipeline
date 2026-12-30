"""The Claude writer, exercised against a fake client. Nothing here reaches
the API: the guards are what is under test, and they must refuse every
failure the local model showed and fall back to THE LOOK."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from mlb_pipeline import config
from mlb_pipeline.livecards import writer

FACTS = ("Holmes: cutter for strikes, slider below the zone to chase, 7 mph slower\n"
         "Harper: chases below the zone 41% (lg 34%), misses 54% there\n"
         "Harper wants: the cutter middle-middle (.397 xBA, lg .353)")
HISTORY = ["2nd inning: Strikeout, final pitch a Slider"]
GOOD = ("Holmes buries the slider below the zone, 7 mph off his cutter.\n"
        "Harper chases it 41% (lg 34%) and misses 54% there.\n"
        "He's sitting on the cutter middle-middle: .397 xBA.")


class _FakeClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        # The real 1.x SDK has no `temperature` keyword (TypeError on the
        # first live call); the fake refuses it too.
        if "temperature" in kw:
            raise TypeError("unexpected keyword argument 'temperature'")
        self.calls.append(kw)
        text = self.replies.pop(0)
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=text)])


@pytest.fixture
def fake(monkeypatch):
    monkeypatch.setattr(config, "CARDS_WRITER", "claude")      # the hosted path, faked

    def install(*replies):
        client = _FakeClient(replies)
        monkeypatch.setattr(writer, "_get_client", lambda: client)
        return client
    return install


def test_a_draft_built_from_the_facts_is_posted(fake):
    client = fake(GOOD)
    text, source = writer.write(FACTS, HISTORY, [], 143, 230)
    assert (text, source) == (GOOD, "claude")
    call = client.calls[0]
    assert call["model"] == config.CARDS_WRITER_MODEL == "claude-sonnet-5-5"
    assert "Phillies fans" not in call["system"]             # voice off for now
    assert "2nd inning: Strikeout" in call["messages"][0]["content"]


@pytest.mark.parametrize("draft,reason", [
    (GOOD.replace("54%", "61%"), "unsupported_number"),
    (GOOD.replace("misses 54% there", "misses 54% of the time"), "relabelled_whiff"),
    (GOOD.replace(".397 xBA", "he's hit .397"), "relabelled_xba"),
    (GOOD + "\nWe need a hit here.", "we"),
    (GOOD.replace("Harper chases", "Harper will strike out chasing"), "prediction"),
    (GOOD + " #Phillies", "hashtag_or_emoji"),
    ("x" * 300, "too_long"),
])
def test_every_known_failure_is_refused(draft, reason):
    problem = writer.check(draft, FACTS, HISTORY, [], 230)
    assert problem and problem.startswith(reason), problem


def test_a_repeated_opening_is_refused():
    recent = ["Holmes buries the slider below the zone again."]
    assert writer.check(GOOD, FACTS, HISTORY, recent, 230) == "repeated_opening"


def test_a_failed_draft_gets_one_retry_told_what_was_wrong(fake):
    client = fake(GOOD.replace("54%", "61%"), GOOD)
    text, source = writer.write(FACTS, HISTORY, [], None, 230)
    assert (text, source) == (GOOD, "claude(retry)")
    assert "unsupported_number" in client.calls[1]["messages"][-1]["content"]


def test_two_failed_drafts_fall_back_to_the_look(fake):
    fake(GOOD.replace("54%", "61%"), GOOD.replace("54%", "62%"))
    text, source = writer.write(FACTS, HISTORY, [], None, 230)
    assert text is None and source.startswith("fallback:unsupported_number")


def test_no_key_means_no_call_and_the_look(monkeypatch):
    monkeypatch.setattr(config, "CARDS_WRITER", "claude")
    monkeypatch.setattr(writer, "_client", None)
    monkeypatch.setattr(config, "ANTHROPIC_KEY_PATH", "/nonexistent/key")
    assert writer.write(FACTS, HISTORY, [], None, 230) == (None, "fallback:no_key")


def test_no_sampling_parameters_and_low_effort(fake):
    client = fake(GOOD)
    writer.write(FACTS, HISTORY, [], None, 230)
    call = client.calls[0]
    assert "extra_body" not in call and "temperature" not in call
    assert call["output_config"] == {"effort": "low"}


def test_narrating_the_at_bat_as_if_it_happened_is_refused():
    draft = GOOD.replace("Holmes buries the slider", "Holmes started with the slider")
    assert writer.check(draft, FACTS, HISTORY, [], 230) == "narrated_as_happened"


def test_an_unexpected_error_falls_back_instead_of_dropping_the_card(monkeypatch):
    monkeypatch.setattr(config, "CARDS_WRITER", "claude")

    def boom(**kw):
        raise TypeError("some SDK change")
    monkeypatch.setattr(writer, "_get_client",
                        lambda: type("C", (), {"messages": type("M", (), {"create": staticmethod(boom)})})())
    assert writer.write(FACTS, HISTORY, [], None, 230) == (None, "fallback:error(TypeError)")



# --- the local writer (default since 2026-10-03) ------------------------------------

def _local(monkeypatch, *replies):
    import json
    calls = []

    class _Resp:
        def __init__(self, text):
            self.text = text

        def read(self):
            return json.dumps({"choices": [{"message": {"content": self.text}}]}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    queue = list(replies)

    def urlopen(request, timeout=None):
        calls.append(json.loads(request.data))
        return _Resp(queue.pop(0))
    monkeypatch.setattr(config, "CARDS_WRITER", "local")
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return calls


def test_the_local_writer_uses_the_same_prompt_and_guards(monkeypatch):
    calls = _local(monkeypatch, GOOD.replace("54%", "61%"), "<think>x</think>" + GOOD)
    text, source = writer.write(FACTS, HISTORY, [], None, 230)
    assert (text, source) == (GOOD, "local(retry)")             # guard caught 61%, think stripped
    assert calls[0]["messages"][0] == {"role": "system", "content": writer.SYSTEM_PROMPT}
    assert calls[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_an_unreachable_local_writer_falls_back(monkeypatch):
    monkeypatch.setattr(config, "CARDS_WRITER", "local")
    import urllib.request

    def down(request, timeout=None):
        raise OSError("connection refused")
    monkeypatch.setattr(urllib.request, "urlopen", down)
    assert writer.write(FACTS, HISTORY, [], None, 230) == (None, "fallback:unreachable(OSError)")



def test_a_judgement_no_fact_states_is_refused():
    draft = GOOD + "\nHarper struggles to locate pitches up."
    assert writer.check(draft, FACTS, HISTORY, [], 400).startswith("judgement_not_in_facts")
