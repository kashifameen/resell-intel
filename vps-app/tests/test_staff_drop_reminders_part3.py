"""Part 3 (1 Jan 2027): Staff-written UK drop & draw reminders (topps_calendar + channel_picker)."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace

from sqlalchemy import select

from app.main import create_app
from app.models import Drop
from app.services import channel_picker, topps_calendar


def _rt(**overrides):
    base = dict(platform_fee_pct=0.0, default_shipping_gbp=4.50, min_roi_pct=25.0, min_net_profit_gbp=15.0)
    base.update(overrides)
    return SimpleNamespace(**base)


def test_3a_flip_news_releases_and_flip_updates_are_watched():
    for name in ("online-flips", "instore-flips", "flip-news-releases", "flip-updates"):
        watch, why = channel_picker.score_channel(name)
        assert watch is True, f"Expected {name} to be watched, got {why}"
        assert topps_calendar.is_staff_drop_channel(name) is True

    # Ordinary news/updates channels stay skipped
    assert channel_picker.score_channel("server-news")[0] is False
    assert channel_picker.score_channel("bot-updates")[0] is False


def test_3b_fire_caste_warhammer_special_edition_no_hour_rings_on_lowest_staff_estimate():
    posted = datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)
    now = posted
    typed = "Fire Caste Warhammer Special Edition / Release Date: Tomorrow / Retail: Approx £50 / Resell: £80-£100"
    entries = topps_calendar.read_staff_drop(typed, typed, [], posted, now, runtime_settings=_rt())
    assert len(entries) == 1
    e = entries[0]
    assert e["title"] == "Fire Caste Warhammer Special Edition"
    assert e["opens_at_uk"] == "2026-12-30"
    assert e["time_stated"] is False  # no hour given -> DropCalendar reminds at 18:00 eve & 08:00 release day
    assert "staff estimate" in e["edition"].lower()
    assert "sold price" not in e["edition"].lower()
    # Lowest figure £80 - £50 - £4.50 = £25.50 (51% ROI) -> clears £15 / 25% bar -> rings!
    assert e["alerts"] is True

    # If lowest figure does NOT pass profit bar (e.g. £30 min profit bar), list quietly without ringing
    entries_high_bar = topps_calendar.read_staff_drop(typed, typed, [], posted, now, runtime_settings=_rt(min_net_profit_gbp=30.0))
    assert len(entries_high_bar) == 1 and entries_high_bar[0]["alerts"] is False


def test_3b_topps_merlin_eql_draw_opening_and_one_hour_before_close():
    posted = datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)
    now = posted
    # Without resell figures -> listed quietly (alerts=False)
    typed_no_resell = "Topps Merlin Master and Apprentice / EQL opens tomorrow at 12pm - 5pm / Price: £360"
    entries = topps_calendar.read_staff_drop(typed_no_resell, typed_no_resell, [], posted, now, runtime_settings=_rt())
    assert len(entries) == 2
    assert entries[0]["opens_at_uk"] == "2026-12-30T12:00"
    assert entries[1]["opens_at_uk"] == "2026-12-30T16:00"  # 1 hour before 5pm close
    assert all(e["alerts"] is False for e in entries)

    # With profitable staff estimate -> rings at opening and 1h before close
    typed_with_resell = "Topps Merlin Master and Apprentice / EQL opens tomorrow at 12pm - 5pm / Price: £360 / Resell: £500-£600"
    entries_ring = topps_calendar.read_staff_drop(typed_with_resell, typed_with_resell, [], posted, now, runtime_settings=_rt())
    assert len(entries_ring) == 2
    assert all(e["alerts"] is True for e in entries_ring)
    assert "staff estimate" in entries_ring[0]["edition"].lower()


def test_3d_refuses_tickets_singles_second_hand_and_ambiguous_posts():
    posted = datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)
    now = posted
    bad_posts = [
        "Oasis Wembley Concert Tickets / Release Date: Tomorrow at 9am / Retail: £150 / Resell: £400",
        "Topps Now Lamine Yamal Single Card / Release Date: Tomorrow at 2pm / Retail: £10 / Resell: £40",
        "Used Warhammer Limited Box Pre-owned / Release Date: Tomorrow / Retail: £50 / Resell: £120",
        # Two different prices / releases in one post -> unclear
        "Box A & Box B\nRelease Date: Tomorrow at 10am\nRetail: £50\nRetail: £120\nResell: £180",
        # Two different times -> unclear
        "Mystery Drop\nRelease Date: Tomorrow at 10am\nRelease Date: Tomorrow at 2pm\nRetail: £50\nResell: £120",
    ]
    for p in bad_posts:
        assert topps_calendar.read_staff_drop(p, p, [], posted, now, runtime_settings=_rt()) == []


def test_3d_one_reminder_per_release_across_multiple_channels(test_settings):
    app = create_app(custom_settings=test_settings)
    cal = app.state.drop_calendar
    now = datetime(2026, 12, 29, 14, 0, tzinfo=timezone.utc)
    cal.now = lambda: now

    post1 = "Fire Caste Warhammer Special Edition / Release Date: Tomorrow / Retail: Approx £50 / Resell: £80-£100"
    post2 = "Fire Caste Warhammer Limited Edition / Release Date: Tomorrow / Retail: £50 / Resell: £85-£105"
    topps_calendar.take_staff(cal, post1, post1, [], now, runtime_settings=_rt())
    topps_calendar.take_staff(cal, post2, post2, [], now, runtime_settings=_rt())

    with app.state.session_factory() as db:
        rows = db.execute(select(Drop).where(Drop.source == topps_calendar.STAFF_DROP_SOURCE)).scalars().all()
        assert len(rows) == 1
