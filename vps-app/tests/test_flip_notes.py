"""30 Dec 2026: what the flips channels say a product is worth, and why, on its listing (services/flip_notes.py). The posts are real ones, shortened."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.models import BlockedPost, Deal, Drop, DropItem, FlipNote, Raffle, SeenLead
from app.routers.ingest import handle_payload
from app.schemas import EmbedPayload, IngestPayload
from app.services import flip_notes
from app.services.flip_notes import FlipNotes, is_flips_channel, page_id, read
from tests.test_one_card import _add, _deal

FLIPS, INSTORE = "🐬┇online-flips", "🛒┇instore-flips"
NOW = datetime.now(timezone.utc)

MASTERWORK = """**__⭐ 2026 Topps Star Wars Masterwork  ⭐__**

⏰ **Release Date** - Tomorrow, 4pm
➡️**Price:** £455
➡️**Resell:** £550+
➡️**Refund policy:** Free returns
➡️**Sales Volume:** Sales volume a bit slow
➡️**Risk Rating:** 2/5 might need to hold/return
🗓️ **Delivery **- 1-2 weeks
📎Information - https://uk.topps.com/pages/topps-masterwork-star-wars
📎Link - Topps UK scraper in TCG Hub will ping the link on release

**__💭My Thoughts💭__**
Second release tomorrow at 4pm which typically has less stock so expecting a fast sell out.

A few more sales today at £550+ but overall sales volume looks low at the time of posting.

For those running bots, the below keywords are recommended and run quantities of 1,2,3 and 4.
> - 2026
> - Masterwork

<@&1055516302611071028>"""

COMPOSITE = """**__⭐ 2026 Topps Composite Formula 1  ⭐__**

⏰ **Release Date** - Tomorrow, 2pm
➡️**Price:** See below
➡️**Resell:** Around £200
➡️**Risk Rating:** 0/5
📎Information - https://uk.topps.com/pages/topps-composite-formula-1

**__💭My Thoughts💭__**
Usually smaller stock, be ready just in case. Previous retail was £150 and resell is around £200."""

DEVILS = """**__⭐ Topps® The Red Devils Manchester United 2026/27  ⭐__**

➡️**Price:** See below
➡️**Resell:** See below
➡️**Sales Volume:** N/A product not released
➡️**Risk Rating:** 0/5
📎Information - https://uk.topps.com/pages/topps-the-red-devils-manchester-united

**__💭My Thoughts💭__**
Its not Chrome, so paper based. Wouldn't put resell at more than £150."""

BASKETBALL = """__⭐** 2026-27 Topps Chrome Basketball - PRE-ORDER**⭐__
⏰ **Release Date** - Tomorrow, 3pm
➡️ **Refund policy**: 14 day free returns
➡️ **Risk Rating **: See below
📎 Information - https://uk.topps.com/pages/topps-chrome-basketball

__Jumbo Box__
- 2025-26 had a jumbo box. Good chance there will be a jumbo box for this also
➡️ **Price**:  Around £630
➡️ **Resell**: Around £1,000
🤖 **Keywords** 2026, Chrome, Basketball, Jumbo
<:TTWarning:1034178155872784494>  **Purchase Limit** Last year limit was 1 but would be running 1,2,3,4 just incase

__Hobby Box__
➡️ **Price**:  Around £330
➡️ **Resell**: Around £600

__💭**My Thoughts**💭__
100% worth the punt as the boxes are loaded with rookies who are doing well.

For botters, key words are above but refer to the bots server your in on how they handle keywords.

I have attached my resell prices above which are based on last years box."""

PALACE = """**__⭐ Palace Holiday 2026 Week 6 x OAKLEY ⭐__**

⏰ **Release Date** - Tomorrow, 11am on Palace
📎 PALACE - https://palaceskateboards.com/collections/new (refresh at 11am)
ℹ️ **Full Droplist**: This can be seen [here](https://www.palacecmty.com/collections/palace-oakley-2026/droplist/)

Prices haven't been released yet however I have given educated guesses based off their last collab.

<a:HOR_fire:1067189375202508912> **[PALACE OAKLEY FLEECE BLACK CAMO]** <a:HOR_fire:1067189375202508912>

The most anticipated piece from the collection, pre-release hype is definitely there.

➡️ Price: ~£198
➡️ Resell: £300+
➡️ Risk: 2/5
➡️ Recommended Sizes: S-L
➡️ Keywords:
`oakley, fleece, black, camo`

<a:HOR_fire:1067189375202508912> **[PALACE OAKLEY HOOD BLACK CAMO]** <a:HOR_fire:1067189375202508912>

I do expect these to sell out especially when people aren't able to get the fleece.

➡️ Price: ~£168
➡️ Resell: £225+
➡"""

FIRE_CASTE = """**__⭐Fire Caste Warhammer Special Edition⭐__**

**⏰ Release Date:** Tomorrow
**➡️Retail:**  Approx £50
**➡️Resell**: £80-£100
**➡️Sales Volume:** NA
**➡️Risk Rating :** 1/5 - Free returns.
 📎 https://www.warhammer.com/en-GB/black-library-pre-order-and-new-releases

**💭My Thoughts💭**

Aim high early and drop with the market, cancel if you do not sell within a few days."""

MERLIN = """__⭐**Topps Merlin UEFA Club Competitions 2025/26 - Master and Apprentice  Fanatics (London) pick up**⭐__

⏰ **Release Date** - EQL opens tomorrow at 12pm - 5pm for London Instore pick up  See below.
➡️ **Price**: £360
➡️ **Resell**: See below
📍 Fanatics London - 54 Regent St., London W1B 4DY
📎 Raffle - https://fanaticscollectibleslondon.runfair.com/en-GB/gb/topps-merlin-uefa-club-competitions-202526-master-and-apprentice

__💭**My Thoughts**💭__
Set looks good but expensive. Its pretty much all legend players and rookie players in 1 set."""

TOMORROW = """__Tomorrow__

- ⭐1pm - Topps® The Red Devils Manchester United 2026/27 https://discord.com/channels/1/2/3

> - <a:alert:469127348487454730> 30th Mini Tins pack - https://www.costco.co.uk/p/2007494A - stock is loaded however links can change so be ready. Retail £38 and resell £90. Most likely 1 per person.

- ⭐PS5 GTA Controller restocks. White Controller is reselling for £130 - £150 and is monitored across all of our Flip Monitor Hub channels."""


def post(words: str, channel: str = FLIPS, at: datetime = NOW, embeds=(), message: str = "1") -> IngestPayload:
    return IngestPayload(guild_name="g", channel_name=channel, channel_id="72", category_name="MAIN RESELLER HUB", message_id=message, timestamp=at.isoformat(), content=words, embeds=list(embeds))


@pytest.fixture
def notes(app) -> FlipNotes:
    found = app.state.flip_notes
    for hours, (words, channel) in enumerate([(MASTERWORK, FLIPS), (COMPOSITE, FLIPS), (DEVILS, FLIPS), (BASKETBALL, FLIPS), (PALACE, FLIPS), (FIRE_CASTE, FLIPS), (MERLIN, INSTORE), (TOMORROW, FLIPS)], 1):
        assert found.take(channel, words, words, NOW - timedelta(hours=hours)) > 0
    return found


# --- reading ---------------------------------------------------------------------------------------------------------------------------------------------

def test_a_write_up_is_read_whole():
    (note,) = read(MASTERWORK)
    assert note.title == "2026 Topps Star Wars Masterwork - Hobby Box" and note.release == "2026 Topps Star Wars Masterwork"
    assert note.said == {"retail": "£455", "resell": "£550+", "returns": "Free returns", "sales": "a bit slow", "risk": "2/5 might need to hold/return"}
    assert note.why == ("Second release tomorrow at 4pm which typically has less stock so expecting a fast sell out.\n"
                        "A few more sales today at £550+ but overall sales volume looks low at the time of posting.")  # no keywords for bots, nobody's name
    assert note.pages == ["topps:topps-masterwork-star-wars"]


def test_what_is_not_said_is_left_out():
    (note,) = read(DEVILS)
    assert note.said == {"risk": "0/5"} and "Wouldn't put resell at more than £150." in note.why
    assert read(COMPOSITE)[0].said == {"resell": "Around £200", "risk": "0/5"}
    assert read(COMPOSITE)[0].title.endswith("Hobby Box")  # "just in case" and "previous retail" name no other kind of box


def test_each_box_of_a_release_has_its_own_figures_and_the_reasons_they_share():
    jumbo, hobby = read(BASKETBALL)
    assert (jumbo.title, hobby.title) == ("2026-27 Topps Chrome Basketball - Jumbo Box", "2026-27 Topps Chrome Basketball - Hobby Box")
    assert jumbo.said == {"returns": "14 day free returns", "retail": "Around £630", "resell": "Around £1,000"} and hobby.said["resell"] == "Around £600"
    assert jumbo.why.startswith("2025-26 had a jumbo box.") and "jumbo" not in hobby.why
    for note in (jumbo, hobby):
        assert "loaded with rookies" in note.why and "based on last years box" in note.why and not re.search(r"bot|keyword|limit", note.why, re.IGNORECASE)


def test_each_piece_of_a_collection_has_its_own_name_and_reason():
    fleece, hood = read(PALACE)
    assert (fleece.title, hood.title) == ("PALACE OAKLEY FLEECE BLACK CAMO", "PALACE OAKLEY HOOD BLACK CAMO") and fleece.pages == []
    assert fleece.said == {"retail": "~£198", "resell": "£300+", "risk": "2/5"} and hood.said == {"retail": "~£168", "resell": "£225+"}
    assert fleece.why == ("The most anticipated piece from the collection, pre-release hype is definitely there.\n"
                          "Prices haven't been released yet however I have given educated guesses based off their last collab.")
    assert hood.why.startswith("I do expect these to sell out")


def test_a_line_of_a_list_counts_for_the_page_it_links_to():
    (tins,) = read(TOMORROW)  # not the lines without a page of their own
    assert tins.said == {"retail": "£38", "resell": "£90"} and tins.title == "" and tins.pages == [page_id("https://www.costco.co.uk/p/2007494A?x=1")]
    assert tins.why == "30th Mini Tins pack - stock is loaded however links can change so be ready. Retail £38 and resell £90. Most likely 1 per person."


@pytest.mark.parametrize("words", [
    "Live if you're going for this https://www.warhammer.com/en-GB/black-library-pre-order-and-new-releases",
    "https://uk.topps.com/products/topps-r-the-red-devils-manchester-united-2026-27", "", "   ", "**__⭐ ⭐__**", "➡️**Price:** £455\n➡️**Resell:** £550+",
    "Also, 50/50 VERY are restocking Pokemon products. Will ping if they do. Queue usually goes up around 8am", "Good morning all, great sales yesterday! https://discord.com/channels/1/2/3",
    "Ryman stores restocking Mew/Mewtwo Figure Collections. RRP £29.99 each", "Worth a look https://palaceskateboards.com/collections/new from £50", "[" * 3000 + "](" * 3000, "**" * 4000 + "\n" + "- " * 4000])
def test_a_post_without_a_reason_or_a_product_gives_nothing(words):
    assert read(words, words) == []


def test_a_cut_post_ends_with_its_last_whole_sentence():
    assert read(COMPOSITE[:-20], cut=True)[0].why == "Usually smaller stock, be ready just in case."


def test_only_the_flips_channels():
    assert is_flips_channel(FLIPS) and is_flips_channel(INSTORE)
    assert not any(is_flips_channel(name) for name in ("💷┇no-talking-new-flips-only", "🔥┇active-flips", "📰┇flip-news-releases", "⚡┇currys-online", "online-chat"))


@pytest.mark.parametrize("url", ["https://palaceskateboards.com/collections/new", "https://www.warhammer.com/en-GB/home", "https://www.argos.co.uk/", "https://www.argos.co.uk/search/ps5/",
                                 "https://www.warhammer.com/en-GB/black-library-pre-order-and-new-releases", "", "javascript:alert(1)", "https://amzn.to/abc123"])
def test_a_shelf_is_no_product_page(url):
    assert page_id(url) == ""


def test_a_topps_page_is_one_however_it_is_written():
    assert page_id("https://uk.topps.com/pages/topps-composite-formula-1%C2%AE") == page_id("https://uk.topps.com/pages/topps-composite-formula-1®?a=b") == "topps:topps-composite-formula-1"
    assert page_id("https://shop.example.com/collections/new/products/mug") and page_id("https://www.argos.co.uk/product/1234567")


# --- which listing ---------------------------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("title,url,resell", [
    ("2026 Topps Star Wars Masterwork - Hobby Box", "https://launchesuk.topps.com/en-GB/launch/2026-topps-star-wars-masterwork-hobby-box", "£550+"),
    ("2026 Topps Star Wars Masterwork", "https://uk.topps.com/pages/topps-masterwork-star-wars", "£550+"),
    ("2026 Topps Star Wars Masterwork", "https://fanaticscollectibleslondon.runfair.com/en-GB/gb/2026-topps-star-wars-masterwork", "£550+"),
    ("2026 Topps Composite Formula 1® - Hobby Box", "https://topps.runfair.com/x", "Around £200"), ("2026 Topps Composite F1 Hobby Box", "", "Around £200"),
    ("2026-27 Topps Chrome® Basketball - Jumbo Box - Pre Order", "", "Around £1,000"), ("2026-27 Topps Chrome® Basketball - Hobby Box - Pre-order", "", "Around £600"),
    ("2026-27 Topps Chrome Basketball - Hobby Box", "https://uk.topps.com/pages/topps-chrome-basketball", "Around £600"),
    ("Palace x Oakley Fleece Black Camo", "https://shop.example.com/products/fleece", "£300+"), ("Fire Caste (Special Edition)", "https://www.warhammer.com/en-GB/home", "£80-£100"),
    ("Pokemon TCG 30th Celebration Mini Tin (5 Pack)", "https://www.costco.co.uk/p/2007494A", "£90")])
def test_it_stands_on_every_listing_of_the_product(notes, title, url, resell):
    (said,) = notes.of(title, url)
    assert dict(said["facts"])["Resells for"] == resell and said["channel"] == "online-flips" and said["why"]


def test_reasons_alone_are_shown_too(notes):
    assert "Wouldn't put resell" in notes.of("2026-27 Topps Red Devils Manchester United - Hobby Box")[0]["why"]
    (merlin,) = notes.of("Topps Merlin UEFA Club Competitions 2025/26 - Master and Apprentice")
    assert merlin["channel"] == "instore-flips" and merlin["facts"] == [("Retail", "£360")]


@pytest.mark.parametrize("title", [
    "2025 Topps Composite Formula 1 Hobby Box", "2026 Topps Composite Formula 1 Value Box", "2026 Topps Composite Formula 1 Mega Box", "2026 Topps Composite Formula 1 Hobby Box Case", "2026 Topps Chrome Formula 1 Hobby Box",
    "2026 Topps Composite Formula 1 Sapphire Edition Hobby Box", "2026 Topps Composite Formula 1 Hobby Pack", "2026-27 Topps Chrome Basketball - Breaker's Delight", "2025-26 Topps Chrome Basketball Hobby Box",
    "2026-27 Topps Chrome Black Basketball Hobby Box", "2026-27 Topps Chrome Basketball Sapphire Hobby Box", "2026-27 Topps Chrome® Basketball - Hobby Box - Sealed Case - Pre-order",
    "Topps Premier League Gold 2026/2027 - Hobby Box", "Topps Premier League 26/27 Mega Multi Pack", "Topps Merlin UEFA Club Competitions 2025/26 - Hobby Box", "Fire Caste", "Fire Caste (Hardback)", "Warhammer Special Edition",
    "Hibou Khan: Seeker of Atonement (Signed Numbered Special Edition)", "Palace Oakley Hood White Camo", "Palace Oakley Fleece White Camo", "Pokemon TCG 30th Celebration Mini Tin (5 Pack)", "LEGO Star Wars 75425 SMART Play: Mos Eisley Cantina", "", "Topps"])
def test_it_stands_on_no_other(notes, title):
    assert notes.of(title) == []


def test_one_season_is_not_one_product(notes):
    """"2026-27" was once read as a model number, and the Red Devils' reasons stood on the basketball box."""
    assert "rookies" in notes.of("2026-27 Topps Chrome Basketball - Hobby Box")[0]["why"]
    assert "paper based" in notes.of("Topps Red Devils Manchester United 2026-27 Hobby Box")[0]["why"]


@pytest.mark.parametrize("title,url", [
    ("2025-26 Topps Chrome Basketball", "https://uk.topps.com/pages/topps-chrome-basketball"), ("2026-27 Topps Chrome Basketball - Value Box", "https://uk.topps.com/pages/topps-chrome-basketball"),
    ("Hibou Khan: Seeker of Atonement", "https://www.warhammer.com/en-GB/black-library-pre-order-and-new-releases")])
def test_the_same_page_is_not_enough(notes, title, url):
    assert notes.of(title, url) == []


def test_a_listing_of_the_whole_release_names_both_boxes(notes):
    hobby, jumbo = notes.of("2026-27 Topps Chrome Basketball", "https://uk.topps.com/pages/topps-chrome-basketball")
    assert hobby["name"].endswith("Hobby Box") and jumbo["name"].endswith("Jumbo Box")
    assert "rookies" in hobby["why"] and jumbo["why"] == "2025-26 had a jumbo box. Good chance there will be a jumbo box for this also"  # what both share is said once


def test_the_newest_counts_and_a_late_one_changes_nothing(notes):
    newer = MASTERWORK.replace("£550+", "£480").replace("a bit slow", "dead")
    notes.take(FLIPS, newer, newer, NOW)
    notes.take(FLIPS, MASTERWORK, MASTERWORK, NOW - timedelta(hours=30))  # comes in after a lost connection
    (said,) = notes.of("2026 Topps Star Wars Masterwork - Hobby Box")
    assert dict(said["facts"])["Resells for"] == "£480"
    with notes.session_factory() as db:
        assert db.query(FlipNote).filter(FlipNote.title.contains("Masterwork")).count() == 1


def test_a_later_remark_stands_above_the_write_up_and_does_not_replace_it(notes):
    link = "https://uk.topps.com/products/2026-topps-star-wars-masterwork-hobby-box"
    words = f"Live now {link}\nResell is dropping, £480 at the moment"
    notes.take(FLIPS, words, f"{words}\n\n[Embed 1]\nTitle: 2026 Topps Star Wars Masterwork - Hobby Box | Official Topps Store\nURL: {link}", NOW)
    remark, write_up = notes.of("2026 Topps Star Wars Masterwork - Hobby Box")
    assert "Resell is dropping" in remark["why"] and dict(write_up["facts"])["Resells for"] == "£550+"
    notes.take(FLIPS, MASTERWORK, MASTERWORK, NOW + timedelta(minutes=5))  # written up anew
    notes._rows = None
    assert len(notes.of("2026 Topps Star Wars Masterwork - Hobby Box")) == 1


def test_an_old_one_is_not_shown_and_goes(notes):
    with notes.session_factory() as db:
        for row in db.query(FlipNote):
            row.said_at = NOW - timedelta(days=61)
        db.commit()
    notes._rows = None
    assert notes.of("2026 Topps Star Wars Masterwork - Hobby Box") == [] and notes.status()["products"] == 0
    notes.take(FLIPS, COMPOSITE, COMPOSITE, NOW)
    with notes.session_factory() as db:
        assert db.query(FlipNote).count() == 1


def test_a_page_is_drawn_when_the_look_up_fails(notes, monkeypatch):
    monkeypatch.setattr(flip_notes, "_words", lambda title: 1 / 0)
    assert notes.of("2026 Topps Star Wars Masterwork - Hobby Box") == []


# --- in the app ------------------------------------------------------------------------------------------------------------------------------------------

def _send(app, *posts):
    async def run():
        return [await handle_payload(app, p) for p in posts]
    return asyncio.run(run())


def test_a_post_that_is_left_out_is_kept_for_the_listing(app):
    """It never becomes a deal: it can be bought tomorrow. And what the app does with the post is the same with and without the notes."""
    first = _send(app, post(MASTERWORK))[0]
    with app.state.session_factory() as db:
        assert db.query(Deal).count() == 0
        db.query(SeenLead).delete()
        db.commit()
    assert app.state.flip_notes.of("2026 Topps Star Wars Masterwork - Hobby Box")
    app.state.flip_notes = None
    assert _send(app, post(MASTERWORK, message="2"))[0] == first


def test_a_repeat_and_a_write_up_in_an_embed_are_read_too(app):
    _send(app, post(COMPOSITE), post(COMPOSITE.replace("Around £200", "Around £170"), message="2"))
    assert dict(app.state.flip_notes.of("2026 Topps Composite Formula 1 - Hobby Box")[0]["facts"])["Resells for"] == "Around £170"
    head, rest = FIRE_CASTE.split("\n", 1)
    _send(app, post("", embeds=[EmbedPayload(title=head, description=rest)], message="3"))
    assert app.state.flip_notes.of("Fire Caste (Special Edition)")


def test_other_channels_and_a_failure_change_nothing(app, monkeypatch):
    _send(app, post(MASTERWORK, channel="💷┇no-talking-new-flips-only"), post(MASTERWORK, channel="general", message="2"))
    assert app.state.flip_notes.status() == {"products": 0, "kept_since_start": 0}
    monkeypatch.setattr(app.state.flip_notes, "take", lambda *a, **k: 1 / 0)
    assert _send(app, post(COMPOSITE, message="3"))[0]["status"] in ("ignored", "queued")


def test_a_channel_the_owner_switched_off_is_not_read(app, monkeypatch):
    monkeypatch.setattr(app.state.channel_picker, "decide", lambda *a, **k: (False, "skipped by admin"))
    _send(app, post(MASTERWORK))
    assert app.state.flip_notes.of("2026 Topps Star Wars Masterwork - Hobby Box") == []


def test_the_first_start_takes_in_what_the_daily_check_still_has(app):
    with app.state.session_factory() as db:
        for number, (channel, words) in enumerate([(FLIPS, MASTERWORK + "\n\n[Embed 1]\nTitle: 2026 Topps Star Wars Masterwork | Official Topps Store\nURL: https://uk.topps.com/pages/topps-masterwork-star-wars"),
                                                   ("💷┇no-talking-new-flips-only", COMPOSITE), (INSTORE, MERLIN)]):
            db.add(BlockedPost(day="2026-12-29", fingerprint=str(number), channel=channel, reason="no_price", text=words[:1500], last_at=NOW - timedelta(hours=20)))
        db.commit()
    assert app.state.flip_notes.first_fill() == 2 and app.state.flip_notes.first_fill() == 0
    assert app.state.flip_notes.of("2026 Topps Star Wars Masterwork - Hobby Box") and not app.state.flip_notes.of("2026 Topps Composite Formula 1 - Hobby Box")


BOX = "2026 Topps Star Wars Masterwork - Hobby Box"


@pytest.fixture
def listed(app, notes):
    _add(app, _deal("mw", 455, title=BOX, url="https://launchesuk.topps.com/en-GB/launch/masterwork-hobby", shop="Topps", category="trading_cards", sold=700.0, net=150.0), _deal("other", title="LEGO Icons Tudor Corner 10350", url="https://www.lego.com/x-10350"),
         Raffle(id="draw", title=BOX, retailer="Topps", entry_url="https://launchesuk.topps.com/en-GB/launch/masterwork-hobby", closes_at=NOW + timedelta(days=1), valuation_state="valued", recommendation="enter", est_profit_gbp=60.0),
         Drop(key="k1", lane="warhammer", title="Fire Caste", edition="Special Edition", url="https://www.warhammer.com/en-GB/home", shop="Warhammer", opens_at_uk=f"{NOW + timedelta(days=2):%Y-%m-%d}T15:00", time_stated=True, source="research", alerts=True))
    return app


@pytest.mark.parametrize("path,times", [("/", 1), ("/?filter=all&hide_dq=0", 1), ("/reports/mw", 1), ("/raffles", 2), ("/drops", 1)])
def test_members_see_it_on_the_listing_and_guests_do_not(listed, client, path, times):
    page = client.get(path)
    assert page.status_code == 200 and page.text.count("data-flips ") == times
    assert "#online-flips says" in page.text and ("£80-£100" if path == "/drops" else "£550+") in page.text and "keywords are recommended" not in page.text
    guest = TestClient(listed).get(path)
    assert guest.status_code == 200 and "data-flips" not in guest.text and "online-flips says" not in guest.text


def test_the_report_says_whose_opinion_it_is(listed, client):
    page = client.get("/reports/mw").text
    assert "not eBay sales" in page and "A few more sales today at £550+" in page and page.index("data-flips ") < page.index('id="price-basis"')
    assert "data-flips" not in client.get("/reports/other").text


def test_it_stays_when_the_card_is_drawn_again(listed, client):
    page = client.post("/deals/mw/status", data={"status": "watching"}, headers={"HX-Request": "true"})
    assert page.status_code == 200 and page.text.count("data-flips ") == 1


def test_what_a_member_writes_is_never_run(listed, client, notes):
    bad = MASTERWORK.replace("A few more sales", "<script>alert(1)</script><img src=x onerror=alert(2)> A few more sales").replace("£550+\n", "£550+ <b>now</b>\n").replace("2/5 might", "\"><i>2/5 might")
    notes.take(FLIPS, bad, bad, NOW)
    for path in ("/", "/reports/mw", "/raffles"):
        page = client.get(path).text
        assert "<script>alert(1)" not in page and "<img src=x" not in page and "<b>now</b>" not in page and '"><i>2/5' not in page and "&lt;script&gt;alert(1)" in page


def test_the_figures_of_the_deal_are_untouched(listed, client):
    def figures():
        with listed.state.session_factory() as db:
            deal, draw = db.get(Deal, "mw"), db.get(Raffle, "draw")
            return deal.avg_sold_price_gbp, deal.net_profit_gbp, deal.qualified, deal.buy_price_gbp, draw.est_profit_gbp, draw.recommendation
    before = figures()
    _send(listed, post(MASTERWORK.replace("£550+", "£5,000"), at=NOW))
    assert "£5,000" in client.get("/").text and figures() == before


# ---- what an independent review found (30 Dec 2026): one product's figures on another's card, and explanations that got lost -------------------------
@pytest.fixture
def fresh(app) -> FlipNotes:
    return app.state.flip_notes


def write_up(name, retail="£100", resell="£150+", link="", thoughts="Expect a quick sell out and good margin here."):
    return f"**__⭐ {name}  ⭐__**\n\n➡️**Price:** {retail}\n➡️**Resell:** {resell}\n➡️**Risk Rating:** 1/5\n📎Link - {link or 'soon'}\n" + (f"\n**__💭My Thoughts💭__**\n{thoughts}\n" if thoughts else "")


def told(fresh, *posts, title, url="", channel=FLIPS):
    """(name, resell, why) of what stands on a listing after these posts, the oldest first."""
    for i, words in enumerate(posts):
        fresh.take(channel, words, "", NOW - timedelta(hours=len(posts) - i))
    return [(n["name"], dict(n["facts"]).get("Resells for", ""), n["why"]) for n in fresh.of(title, url)]


def test_two_products_in_one_post_keep_their_own_figures(fresh):
    both = write_up("PS5 Pro Console", "£699", "£800", thoughts="") + write_up("PS5 Slim Disc Console", "£389", "£430", thoughts="Both sell within a day or two.")
    assert [(n.title, n.said["retail"], n.said["resell"], n.why) for n in read(both)] == [
        ("PS5 Pro Console", "£699", "£800", f"{flip_notes.FOR_ALL}\nBoth sell within a day or two."), ("PS5 Slim Disc Console", "£389", "£430", f"{flip_notes.FOR_ALL}\nBoth sell within a day or two.")]
    assert [resell for _, resell, _ in told(fresh, both, title="Sony PlayStation 5 Pro Console")] == ["£800"]
    assert [resell for _, resell, _ in told(fresh, title="Sony PlayStation 5 Slim Disc Console")] == ["£430"]


def test_two_products_with_reasons_of_their_own_do_not_share_them():
    two = write_up("Pokemon 30th Celebration Elite Trainer Box", resell="£120", thoughts="The box everybody wants for the promo card.") \
        + write_up("Pokemon 30th Celebration Booster Bundle", resell="£60", thoughts="Small margin, so buy only a few of them.")
    assert [(n.said["resell"], n.why) for n in read(two)] == [("£120", "The box everybody wants for the promo card."), ("£60", "Small margin, so buy only a few of them.")]


def test_figures_at_the_top_are_not_lost_to_a_section_below():
    release = write_up("2026-27 Topps Chrome Basketball", "£330", "£600", "https://uk.topps.com/pages/topps-chrome-basketball", thoughts="") \
        + "\n**Jumbo Box**\n➡️**Price:** £630\n➡️**Resell:** £1,000\n\n**My Thoughts**\nLoaded with rookies who are doing well this year.\n"
    assert [(n.title, n.said["resell"]) for n in read(release)] == [("2026-27 Topps Chrome Basketball - Hobby Box", "£600"), ("2026-27 Topps Chrome Basketball - Jumbo Box", "£1,000")]


@pytest.mark.parametrize("said,title", [
    ("2026 Topps Chrome Baseball Update Series", "2026 Topps Chrome® Baseball Update Series Sapphire Edition"),
    ("2026 Topps Chrome Baseball Update Series", "2026 Topps Update Series Baseball"),
    ("2026 Topps Chrome Football", "2026 Topps Chrome Black Football"),
    ("2026 Topps Chrome Football", "2026 Topps Chrome Platinum Football"),
    ("2026 Bowman Baseball", "2026 Bowman Chrome Baseball"),
    ("2026 Bowman Baseball", "2026 Bowman Draft Baseball"),
    ("2026 Topps Chrome Star Wars", "2026 Topps Star Wars Galaxy Chrome"),
    ("Topps Merlin UEFA Club Competitions 2025/26", "Topps Merlin UEFA Club Competitions 2025/26 - Master and Apprentice"),
    ("Topps Chrome 2026/27 | Premier League", "Topps Chrome 2026/27 Bundesliga"),
    ("Stanley Quencher H2.0 FlowState Tumbler | 1.18L", "Stanley Quencher H2.0 FlowState Tumbler 0.89L"),
    ("PS5 DualSense Controller | GTA VI Black", "PlayStation 5 DualSense Wireless Controller - White"),
    ("Nintendo Switch 2 Console | Zelda Edition", "Nintendo Switch 2 Console"),
    ("Nintendo Switch 2 Console Pokemon Edition", "Nintendo Switch 2 Console Splatoon Edition"),
    ("Xbox Series S Console 1TB", "Xbox Series X Console 1TB"),
    ("Palace Oakley Jacket Black Camo", "Palace Oakley Fleece Black Camo"),
])
def test_another_edition_gets_none_of_it(fresh, said, title):
    assert told(fresh, write_up(said, link="https://uk.topps.com/pages/x" if "Topps" in said or "Bowman" in said else ""), title=title) == []


def test_the_write_up_that_links_to_the_page_wins_over_a_newer_one(fresh):
    page = "https://uk.topps.com/pages/topps-chrome-updates-baseball-sapphire-edition"
    posts = write_up("2026 Topps Chrome Baseball Update Series Sapphire Edition", resell="£900", link=page), write_up("2026 Topps Chrome Baseball Update Series", resell="£250")
    assert [resell for _, resell, _ in told(fresh, *posts, title="2026 Topps Chrome® Baseball Update Series Sapphire Edition", url=page)] == ["£900"]


def test_the_nearest_name_wins_and_a_plain_product_gets_no_edition(fresh):
    switch = "**__⭐ Nintendo Switch 2 Console ⭐__**\n⏰ **Release Date** - Tomorrow\n\n**Zelda Edition**\n**Price:** £429\n**Resell:** £600\n\n**Pokemon Edition**\n**Price:** £429\n**Resell:** £650\n"
    assert [resell for _, resell, _ in told(fresh, switch, title="Nintendo Switch 2 Console Zelda Edition")] == ["£600"]
    assert [resell for _, resell, _ in told(fresh, title="Nintendo Switch 2 Console Pokemon Edition")] == ["£650"]
    assert told(fresh, title="Nintendo Switch 2 Console") == []


def test_the_products_name_stands_there_when_it_is_not_the_listings(fresh):
    post_ = write_up("PS5 GTA VI DualSense Controller Black", resell="£160")
    assert told(fresh, post_, title="PS5 GTA VI DualSense Controller Black")[0][0] == ""
    assert all(name == "PS5 GTA VI DualSense Controller Black" for name, *_ in told(fresh, title="PS5 GTA VI DualSense Controller"))


@pytest.mark.parametrize("words,figures", [
    ("PS5 Pro is reselling for £800 at the moment, sold out everywhere.\nCostco tins are live now https://www.costco.co.uk/p/2007494A retail £38, resell £90", {"retail": "£38", "resell": "£90"}),
    ("PS5 Pro is reselling for £800 at the moment, sold out everywhere.\nCostco tins are live now https://www.costco.co.uk/p/2007494A", {}),
    ("Costco tins https://www.costco.co.uk/p/2007494A were reselling for £90, now down to £60", {}),
    ("Costco tins https://www.costco.co.uk/p/2007494A resell £90, some resell for £120", {}),
    ("https://www.costco.co.uk/p/2007494A\nStock is loaded. Retail £38, resell £90, easy flip", {"retail": "£38", "resell": "£90"}),
])
def test_a_remark_has_only_the_figures_of_what_it_links_to(words, figures):
    assert [n.said for n in read(words)] == [figures]


@pytest.mark.parametrize("url", [
    "https://launchesuk.topps.com/en-GB", "https://direct.playstation.com/en-gb/hardware", "https://uk.topps.com/pages/release-calendar", "https://www.costco.co.uk/Toys/Pokemon",
    "https://www.shop.co.uk/index.php?product_id=5",
])
def test_these_are_no_product_pages_either(url):
    assert page_id(url) == ""


def test_a_link_that_passes_on_is_known_by_where_it_leads():
    one, same, other = (page_id(f"https://zephr.app/v3/{way}?u=www.shop.com%2F{code}") for way, code in (("pu617", "0g1b04f1f"), ("cpy", "0g1b04f1f"), ("pu617", "0j1h0i1g")))
    assert one and one == same and one != other


@pytest.mark.parametrize("said,title", [("Palace Oakley Fleece Black Camo", "Palace Oakley Fleece White Camo"), ("PS5 GTA VI DualSense Controller White", "PS5 GTA VI DualSense Controller Black"),
                                        ("Pokemon ex Tin Sylveon", "Pokemon ex Tin Greninja"), ("iPhone 17 256GB", "iPhone 17 512GB")])
def test_one_address_for_several_versions(fresh, said, title):
    page = "https://www.shop.co.uk/products/one-page-for-all"
    assert told(fresh, write_up(said, link=page), title=title, url=page) == []


def test_a_bold_line_in_the_reasons_is_the_warning_and_not_a_product():
    warned = write_up("PS5 Pro Console", thoughts="Stock is thin so expect a sell out.\n**Resell has dropped to £90, do not go heavy!**\nHold two at most.\nFree returns.")
    assert read(warned)[0].why.split("\n") == ["Stock is thin so expect a sell out.", "Resell has dropped to £90, do not go heavy!", "Hold two at most.", "Free returns."]
    later = write_up("PS5 Pro Console", thoughts="") + "**EDIT: resell now £720, not worth it any more**\n⚠️ Resell has dropped by £50 since yesterday, be careful"
    assert read(later)[0].why.split("\n") == ["EDIT: resell now £720, not worth it any more", "⚠️ Resell has dropped by £50 since yesterday, be careful"]


def test_reasons_on_the_line_of_their_heading_or_above_the_figures():
    one_line = write_up("PS5 Pro Console", thoughts="") + "💭 **My Thoughts:** Best item of the set, easy to sell.\nWould take two."
    assert read(one_line)[0].why == "Best item of the set, easy to sell.\nWould take two."
    above = "**__⭐ PS5 Pro Console ⭐__**\n**My Thoughts**\nBest item of the week by far.\n**Price:** £699\n**Resell:** £800\n"
    assert [(n.why, n.said) for n in read(above)] == [("Best item of the week by far.", {"retail": "£699", "resell": "£800"})]


@pytest.mark.parametrize("words", ["Expect prices to drop after the first day.", "No jumbo box this year as far as I know.", "Some mega hits in here this year.", "Better value than the blasters last year."])
def test_a_passing_word_does_not_change_the_kind_of_box(words):
    assert read(write_up("2026 Topps Chrome Formula 1", link="https://uk.topps.com/pages/topps-chrome-formula-1", thoughts=words))[0].title == "2026 Topps Chrome Formula 1 - Hobby Box"


@pytest.mark.parametrize("ping", ["<@&1055516302611071028>", "@everyone"])
def test_a_ping_in_front_of_an_embed(app, ping):
    head, rest = FIRE_CASTE.split("\n", 1)
    _send(app, post(ping, embeds=[EmbedPayload(title=head, description=rest)], message="3"))
    assert len(app.state.flip_notes.of("Fire Caste (Special Edition)")) == 1


@pytest.mark.parametrize("heading,name", [
    ("PS5 Pro Console - £699", "PS5 Pro Console"), ("PS5 Pro Console @ Argos", "PS5 Pro Console"), ("PS5 Pro Console (Argos)", "PS5 Pro Console"), ("PS5 Pro Console - £699 @ Argos", "PS5 Pro Console"),
    ("Pokemon 30th Celebration ETB - Smyths", "Pokemon 30th Celebration ETB"), ("Jordan 4 Black Cat - SNKRS", "Jordan 4 Black Cat"), ("Pokemon 30th Celebration ETB drop", "Pokemon 30th Celebration ETB"),
    ("Topps Chrome Football | Official Topps Store", "Topps Chrome Football"), ("PS5 DualSense Controller | GTA VI Black", "PS5 DualSense Controller | GTA VI Black"),
    ("Fourth Wing by Rebecca Yarros | Signed Edition", "Fourth Wing by Rebecca Yarros | Signed Edition"),
])
def test_a_heading_without_the_shop_and_the_occasion(heading, name):
    assert read(write_up(heading))[0].title == name


def test_a_greeting_is_not_the_product():
    assert read("Morning all, one for tomorrow:\n" + write_up("PS5 Pro Console"))[0].title == "PS5 Pro Console"


def test_series_x_and_series_s_are_kept_apart(fresh):
    posts = write_up("Xbox Series X Console", resell="£420"), write_up("Xbox Series S Console", resell="£260")
    assert [resell for _, resell, _ in told(fresh, *posts, title="Microsoft Xbox Series X Console")] == ["£420"]
    assert [resell for _, resell, _ in told(fresh, title="Microsoft Xbox Series S Console")] == ["£260"]


@pytest.mark.parametrize("line", ["**Est. Resell:** £260", "**Current Resell:** £260", "**Expected Resell:** £260", "**Resell (eBay):** £260", "**Resell:**\n£260"])
def test_how_the_resell_may_be_labelled(line):
    assert read(f"**__⭐ Nike Air Max 95 Neon ⭐__**\n**Price:** £185\n{line}\n**Risk:** 1/5\n")[0].said == {"retail": "£185", "resell": "£260", "risk": "1/5"}


def test_two_fields_on_one_line_and_sizes_that_are_a_reason():
    note = read("**__⭐ Nike Air Max 95 Neon ⭐__**\n**Price:** £185 | **Resell:** £260\n**Risk:** 1/5\n**Recommended Sizes:** 6-9 only, bigger sizes lose money\n")[0]
    assert (note.said["retail"], note.said["resell"], note.why) == ("£185", "£260", "Recommended Sizes: 6-9 only, bigger sizes lose money")


def test_no_people_no_code_blocks_and_no_loose_commas():
    note = read(write_up("PS5 Pro Console", thoughts="JohnSmith#1234 on 07700 900123 says it sells fast.\n```\nps5,pro,-slim\n```\nBots will take most of the stock so resell should hold at £800."))[0]
    assert not re.search(r"JohnSmith|07700|-slim", note.why) and "resell should hold at £800" in note.why
    assert read("Costco tins https://www.costco.co.uk/p/2007494A resell £90, retail £38, easy")[0].said == {"retail": "£38", "resell": "£90"}


# ---- the second look at the repairs (30 Dec 2026) -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("older,newer,title,shown", [
    ("Pokemon 30th Celebration Elite Trainer Box", "Pokemon 30th Celebration ETB", "Pokemon TCG 30th Celebration Elite Trainer Box", ["£90"]),
    ("Nike Air Jordan 4 Retro Black Cat", "Jordan 4 Black Cat", "Air Jordan 4 Retro Black Cat", ["£90", "£150"]),  # perhaps the same one: both, the newest first
])
def test_a_newer_write_up_in_other_words_is_never_hidden_by_an_older_one(fresh, older, newer, title, shown):
    assert [resell for _, resell, _ in told(fresh, write_up(older, resell="£150"), write_up(newer, resell="£90"), title=title)] == shown


@pytest.mark.parametrize("own,other", [("Labubu Big Into Energy Case", "Labubu Big Into Energy Set of 6"), ("Palace Oakley Goggles Black", "Palace Oakley Sunglasses Black")])
def test_a_newer_one_that_may_be_another_product_stands_below_and_with_its_name(fresh, own, other):
    assert [(name, resell) for name, resell, _ in told(fresh, write_up(own, resell="£150"), write_up(other, resell="£999"), title=own)] == [("", "£150"), (other, "£999")]


def test_one_product_below_a_greeting_is_not_several():
    [note] = read("Good evening everyone\n\n" + write_up("Steam Machine 2TB Console", thoughts="Stock is thin in the UK, so it should hold."))
    assert note.why == "Stock is thin in the UK, so it should hold."


def test_a_post_that_links_to_two_releases_is_not_read_as_either(fresh):
    page = "https://uk.topps.com/products/2026-topps-chrome-formula-1"
    both = write_up("2026 Topps Composite Formula 1", link=page).replace(page, page + " https://uk.topps.com/products/2026-topps-composite-formula-1")
    assert not told(fresh, both, title="2026 Topps Formula 1", url=page)


def test_a_newer_one_is_not_hidden_by_the_one_that_links_to_the_page(fresh):
    page = "https://www.argos.co.uk/product/1234567"
    posts = write_up("Sony PS5 Pro Console", resell="£800", link=page), write_up("PS5 Pro Console", resell="£720", link="https://www.very.co.uk/ps5-pro-console/1600999999.prd")
    assert told(fresh, *posts, title="PlayStation 5 Pro Console", url=page)[0][1] == "£720"


@pytest.mark.parametrize("words,figures", [
    ("MacBook https://www.costco.co.uk/p/2007494A retail £1,799 resell £2.4k, sells fast", {"retail": "£1,799", "resell": "£2.4k"}),
    ("Costco tins https://www.costco.co.uk/p/2007494A resell between £85 and £95, easy", {"resell": "between £85 and £95"}),
    ("https://www.costco.co.uk/p/2007494A\nTins retail £38\nPS5 resell £800, still going up", {"retail": "£38"}),
    ("https://www.costco.co.uk/p/2007494A\nRetail £38\nResell £90, easy money", {"retail": "£38", "resell": "£90"}),
])
def test_sums_in_a_remark(words, figures):
    assert [n.said for n in read(words)] == [figures]


@pytest.mark.parametrize("heading", ["Argos Restock 7:30am", "Friday 2nd January", "Smyths Restock"])
@pytest.mark.parametrize("product", ["PS5 Pro Console", "Xbox Series X Console", "Pokemon 30th Celebration Booster Bundle"])
def test_a_heading_that_is_no_release_is_not_put_before_the_product(heading, product):
    assert [n.title for n in read(f"**__⭐ {heading} ⭐__**\n\n**{product}**\n**Price:** £100\n**Resell:** £150\n")] == [product]


def test_two_consoles_in_one_post_are_both_found(fresh):
    both = write_up("PS5 Pro Console", resell="£800", thoughts="") + write_up("Xbox Series X Console", resell="£420", thoughts="Skip this one, margins are dead.")
    assert told(fresh, both, title="Microsoft Xbox Series X Console")[0][1] == "£420"
    assert [n.why.split("\n")[0] for n in read(both)] == [flip_notes.FOR_ALL] * 2


@pytest.mark.parametrize("name,title", [("2026 Topps Update Series", "2026 Topps Update Series Baseball"), ("2026 Topps Composite Formula 1", "Topps Composite Formula 1®")])
def test_a_shortened_name_on_its_own_topps_page(fresh, name, title):
    page = "https://uk.topps.com/pages/topps-page-of-this-release"
    assert [resell for _, resell, _ in told(fresh, write_up(name, link=page), title=title, url=page)] == ["£150+"]


def test_a_remark_above_an_embed_hides_nothing(app):
    head, rest = FIRE_CASTE.split("\n", 1)
    _send(app, post("@everyone live now, resell £95! https://www.warhammer.com/en-GB/shop/fire-caste-special-edition-2026", embeds=[EmbedPayload(title=head, description=rest)], message="5"))
    assert len(app.state.flip_notes.of("Fire Caste (Special Edition)")) == 1


def test_only_the_sentence_about_bots_goes():
    assert read(write_up("PS5 Pro Console", thoughts="Good manual drop, no bots needed. Sells daily at a good margin."))[0].why == "Sells daily at a good margin."


@pytest.mark.parametrize("line", ["Around £479", "Between £540 and £560", "- around £560"])
def test_a_value_below_its_label(line):
    assert "£" in read(f"**__⭐ PS5 Pro Console ⭐__**\n**Resell:**\n{line}\n**Risk:** 1/5\n")[0].said["resell"]


@pytest.mark.parametrize("heading,name", [
    ("PS5 Pro Console - Black Friday", "PS5 Pro Console"), ("PS5 Pro Console - 9am", "PS5 Pro Console"), ("PS5 Pro Console LIVE NOW", "PS5 Pro Console"), ("PS5 Pro Console [Argos]", "PS5 Pro Console"),
    ("PS5 Pro Console - Argos & Smyths", "PS5 Pro Console"), ("PS5 Pro Console - Selfridges Exclusive", "PS5 Pro Console"),
    ("Jellycat Amuseable Rain Drop", "Jellycat Amuseable Rain Drop"), ("Hogwarts Legacy PS5 - The Game", "Hogwarts Legacy PS5 - The Game"), ("The Very Hungry Caterpillar", "The Very Hungry Caterpillar"),
])
def test_what_is_cut_off_a_heading_and_what_is_not(heading, name):
    assert read(write_up(heading))[0].title == name


@pytest.mark.parametrize("url", [
    "https://www.argos.co.uk/browse/toys/pokemon/c:812421", "https://www.argos.co.uk/list/top-toys-2026", "https://www.nike.com/gb/w/mens-jordan-shoes-37eef", "https://uk.topps.com/pages/launch-calendar",
    "https://www.waterstones.com/campaign/signed-exclusive-editions", "https://www.warhammer.com/en-GB/new-and-exclusive"])
def test_more_shelves(url):
    assert page_id(url) == ""
