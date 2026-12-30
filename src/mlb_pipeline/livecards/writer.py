"""The post's words, written by Claude from facts this package computed.

THE DIVISION OF LABOUR IS THE SAME ONE comment.py arrived at by failing:
code decides what is TRUE, the model decides how to SAY it. Every fact the
writer may use is handed to it as a finished line - the pitcher's strike
and chase pitches, the speed gap, the hitter's chase/hole/takes with their
figures, what he wants, how his earlier trips against this arm went
tonight - and the guards below hold the result to exactly those facts.
What changed is the writer: Claude Haiku 4.5 instead of the local Qwen3-8B,
chosen by the account owner on 2026-10-01 after a night of posts that were
accurate but read alike. An 8B could keep the facts or vary the phrasing,
rarely both; that is the job this model is for.

NOTHING HERE CAN BLOCK A CARD. No key, a timeout, an API error, a refusal or
a draft that fails a guard all return None, and the caller posts THE LOOK
(comment.look) - the fixed-format read that went out before this existed.

THE KEY lives outside the repo (config.ANTHROPIC_KEY_PATH, mode 0600), like
the X tokens, or in ANTHROPIC_API_KEY. It is never logged.
"""
from __future__ import annotations

import re
import threading
from pathlib import Path

from .. import config
from . import comment

SYSTEM_PROMPT = """You rewrite the FACTS of one baseball at-bat into the text of a post \
for fans. The post goes out BEFORE the first pitch of the at-bat.

Hard rules:
- Rewrite only. Every claim in your text must be stated in a FACTS line or an EARLIER \
TONIGHT line. Add nothing: no handedness, no "stuff", no velocity unless given, no \
reputation, no trends, no injuries, no what will, should or can happen, no advice.
- Present tense for tendencies: "Sale goes sinker low and inside, then the slider", never \
"started with", "went", "came back with" or "threw" - nothing in this at-bat has \
happened yet. Only EARLIER TONIGHT lines may be in the past tense.
- Keep each figure next to what it measures, exactly as written. A whiff rate is per \
swing, never "of the time". An xBA is expected, never "hits .367" or "he's hit .367". \
A swing rate in the zone below league means he TAKES strikes there; never call it chasing.
- 2 to 4 short lines, one idea per line. Lead with the pitcher's line.
- When a FACTS line says how a pitch group splits between the zone, the edges and off \
the plate, KEEP it (shortened if you need room): where he puts the pitch is the point \
of the post for a pitcher who leans on one pitch.
- No hashtags, emojis, "we/us/our", or questions. No headline label.
- Do not restate the score, inning, outs or runners; that line is added below yours.
- Do not open the way any of the recent posts opens.
- TOTAL LENGTH UNDER THE CHARACTER LIMIT, counting every letter and space. Short beats \
complete: drop a fact rather than go over.

Reply with the post text and nothing else."""

# The club's voice, appended after the rules and never in place of any.
VOICE = {
    119: ("AUDIENCE: Dodgers fans. They expect to win, know the roster intimately, and "
          "respect a pointed read backed by a number. Plain and confident."),
    143: ("AUDIENCE: Phillies fans. Blunt, demanding, quick to anger and fiercely loyal; "
          "they respect plain talk with the number attached and hate fluff."),
}

_client = None
_client_lock = threading.Lock()


def _api_key() -> str | None:
    import os
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if key:
        return key
    path = Path(config.ANTHROPIC_KEY_PATH)
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def _get_client():
    """One client per process; None when no key is configured."""
    global _client
    with _client_lock:
        if _client is None:
            key = _api_key()
            if not key:
                return None
            import anthropic
            _client = anthropic.Anthropic(api_key=key, timeout=config.CARDS_WRITER_TIMEOUT,
                                          max_retries=1)
        return _client


# ---- guards ---------------------------------------------------------------

_WE = re.compile(r"\b(we|us|our|ours)\b", re.IGNORECASE)
_PREDICT = re.compile(r"\bwill\s+(strike|hit|homer|walk|whiff|ground|fly|pop)", re.IGNORECASE)
_WHIFF_OF_TIME = re.compile(r"(whiff|miss)\w*[^.\n]{0,30}\bof (the time|pitches)", re.IGNORECASE)
_XBA_VALUE = re.compile(r"(?<![\w.])\.\d{3}\b")
_ACHIEVED = re.compile(r"\b(he'?s hit|hits|bats|batting)\s+\.\d{3}", re.IGNORECASE)
# Judgements no fact states. The local model's one invented claim in 30 real
# matchups (2026-10-03) was "Mesa struggles to locate pitches in hitter's
# zone" - no number, so the number guard could not see it. A word from this
# list is allowed only when the facts themselves use it.
_EMBELLISH = re.compile(r"\b(struggl\w*|dominan\w*|elite|command\w*|locate\w*|slump\w*|"
                        r"nasty|filthy|best|worst|weak\w*|strength\w*|great|tough|"
                        r"confiden\w*|dangerous|hot|cold)\b", re.IGNORECASE)
# The post goes out before the first pitch; "Sale started with a sinker"
# narrates pitches that have not been thrown (Haiku did this live).
_NARRATED = re.compile(r"\b(started (with|up)|went (with|to)?|came back with|threw|opened with)\b",
                       re.IGNORECASE)


def opening(text: str, words: int = 3) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", (text or "").lower())[:words])


def check(text: str, facts: str, history: list[str], recent: list[str],
          max_chars: int) -> str | None:
    """The reason a draft is refused, or None if it may be posted."""
    if not text:
        return "empty"
    if len(text) > max_chars:
        return "too_long(%d>%d)" % (len(text), max_chars)
    lines = [line for line in text.splitlines() if line.strip()]
    if not 1 <= len(lines) <= 5:
        return "shape(%d lines)" % len(lines)
    ok, offender = comment.numbers_are_supported(
        text, comment._allowed_numbers({"facts": facts, "history": history}))
    if not ok:
        return "unsupported_number(%s)" % offender
    if _WE.search(text):
        return "we"
    if "#" in text or any(ord(ch) > 0xFFFF for ch in text):
        return "hashtag_or_emoji"
    if _PREDICT.search(text):
        return "prediction"
    if _WHIFF_OF_TIME.search(text):
        return "relabelled_whiff"
    if _XBA_VALUE.search(text) and (_ACHIEVED.search(text) or not re.search(
            r"xba|expected", text, re.IGNORECASE)):
        return "relabelled_xba"
    if _NARRATED.search(text):
        return "narrated_as_happened"
    for word in {m.lower() for m in _EMBELLISH.findall(text)}:
        if word not in (facts + " " + " ".join(history)).lower():
            return "judgement_not_in_facts(%s)" % word
    if any(opening(text) == opening(r) for r in recent if r):
        return "repeated_opening"
    return None


# ---- the call ---------------------------------------------------------------

def _user_message(facts: str, history: list[str], recent: list[str],
                  max_chars: int) -> str:
    parts = ["FACTS:\n" + facts]
    # Only when there IS history: handed "first time facing this pitcher",
    # Sonnet spent a line on it in place of the placement fact (2026-10-03).
    if history:
        parts.append("EARLIER TONIGHT, THIS HITTER AGAINST THIS PITCHER:\n"
                     + "\n".join("- " + h for h in history))
    if recent:
        parts.append("RECENT POSTS (do not open the same way):\n"
                     + "\n".join("- " + r.splitlines()[0] for r in recent))
    parts.append("CHARACTER LIMIT: %d" % max_chars)
    return "\n\n".join(parts)


def _local_complete(system: str, messages: list[dict]) -> str:
    """One chat completion from the local llama-server (Qwen3-8B on burrow's
    GPU). Thinking
    off, as comment.generate sends it; a stray think block is stripped."""
    import json
    import urllib.request
    body = json.dumps({
        "model": config.CARDS_COMMENT_MODEL,
        "messages": [{"role": "system", "content": system}, *messages],
        "temperature": 0.3, "max_tokens": 400,
        "chat_template_kwargs": {"enable_thinking": False}, "enable_thinking": False,
    }).encode("utf-8")
    request = urllib.request.Request(
        config.CARDS_WRITER_URL.rstrip("/") + "/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json", "User-Agent": "mlb-pipeline/livecards"})
    with urllib.request.urlopen(request, timeout=config.CARDS_WRITER_TIMEOUT) as response:
        parsed = json.loads(response.read())
    text = parsed["choices"][0]["message"]["content"] or ""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def _complete(system: str, messages: list[dict]) -> tuple[str | None, str | None]:
    """(text, None) or (None, fallback reason), from whichever writer is
    configured. Never raises.

    LOCAL by default (account owner, 2026-10-03: "I haven't seen a lot of
    additional value in using Sonnet vs our local model"), with the same
    strict prompt and guards Sonnet ran under. ``claude`` keeps the hosted
    path one setting away."""
    if config.CARDS_WRITER == "local":
        try:
            return _local_complete(system, messages), None
        except Exception as exc:                          # noqa: BLE001
            return None, "fallback:unreachable(%s)" % type(exc).__name__
    client = _get_client()
    if client is None:
        return None, "fallback:no_key"
    try:
        response = client.messages.create(
            model=config.CARDS_WRITER_MODEL, max_tokens=2000, system=system,
            messages=messages,
            # Sonnet 5.5: no sampling parameters - it rejects non-default
            # ones with a 400, and the 1.x SDK has no `temperature` keyword.
            output_config={"effort": "low"})
    except Exception as exc:                              # noqa: BLE001
        # "Never raises" has to be true: an exception escaping drops the
        # whole at-bat, card and post.
        return None, "fallback:error(%s)" % type(exc).__name__
    if response.stop_reason == "refusal":
        return None, "fallback:refusal"
    return "\n".join(b.text for b in response.content if b.type == "text").strip(), None


def write(facts: str, history: list[str] | None = None, recent: list[str] | None = None,
          audience: int | None = None, max_chars: int = 215,
          log=None) -> tuple[str | None, str]:
    """(post text or None, source). Never raises."""
    history, recent = list(history or []), [r for r in (recent or []) if r][-3:]
    # The club voice is NOT appended (2026-10-03): in live tests it was what
    # invited embellishment. VOICE stays defined for when that is retested.
    system = SYSTEM_PROMPT
    messages = [{"role": "user", "content": _user_message(facts, history, recent, max_chars)}]
    reason = "fallback:shape"
    for attempt in range(2):
        text, failed = _complete(system, messages)
        if failed:
            return None, failed
        problem = check(text, facts, history, recent, max_chars)
        if problem is None:
            return text, config.CARDS_WRITER + ("" if attempt == 0 else "(retry)")
        reason = "fallback:" + problem
        # One retry, told the one thing that was wrong - the same pattern
        # comment.generate uses, and every guard still runs on the redo.
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content":
                      "That draft broke a rule (%s). Rewrite it so it follows every rule. "
                      "Reply with the post text only." % problem}]
    return None, reason


ADVICE_PROMPT = """You polish two sentences of pre-at-bat advice for a baseball post. \
Line 1 says what the pitcher should do, line 2 what the batter should do. The post goes \
out BEFORE the first pitch.

Hard rules:
- Exactly two lines. Line 1 starts with the pitcher's name and a colon, line 2 with the \
batter's name and a colon, exactly as given. One sentence per line.
- Reword only. Keep every pitch, location, situation and number exactly as given, each \
number next to what it measures. Add nothing: no new pitch, spot, reputation, trend, \
velocity or stakes.
- It is advice, never a forecast: no "will strike out", no "gets a hit", no odds.
- A whiff rate is per swing, never "of the time". An xBA stays an xBA.
- No hashtags, emojis, "we/us/our", or questions.
- Under the character limit, counting every letter and space.

Reply with the two lines and nothing else."""


def check_advice(text: str, derived: str, max_chars: int) -> str | None:
    """The reason an advice rewrite is refused, or None."""
    if not text:
        return "empty"
    if len(text) > max_chars:
        return "too_long(%d>%d)" % (len(text), max_chars)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    want = [line.strip() for line in derived.splitlines() if line.strip()]
    if len(lines) != 2:
        return "shape(%d lines)" % len(lines)
    for got, given in zip(lines, want):
        if not got.startswith(given.split(":", 1)[0] + ":"):
            return "lost_the_name"
    ok, offender = comment.numbers_are_supported(
        text, comment._allowed_numbers({"facts": derived}))
    if not ok:
        return "unsupported_number(%s)" % offender
    dropped = comment._dropped_numbers(derived, text)
    if dropped:
        return "dropped_number(%s)" % dropped[0]
    if _WE.search(text):
        return "we"
    if "#" in text or "?" in text or any(ord(ch) > 0xFFFF for ch in text):
        return "hashtag_emoji_or_question"
    if _PREDICT.search(text):
        return "prediction"
    if _WHIFF_OF_TIME.search(text) and not _WHIFF_OF_TIME.search(derived):
        return "relabelled_whiff"
    if _XBA_VALUE.search(text) and (_ACHIEVED.search(text) or not re.search(
            r"xba|expected", text, re.IGNORECASE)):
        return "relabelled_xba"
    if _NARRATED.search(text):
        return "narrated_as_happened"
    for word in {m.lower() for m in _EMBELLISH.findall(text)}:
        if word not in derived.lower():
            return "judgement_not_in_facts(%s)" % word
    # The game state carries no number, so the number guards cannot see it
    # go: the 2026-10-03 trial dropped "a hit can score a run with two out"
    # once in twelve. Every situation phrase given must survive.
    for phrase in SITUATION_PHRASES:
        if phrase in derived.lower() and phrase not in text.lower():
            return "dropped_situation(%s)" % phrase
    # THE ADVICE ITSELF must survive in words. Given a "voice" to write in,
    # the 2026-10-03 trial turned "lay off pitches below the zone (chases
    # 43%)" into "Expand below the zone, he chases 43%" - the opposite
    # advice, with every number intact - and "misses 18% of swings" into
    # "misses 18%". Each directive and each rate's unit given must appear.
    for phrase in ADVICE_PHRASES:
        if phrase in derived.lower() and phrase not in text.lower():
            return "changed_advice(%s)" % phrase
    for word in REVERSING_WORDS:
        if word in text.lower() and word not in derived.lower():
            return "changed_advice(%s)" % word
    return None


# The directives and units comment.advice writes; each must survive a rewrite.
ADVICE_PHRASES = ("lay off", "hunt", "don't take", "of swings", "chases", "xba",
                  "of the time", "in the zone", "in the zone only", "don't give", "get ahead")
# Words that flip "lay off" (or "don't give him anything there") into its
# opposite in baseball usage.
REVERSING_WORDS = ("expand", "chase it", "swing at", "go after", "attack")


# Words that carry the game state in comment.advice; see check_advice.
SITUATION_PHRASES = ("strikeout", "ground ball", "chase", "tying run", "go-ahead run",
                     "fly ball", "a hit can score")


def write_advice(derived: str, max_chars: int = 230) -> tuple[str | None, str]:
    """(post text or None, source) for THE ADVICE (comment.advice, pitcher
    line then batter line). Never raises; None means post ``derived``.

    The sentences are already true; the model is here only to make them
    read less like a template across a night of the same starter."""
    messages = [{"role": "user", "content":
                 "SENTENCES:\n%s\n\nCHARACTER LIMIT: %d" % (derived, max_chars)}]
    reason = "fallback:shape"
    for attempt in range(2):
        text, failed = _complete(ADVICE_PROMPT, messages)
        if failed:
            return None, failed
        text = "\n".join(line.strip() for line in (text or "").splitlines() if line.strip())
        problem = check_advice(text, derived, max_chars)
        if problem is None:
            return text, config.CARDS_WRITER + ("" if attempt == 0 else "(retry)")
        reason = "fallback:" + problem
        messages += [{"role": "assistant", "content": text},
                     {"role": "user", "content":
                      "That draft broke a rule (%s). Rewrite it so it follows every rule. "
                      "Reply with the two lines only." % problem}]
    return None, reason
