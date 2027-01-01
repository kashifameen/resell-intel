"""Phase 1 tests: plug CompsAPI quota leaks using real titles from 1 Jan 2027 /api/blocked."""

from __future__ import annotations

from app.config import Settings
from app.services.channel_picker import ChannelPicker
from app.services.lanes import DIGITAL, why_not_worth
from app.services.prefilter import is_bulky, is_gwp_or_live_rip
from app.services.search_guard import SearchGuard


def test_smart_tv_and_big_desktop_monitor_are_bulky():
    # Real 1 Jan 2027 posts that previously wasted CompsAPI searches
    assert is_bulky("LG 55NU800B6LA Nano UHD AI NU80 4K Smart TV, α7 Processor Gen9, 60Hz, HDR10")
    assert is_bulky('27" LG UltraGear OLED GX7 Gaming Monitor, 240Hz, 0.03ms (GtG), Glare Panel')
    # Small portable monitors and LEGO/toys stay allowed
    assert not is_bulky("Amoudo 15.6 Inch 1920x1080P 60HZ Portable Monitor")
    assert not is_bulky("LEGO Ideas 21356 River Steamboat")


def test_gwp_promos_and_live_rip_streams_blocked_before_search():
    assert is_gwp_or_live_rip("LEGO Ticket Booth (50029) Set - Free with Any Orders Over £185") == "gwp_promo"
    assert is_gwp_or_live_rip("Opened Live on Twitch Only - Mega Greninja ex Premium Collection") == "live_rip"
    assert is_gwp_or_live_rip("Pokemon Prismatic Evolutions ETB Rip & Ship") == "live_rip"
    assert is_gwp_or_live_rip("Pokémon TCG 30th Celebration Ultra Premium Collection - Day (sealed)") == ""


def test_nintendo_eshop_blocked_as_digital_code():
    assert why_not_worth("Nine Sols Nintendo eShop", 12.99, 24.99, "https://www.nintendo.com/en-gb/") == DIGITAL


def test_ps_direct_uk_online_defaults_to_zero_paid_searches(app, tmp_path):
    # Even when .env has an older CHANNEL_SEARCH_CAPS without ps-direct-uk-online
    s = Settings(
        channel_search_caps="70-90-discount:2,restock-oos-monitor:0",
        version_file_path=str(tmp_path / "version.txt"),
    )
    guard = SearchGuard(s, app.state.session_factory)
    assert guard.never("⚡┇ps-direct-uk-online")
    assert guard.never("ps-direct-uk-online")

    # Explicit positive override in CHANNEL_SEARCH_CAPS still works if owner wants it back
    s2 = Settings(
        channel_search_caps="70-90-discount:2,ps-direct-uk-online:5",
        version_file_path=str(tmp_path / "version2.txt"),
    )
    guard2 = SearchGuard(s2, app.state.session_factory)
    assert not guard2.never("ps-direct-uk-online")


def test_slow_low_margin_channel_does_not_hold_proven_reserve(app):
    picker = ChannelPicker(app.state.session_factory, min_profit=lambda: 30.0)
    # Simulate frasers-discount live stats: 20 analysed, 13 winners, 0 fast, 0 high-value, £23.75 median
    picker._stats["frasers-discount"] = (20, 13)
    picker._winner_profit["frasers-discount"] = 23.75
    picker._fast_winners["frasers-discount"] = 0
    picker._high_value_winners["frasers-discount"] = 0
    assert not picker.is_proven("frasers-discount")

    # High-value / fast channel (e.g. bstn or pokemon-aio-scraper) stays proven
    picker._stats["pokemon-aio-scraper"] = (243, 31)
    picker._winner_profit["pokemon-aio-scraper"] = 42.08
    picker._fast_winners["pokemon-aio-scraper"] = 5
    picker._high_value_winners["pokemon-aio-scraper"] = 4
    assert picker.is_proven("pokemon-aio-scraper")
