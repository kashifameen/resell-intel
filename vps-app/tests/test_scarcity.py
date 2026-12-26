"""26 Dec 2026: numbered and capped records against open timed vaults, as the shops themselves write it (services/scarcity.py)."""

from datetime import date

import pytest

from app.services.scarcity import (CAPPED, UNSTATED, VAULT, artist_in, artist_list, edition_kind, is_long_wait, is_numbered, is_timed, on_list, out_date, page_facts, plain, stated_copies,
                                   wait_days, whose)

TODAY = date(2026, 12, 26)

# As the page of FLO's "Therapy At The Club" at Bad World had it on 26 Dec 2026
BAD_WORLD_PAGE = """<html><body><a href="/collections/the-vault">Vaults</a><main id="MainContent"><h1>FLO - Therapy At The Club</h1>
<vault-product-countdown class="vault-product-countdown vault-product-countdown--stacked" data-end-timestamp="1798653600" data-hide-when-expired="true">
<div data-countdown-open-heading><p>Vault Closes In:</p></div><span data-countdown-closed-heading hidden>Vault Closed:</span></vault-product-countdown>
<span>Release Date:&nbsp;<strong><time datetime="2027-03-12" class="metafield-date">March 12, 2027</time></strong> *</span>
<p>FLO's new album pressed to a double LP via Bad World.</p>
<section class="product-recommendations"><p>Another record. Limited to 300 copies, hand-numbered.</p></section></main></body></html>"""
# and Bicep's "Slug" at Blood Records
BLOOD_PAGE = """<html><body><main><h1>Bicep - Slug</h1><div>LIMITED EDITION OF 500</div>
<p>pressed exclusively to double neon yellow and black ripple effect LPs, limited to 500 and hand-numbered.</p>
<li>Release Date: <strong><time datetime="2027-01-29" class="metafield-date">January 29, 2027</time></strong></li></main></body></html>"""


def test_a_vault_clock_on_bad_worlds_page_is_an_open_vault():
    facts = page_facts(BAD_WORLD_PAGE, TODAY)
    assert facts.timed and facts.closes_at == "2026-12-30T18:00:00+00:00" and facts.out_on == "2027-03-12"
    assert facts.copies == "" and not facts.numbered  # the 300 are the next record's
    assert edition_kind(timed=facts.timed, out_on=facts.out_on, today=TODAY) == VAULT and is_long_wait(facts.out_on, TODAY)


def test_blood_records_numbered_run_is_capped():
    facts = page_facts(BLOOD_PAGE, TODAY)
    assert facts.copies == "500" and facts.numbered and not facts.timed and facts.out_on == "2027-01-29"
    assert edition_kind(copies=500, numbered=True, out_on=facts.out_on, today=TODAY) == CAPPED and not is_long_wait(facts.out_on, TODAY)


@pytest.mark.parametrize("text,copies", [
    ("limited to 500", "500"), ("Strictly limited to 750 copies", "750"), ("LP, /1000", "1000"), ("Splatter LP /2,000", "2,000"), ("No. 12/500", "500"),
    ("Limited pressing of 1000", "1000"), ("Limited pressing 300", "300"), ("Hand numbered pressing of 300", "300"), ("Limited 500 pressing", "500"), ("edition of 1,500", "1,500"),
    ("500 numbered copies", "500"), ("Only 250 copies worldwide", "250"), ("Exclusive Signed Print, 150 available", "150"), ("limited to just 100 copies", "100"),
    # no number of copies
    ("Orders are limited to 10 per customer", ""), ("limited to 1 copy per person", ""), ("24/192 FLAC download", ""), ("one of 2024's best albums", ""), ("a pressing of 1994's classic", ""),
    ("the first 100 copies come signed", ""), ("the last 20 copies", ""), ("500 available in stores now", ""), ("Released 12/2026", ""), ("180g vinyl, 45 rpm", ""), ("", "")])
def test_the_stated_number_of_copies(text, copies):
    assert stated_copies(text) == copies


def test_a_number_split_by_tags_is_read_whole():
    assert stated_copies(plain("<p>Limited to <span>3</span><span>50</span> copies</p>")) == "350"


@pytest.mark.parametrize("text,numbered", [("Hand-numbered sleeve", True), ("individually numbered", True), ("This edition is not numbered", False), ("unnumbered", False), ("Red vinyl", False)])
def test_numbered(text, numbered):
    assert is_numbered(text) is numbered


@pytest.mark.parametrize("text,timed", [
    ("Vault Closes In: 4 days", True), ("Made to order", True), ("Order window closes on Sunday", True), ("Not made to order", False), ("Songs from the vault", False), ("Out now on red vinyl", False)])
def test_a_timed_window(text, timed):
    assert is_timed(text) is timed


@pytest.mark.parametrize("said,kind", [
    (dict(copies=2000), CAPPED), (dict(numbered=True), CAPPED), (dict(copies=5000, timed=True, pre_order=True, out_on="2027-06-01"), CAPPED),  # a stated cap wins
    (dict(timed=True), VAULT), (dict(pre_order=True), VAULT), (dict(pre_order=True, out_on="2027-02-24"), VAULT),  # sixty days to the day
    (dict(pre_order=True, out_on="2027-02-23"), UNSTATED), (dict(out_on="2027-06-01"), UNSTATED), ({}, UNSTATED)])
def test_the_kind_of_edition(said, kind):
    assert edition_kind(**said, today=TODAY) == kind


@pytest.mark.parametrize("text,when", [
    ("Release Date Friday 19th February 2027 All pre orders will be dispatched", "2027-02-19"), ("Expected to ship in March 2027", "2027-03"), ("Released: March 12, 2027", "2027-03-12"),
    ("Dispatch date 2027-04-01", "2027-04-01"), ("The album was released on 12 March 1996", ""), ("Release date 31 February 2027", ""), ("Red vinyl", "")])
def test_when_it_comes_out(text, when):
    assert out_date(text, TODAY) == when


def test_a_month_without_a_day_counts_to_its_end():
    assert wait_days("2027-02", TODAY) == 64 and is_long_wait("2027-02", TODAY) and wait_days("2026-11-01", TODAY) == 0 and wait_days("nonsense", TODAY) == 0


@pytest.mark.parametrize("page", ["", "<html>Just a moment...</html>", '<vault-product-countdown data-end-timestamp="soon"></vault-product-countdown>', "<main>" + "<div>" * 3000])
def test_a_page_that_says_nothing_or_nonsense(page):
    facts = page_facts(page, TODAY)
    assert facts.closes_at == "" and facts.copies == "" and facts.out_on == ""


# ---- the A-List ----
@pytest.mark.parametrize("artist,title,about,found", [
    ("FLO", "FLO - Therapy At The Club", "", "FLO"), ("Flo Rida", "Flo Rida - Low", "", ""), ("Florence + The Machine", "x", "", "Florence and the Machine"),
    ("The Beatles", "x", "", "beatles"), ("Slow Country (The)", "x", "", "Slow Country"), ("Haute & Freddy", "x", "", "Freddy"), ("ADÉLA", "x", "", "Adela"),
    ("Tyler, The Creator", "x", "", "Tyler, The Creator"), ("", "petal", "Ariana Grande's 2026 studio album petal", "Ariana Grande"), ("", "locket", "The flow of the record", ""), ("Madra Salach", "x", "", "")])
def test_whose_record_it_is(artist, title, about, found):
    names = ["FLO", "Florence and the Machine", "beatles", "Slow Country", "Freddy", "Adela", "Tyler, The Creator", "Ariana Grande"]
    assert on_list(names, artist, title, about) == found


def test_the_list_as_it_is_typed():
    assert artist_list("Tyler, The Creator\n\n  Fontaines   D.C. \nthe beatles\nBeatles\n") == ["Tyler, The Creator", "Fontaines D.C.", "the beatles"]
    assert artist_list("FLO, Sleep Token; Bicep") == ["FLO", "Sleep Token", "Bicep"] and artist_list("") == artist_list(" \n , ") == []
    assert artist_in("Bicep – Slug") == "Bicep" and artist_in("petal") == "" and whose("Olivia Dean's The Art of Loving") == "Olivia Dean" and whose("A new album") == ""
