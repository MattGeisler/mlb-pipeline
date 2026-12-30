import pytest

from mlb_pipeline.completeness import CompletenessError, assert_complete, check_game
from mlb_pipeline.config import TRUNCATION_ROW_COUNT


def make_savant_payload(n_home: int, n_away: int) -> dict:
    return {
        "team_home": [{"type": "pitch", "pitch_number": i + 1} for i in range(n_home)],
        "team_away": [{"type": "pitch", "pitch_number": i + 1} for i in range(n_away)],
    }


def make_feed_payload(pitch_count: int) -> dict:
    events = [{"isPitch": True} for _ in range(pitch_count)] + [{"isPitch": False}]
    return {"liveData": {"plays": {"allPlays": [{"playEvents": events}]}}}


def test_matching_counts_pass():
    savant = make_savant_payload(120, 123)
    feed = make_feed_payload(243)

    result = check_game(1, savant, feed)

    assert result.ok
    assert result.savant_pitch_count == 243
    assert result.statsapi_pitch_count == 243
    assert_complete(result)  # does not raise


def test_mismatched_counts_raise():
    savant = make_savant_payload(100, 100)
    feed = make_feed_payload(199)

    result = check_game(1, savant, feed)

    assert not result.ok
    with pytest.raises(CompletenessError):
        assert_complete(result)


def test_pitch_timer_violation_pseudo_pitch_excluded_from_count():
    # A clock-violation entry (call "VP"/"AC") has no pitch_number and must
    # not count as a real pitch — see CLAUDE.md fact #8.
    savant = make_savant_payload(10, 10)
    savant["team_home"].append({"type": "pitch", "pitch_number": None, "call": "VP"})
    feed = make_feed_payload(20)

    result = check_game(1, savant, feed)

    assert result.savant_pitch_count == 20
    assert result.ok


def test_truncation_signature_raises_before_comparison():
    savant = make_savant_payload(TRUNCATION_ROW_COUNT, 0)
    feed = make_feed_payload(TRUNCATION_ROW_COUNT)

    with pytest.raises(CompletenessError, match="25k truncation"):
        check_game(1, savant, feed)
