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


# ---- the ways shops write it: collected from their pages and from what a reviewer tried ----
@pytest.mark.parametrize("text,copies", [
    ('Limited edition 12" vinyl', ''), ("Limited edition 10'' vinyl", ''), ("Limited edition 12 inch single", ""), ("Limited edition 24-page booklet", ""), ("limited edition 16-track LP", ""),
    ("Limited edition 180-gram vinyl", ""), ("Where Is The Sunshine? / 2001 - an oddity", ""), ("9 / 10 NME", ""), ("2LP / 180 gram", ""), ("24 / 192", ""), ("24/192", ""), ("NME 10/10", ""),
    ("75 signed copies available!", "75"), ("only 300 signed copies available!", "300"), ("300 signed copies available only!", "300"), ("1 of 750", "750"), ("500 copies.", "500"),
    ("Limited edition splatter LP, 500 copies", "500"), ("Ltd to 500", "500"), ("Run Size: 500", "500"), ("Edition: 500 copies", "500"), ("Limited to approx. 500 copies", "500"),
    ("Limited to a total of 500", "500"), ("Not repressed and limited to 500", "500"), ("No repress and limited to 500", "500"), ("Red LP/500", "500"), ("xx/500", "500"), ("500 worldwide", "500"),
    ("Only 500 were pressed", "500"), ("Limited to 1K copies", "1000"), ("Limited to five hundred copies", "500"), ("Their debut EP was limited to 300 copies", ""),
    ("The launch show is limited to 250 people", ""), ("Originally limited to 500 in 2011, now repressed", ""), ("The previous pressing was limited to 500 copies worldwide", ""),
    ("Sold 500 copies worldwide", ""), ("Limited, numbered pressing 750*", "750"), ("numbered 1-500", "500"), ("numbered out of 500", "500"), ("hand numbered to 500", "500"),
    ("Numbered 001 / 1,000", "1,000"), ("Exclusive Limited Pressing: 300 units", "300"), ("SNAP Edition collectors pressing of 500 copies only.", "500"),
    ("is strictly limited to 1000 copies and comes", "1000"), ("150 signed bundles only!", "150"), ("Only 100 Available!", "100"), ("Limited to 500 Neon Orange LP", "500"),
    ("Limited pressing of 1,000 * (500 UK)", "1,000"), ("Limited UK pressing of 300 *", "300"), ("The edition of 250 boxes is a", "250"), ("Limited to 100 x RAWFEAR / 100 x RELIVE", "100"),
    ("limited to 1983 copies", "1983"), ("Limited to 2000", "2000"), ("limited edition of 2025", ""), ("a limited run of 2,000", "2,000"),
    ("Originally released in 1983 in a run of 500, this reissue is limited to 1000 copies", "1000"), ("Limited to 500 copies. Sold out.", "500"), ("one of the Mercury Prize 2025 Albums of the year", ""),
    ("by the 100 artists to watch", ""), ("celebrating 25 years", ""), ("limited to 2 per customer", ""), ("Limited to 50 per household", ""), ("The band sold out 500 dates", ""),
    ("over 500 copies sold", ""), ("First 200 copies are signed", ""), ("Limited to 72 hours", ""), ("Limited edition of 500, sold out in minutes", ""),
    ("Hand-numbered edition of 1500 – limited to 1 per person", "1500"), ("100 copies left", ""), ("Limited to 500 copies, 20 remaining", "500"), ("1 of 1", ""), ("500 copy pressing", "500"),
    ("Exclusive 500 only print signed", "500"), ("Tour limited to 12 dates", ""), ('limited edition 7" (500 copies)', '500'), ("LP – 500 copies worldwide – red", "500"),
    ("500 available in stores now", ""), ("copies: 750", "750"), ("Limited edition (500)", "500"), ("limited edition - 500 copies", "500"), ("Limited pressing 1,500* . ", "1,500"),
    ("pressed on 180g vinyl and limited to 500 copies", "500"), ("no more than 500 copies", "500"), ("Limited to 500 units worldwide, includes 12-page booklet", "500"), ("limited to a run of 500", "500"),
    ("Ltd. 500 copies", "500"), ("limited run of just 300 copies", "300"), ("Numbered Days, 500 copies", "500"), ("It is limited to 10,000 copies", "10,000"), ("limited to 500 people", ""),
    ("Press of 500", "500"), ("limited to only 1000 worldwide!", "1000"), ("strictly limited edition coloured vinyl 12” records featuring remixes", ""), ("Limited to 750 hand-numbered copies", "750"),
    ("Limited to 750 sets worldwide", "750"), ("available in a limited 7,500 pressing", "7,500"), ("£500 limited edition", ""), ("Limited to 14 days", "")])
def test_more_ways_to_state_a_run(text, copies):
    assert stated_copies(text) == copies


@pytest.mark.parametrize("text,numbered", [
    ("Numbered Days", False), ("The numbered edition has sold out", False), ("hand-numbered out of the total number sold at the end of the 24-hour pre-order", False), ("My days are numbered", False),
    ("hand-numbered", True), ("Numbered edition", True), ("Limited & numbered", True), ("individually numbered sleeve", True), ("foil-numbered", True), ("Each copy is numbered", True),
    ("numbered and signed", True), ("First 100 numbered", False), ("sides are numbered", False), ("Limited, numbered pressing", True), ("Hand numbered*", True), ("numbered 1-500", True),
    ("Not numbered", False), ("(numbered)", True), ("Numbered LP", True), ("numbered copies", True)])
def test_more_ways_to_say_numbered(text, numbered):
    assert is_numbered(text) is numbered


@pytest.mark.parametrize("text,out_on,listed", [
    ("Release Date: 12/03/2027", "2027-03-12", None), ("Expected 05.02.2027", "2027-02-05", None), ("Out 12/03/27", "2027-03-12", None), ("Shipping mid-June 2027", "2027-06", None),
    ("Coming 5 March 2027", "2027-03-05", None), ("Street date 5 March 2027", "2027-03-05", None), ("Out 5th September", "", date(2026, 7, 1)), ("Out 5th March", "2027-03-05", date(2026, 12, 1)),
    ("due to be released on the 18th April", "2027-04-18", date(2026, 12, 1)), ("Out 5th September", "", None), ("Release date 5 March 2027. Pre-orders ship from 2 April 2027.", "2027-04-02", None),
    ("Available to pre-order until 5 January 2027. Released 12 March 2027", "2027-03-12", None), ("Pre-orders close 5 January 2027", "", None),
    ("Released digitally on 8 January 2027 and on vinyl on 12 March 2027", "2027-03-12", None), ("Out now. Tour starts 5 March 2027", "", None), ("on tour from 5 March 2027", "", None),
    ("Originally released on 12 March", "", date(2026, 12, 1)), ("ships in 10-12 weeks", "2027-03-20", None), ("Dispatch Q2 2027", "2027-06", None), ("Released 31 February 2027", "", None),
    ("the album is out, featuring 5 marvellous songs", "", None), ("Out on May 2027", "2027-05", None),
    ("The new album by the band will finally be released by Domino Recordings all over the world on Friday 5 March 2027", "2027-03-05", None),
    ("Deliveries expected w/c 15th March 2027", "2027-03-15", None), ("Released: March 12th, 2027", "2027-03-12", None), ("available 24/192", "", None),
    ("Release Date Friday 19th February 2027 All pre orders will be dispatched", "2027-02-19", None), ("released 2027-04-01", "2027-04-01", None), ("Due 14 Feb", "2027-02-14", None),
    ("ships within 2 weeks", "2027-01-09", None), ("Released 12/2026", "", None), ("Playlist 12.5.27 release", "", None)])
def test_more_ways_to_write_a_date(text, out_on, listed):
    assert out_date(text, TODAY, listed) == out_on


@pytest.mark.parametrize("names,artist,title,about,found", [
    (["Pink"], "", "petal", "A hot pink splatter LP", ""), (["Pink"], "", "Something", "Pink vinyl edition of the album", ""), (["P!nk"], "P!nk", "P!nk - Trustfall", "", "P!nk"),
    (["Pink"], "P!nk", "P!nk - Trustfall", "", "Pink"),
    (['The Cure'], 'Olivia Rodrigo', 'Olivia Rodrigo - the cure (The Unraveled Edit)', "The second single from Olivia Rodrigo's third album, 'the cure', comes pressed", ''),
    (['The Cure'], '', 'the cure (The Unraveled Edit)', "The second single from Olivia Rodrigo's third album, 'the cure', comes pressed", ''),
    (['Olivia Rodrigo', 'The Cure'], '', 'the cure (The Unraveled Edit)', "The second single from Olivia Rodrigo's highly anticipated third album", 'Olivia Rodrigo'),
    (["The Cure"], "The Cure", "The Cure - Songs", "", "The Cure"), (["The Cure"], "", "Songs Of A Lost World", "The Cure return with their first album in years", "The Cure"),
    (["The Cure"], "", "Songs", "the cure for boredom", ""), (["The Band"], "", "X", "The band return with a new record", ""),
    (["Fontaines D.C."], "Fontaines DC", "Fontaines DC - Romance", "", "Fontaines D.C."), (['Fontaines DC'], '', 'Romance', "Dublin's Fontaines D.C. return with their fourth album", 'Fontaines DC'),
    (['Fontaines DC'], 'Dublin', 'Romance', "Dublin's Fontaines D.C. return with their fourth album", 'Fontaines DC'), (["REM"], "R.E.M.", "R.E.M. - Monster", "", "REM"),
    (["MIA"], "M.I.A.", "M.I.A. - Kala", "", "MIA"), (["ACDC"], "AC/DC", "AC/DC - Power Up", "", "ACDC"), (["AC/DC"], "ACDC", "ACDC - Power Up", "", "AC/DC"), (["LØLØ"], "LOLO", "LOLO - x", "", "LØLØ"),
    (["LOLO"], "LØLØ", "LØLØ - x", "", "LOLO"), (["Miley Cyrus"], "Miley", "Miley - Bass Persuades", "Miley Cyrus tenth album", "Miley Cyrus"),
    (["Taylor Swift"], "Taylor", "Taylor - x", "about somebody", ""), (["Addison Rae"], "", "Addison", "Addison’s Rae’s debut album Addison comes to pink sparkle", "Addison Rae"),
    (["FLO"], "Flo Rida", "Flo Rida - Low", "", ""), (['FLO'], '', 'Low', "Flo Rida's best", ''), (['FLO'], '', 'Access All Areas', "FLO's debut album", 'FLO'),
    (["Pink"], "Pink Floyd", "Pink Floyd - Animals", "Pink Floyd", ""), (["Pink"], "", "Animals LP", "Pink Floyd return", ""), (["Blue"], "", "Blue Lines", "Massive Attack", ""),
    (["Bicep"], "", "Bicep Slug LP", "", "Bicep"), (["Radiohead"], "", "Radiohead OK Computer LP", "", "Radiohead"),
    (["beabadoobee"], "", "Fake It Flowers", "beabadoobee’s debut album ‘Fake It Flowers’", "beabadoobee"),
    (["Beabadoobee"], "", "Fake It Flowers", "beabadoobee’s debut album ‘Fake It Flowers’", "Beabadoobee"), (["Ariana Grande"], "", "petal", "for fans of Ariana Grande and others", ""),
    (['Ariana Grande'], '', 'petal', "Ariana Grande's 2026 studio album", 'Ariana Grande'), (["Ariana Grande"], "", "petal", "The eighth album from Ariana Grande, petal", "Ariana Grande"),
    (["Fred again.."], "x", "x - y", "Produced by Fred again..", ""), (["Fred again.."], "Fred again..", "Fred again.. - USB", "", "Fred again.."),
    (["Mk.gee"], "Mk.gee", "Mk.gee - Two Star", "", "Mk.gee"), (["Sleep"], "", "x", "Sleep Token return", ""), (["A$AP Rocky"], "ASAP Rocky", "", "", "A$AP Rocky"),
    (["Billie Eilish", "Lana Del Rey"], "Lana Del Rey", "", "", "Lana Del Rey"), (["Dave"], "", "x", "Dave Grohl returns", ""), (["Raye"], "RAYE", "RAYE - x", "", "Raye"),
    (['RAYE'], '', 'x', "South London's RAYE returns", 'RAYE'), (["ROSÉ"], "", "x", "ROSÉ’s debut", "ROSÉ"),
    (["Suki Waterhouse"], "", "x", "Memoir of a Sparklemuffin by Suki Waterhouse. LP", "Suki Waterhouse")])
def test_who_is_on_the_list(names, artist, title, about, found):
    assert on_list(names, artist, title, about) == found


@pytest.mark.parametrize("text,artist", [
    ("Dublin's Fontaines D.C. return", ''), ("Addison’s Rae’s debut album", "Addison Rae"), ("Ariana Grande's 2026", 'Ariana Grande'), ("It's been", ''), ("This year's best", ''),
    ("Olivia Dean's The Art of", 'Olivia Dean'), ("Fontaines D.C.'s fourth", 'Fontaines D.C.'), ("South London's RAYE", ''), ("The band's debut", ''), ("Tyler, The Creator's new", ''),
    ("The Last Dinner Party's debut", 'The Last Dinner Party')])
def test_whose_record_a_description_says_it_is(text, artist):
    assert whose(text) == artist


# ---- the second review, 26 Dec 2026: wordings that were read wrongly ----
@pytest.mark.parametrize("text,copies", [
    ('Remastered from the original analogue tapes and limited to 1,000 copies.', '1,000'), ('Original soundtrack on red vinyl limited to 500 copies', '500'),
    ('Initial pressing of 1,000 copies on clear vinyl', '1,000'), ('Available on vinyl for the first time since 1998 in a limited edition of 750', '750'),
    ('This edition was limited to 500 copies', '500'), ('Cut from the original master tapes and limited to 500 copies worldwide', '500'),
    ('Reissued with its original artwork and limited to 500 copies', '500'), ('Housed in a replica of the original sleeve and limited to 500 copies', '500'),
    ('Returns to vinyl after 20 years in a limited edition of 750', '750'), ('Previously unreleased recordings on clear vinyl limited to 500 copies', '500'),
    ('The Dinked edition was limited to 700 copies', '700'), ('Limited to 500 copies (sold out at source)', '500'), ('The original pressing was limited to 300 copies', ''),
    ('The previous edition of 500 sold out in a day', ''), ('An earlier run of 200 copies', ''), ('It was limited to 500 in 2011', ''),
    ('After a sold-out run of 500 copies the band return', ''), ('Originally pressed in an edition of 250', ''), ('With a total of 14 Grammy Awards to her name', ''),
    ('a total of 18 previously unreleased recordings', ''), ('a total of 17 Grammy nominations', ''), ('a total of 22 UK Top 40 hits', ''), ('a total of 11 Number Ones', ''),
    ('a total of 16 demos and outtakes', ''), ('a batch of 12 demos', ''), ('sold a total of 40,000 records', ''), ('Album sales of 40,000 copies in the UK', ''),
    ('a run of 12 consecutive Top 10 hits', ''), ('expanded edition of 27 recordings', ''), ('a run of 14 sold-out nights at Brixton', ''), ('has won a total of 14.', ''),
    ('a total of 500 copies', '500'), ('Limited to a total of 500', '500'), ('a total run of 500', '500'), ('500 copies on pink vinyl.', '500'),
    ('Banquet Records exclusive: 200 copies on yellow vinyl', '200'), ('Exclusive to Recordstore: 300 copies with signed print', '300'),
    ('1000 copies for the UK. Pink vinyl.', '1000'), ('Third pressing. 500 copies on oxblood.', '500'),
    ('300 clear vinyl & exclusive signed print bundles available now', '300'), ('20 copies in stock', ''), ('Stock: 12 copies', ''), ('Stock: 120', ''),
    ('500 copies in stores now', ''), ('LTD ED of 500', '500'), ('Limited Ed. of 500', '500'), ('Ltd Ed 500 copies', '500'), ('LTD 500', '500'), ('LTD. 500 ONLY', '500'),
    ('1 of 500 on red vinyl', '500'), ('Limited to 300pcs', '300'), ('RSD exclusive. Quantity: 1500', '1500'), ('Limited quantity: 250', '250'),
    ('Limited edition pink vinyl of 500 copies', '500'), ('Yellow Vinyl 2LP #/500', '500'), ('Limited edition of 500 red vinyl', '500'),
    ('Limited edition of 500 on 180g vinyl', '500'), ('a run of 500 hand-numbered records', '500'), ('A pressing of 1000 across two colours', '1000'),
    ('one of 12 in the series', ''), ('Limited edition of 500 for fans of the band', '500'), ('Limited to 500 worldwide for fans', '500'), ('Ltd 180 gram vinyl', ''),
    ('Limited 2025 repress', ''), ('limited to 500 sold-out club shows', '')])
def test_runs_and_other_numbers(text, copies):
    assert stated_copies(text) == copies


@pytest.mark.parametrize("text,yes", [
    ('Numbered blue vinyl', True), ('Numbered transparent vinyl', True), ('Numbered translucent orange LP', True), ('numbered double LP', True), ('Numbered boxset', True),
    ('Numbered hardback slipcase', True), ('Includes a numbered booklet', True), ('Numbered lyric sheet', True), ('numbered lithograph', True),
    ('Numbered indie exclusive', True), ('Numbered Dinked edition', True), ("Numbered collector's edition", True), ('Eels - Numbered Days LP', False),
    ('Numbered Days on blue vinyl', False), ('numbered among the greats', False), ('the crowd numbered 500', False), ('They numbered thousands', False)])
def test_what_is_numbered(text, yes):
    assert is_numbered(text) is yes


@pytest.mark.parametrize("text,yes", [
    ('Available for 48 hours only. Every copy hand-numbered.', True), ('Pre-orders close Sunday 3 January at 6pm.', True), ('Vault open until Sunday 6pm', True),
    ('Available for one week only', True), ('This variant is only available until midnight on Sunday', True), ('Pre-order closes 10 January', True),
    ('We will press as many as are ordered', True), ('We press exactly the number ordered', True), ('Limited to the number of pre-orders received', True),
    ('Limited-time pressing', True), ('Pressed on demand', True), ('Pre-orders close when they are sold out', False), ('Not made on demand', False),
    ('Songs from the open road', False), ('available for 20 years', False), ("in clubs for the first time limited edition vinyl", False)])
def test_what_is_made_as_long_as_it_is_ordered(text, yes):
    assert is_timed(text) is yes


@pytest.mark.parametrize("text,day,listed", [
    ('released on April 16, 1999', '', ''), ('Released on 29 August 1994 on Creation Records', '', '2026-06-01'),
    ('Live at The Paris Theatre, 13 January 1972. Out now', '', '2024-12-01'), ('Released on May 16, 1966', '', '2026-03-01'), ('Released on 12 March 1997', '', ''),
    ('Ships end of March 2027', '2027-03', ''), ('Shipping by the end of March 2027', '2027-03', ''), ('Expected end of March 2027', '2027-03', ''),
    ('Due end of March 2027', '2027-03', ''), ('Will ship on or before 12 March 2027', '2027-03-12', ''), ('Release date is now 12 March 2027', '2027-03-12', ''),
    ('Shipping week ending 12 March 2027', '2027-03-12', ''), ('Dispatch of pre-orders: 12 March 2027', '2027-03-12', ''),
    ('The 7" single is released on 12 March 2027', '2027-03-12', ''), ('Released 12 March 2027. Ships end of May 2027', '2027-05', ''),
    ('Out now. Pre-orders close 12 March 2027', '', ''), ('The first single is released on 12 January 2027', '', ''), ('Release window ends 12 March 2027', '', '')])
def test_days_to_come_and_days_long_past(text, day, listed):
    assert out_date(text, TODAY, date.fromisoformat(listed) if listed else None) == day


@pytest.mark.parametrize("names,artist,title,about,found", [
    (['Gorillaz'], '', 'The Mountain', 'Gorillaz 9th studio album The Mountain comes exclusively pressed', 'Gorillaz'),
    (['Noah Kahan'], '', 'The Great Divide', 'The new album from 2x Grammy Nominee Noah Kahan', 'Noah Kahan'),
    (['Olivia Dean'], '', 'x', 'BRIT Award Winner Olivia Dean returns', 'Olivia Dean'),
    (['Charli XCX'], '', "brat and it's completely different", 'Charli xcx delivers the remix album', 'Charli XCX'),
    (['Blossoms'], '', 'Gary', 'Blossoms 5th album', 'Blossoms'), (['The Marías'], '', 'Submarine', 'The Marías breakthrough album', 'The Marías'),
    (['Aerosmith'], '', 'One More Time', 'Rock legends Aerosmith unite with YUNGBLUD', 'Aerosmith'),
    (['Sparks'], '', 'MAD!', 'Sparks, brothers Ron and Russell Mael, are back', 'Sparks'),
    (['Drake'], '', '$ome $exy $ongs 4 U', 'The joint album from PartyNextDoor and Drake', 'Drake'),
    (['Twenty One Pilots'], '', 'Breach', 'The eighth album by twenty one pilots', 'Twenty One Pilots'), (['Drake'], '', 'x', 'Drake Bell returns', ''),
    (['Pink'], '', 'x', 'Pink vinyl for the first time', ''), (['Dave'], '', 'x', 'Produced by Dave and others', ''), (['Dave'], '', 'x', 'for fans of Raye and Dave', ''),
    (['Sleep Token'], '', 'x', 'a band you may like if you like sleep token', ''), (['Blur'], '', 'x', 'Blur and noise on every side', ''),
    (['Hope'], '', 'x', 'Hope Sandoval sings', '')])
def test_whose_record_a_shops_words_say_it_is(names, artist, title, about, found):
    assert on_list(names, artist, title, about) == found


def test_numbered_and_as_many_as_are_ordered_is_a_vault():
    for words in ("Available for 48 hours only. Every copy hand-numbered.", "Pre-orders close Sunday 3 January at 6pm. We press exactly the number ordered and each copy is hand-numbered."):
        assert is_numbered(words) and edition_kind(numbered=True, timed=is_timed(words), today=TODAY) == VAULT
        assert edition_kind(copies=500, numbered=True, timed=True, today=TODAY) == CAPPED  # a number is a number


# ---- the check of those fixes, 26 Dec 2026: what they had broken, and as many that must stay ----
@pytest.mark.parametrize("text,copies", [
    ('The debut album from Wunderhorse on cream vinyl limited to 500 copies.', '500'),
    ("Cara Delevingne's debut album pressed exclusively to marble LP limited to 500 copies via Bad World", '500'),
    ('Debut single on 7" vinyl limited to 250 copies', '250'), ("The band's last album on marbled vinyl limited to 750 copies", '750'),
    ("Sprints' debut album pressed on red vinyl in a limited run of 1,000 copies.", '1,000'), ('Debut album on red vinyl limited to 500 copies', '500'),
    ('Their debut EP was limited to 300 copies.', ''), ('The last album, which was limited to 300 copies, sold out in a day.', ''),
    ('The first pressing was limited to 500 copies. This is a black vinyl repress.', ''), ('The 2019 pressing was limited to 500 copies and now sells for £150', ''),
    ('The Record Store Day edition was limited to 1000 copies. This is the standard black vinyl.', ''), ("The band's first LP was limited to 200 copies.", ''),
    ('Back in print after selling out of its limited run of 500 copies in 2012.', ''), ('Unavailable since a limited run of 500 copies in 2009.', ''),
    ('The original 1969 UK Vertigo pressing of 500 copies is one of the rarest records in the world.', ''),
    ('The first pressing was limited to 500 copies. This is an open repress on black vinyl.', ''), ('The tour edition was limited to 300 copies.', ''),
    ('The second pressing was limited to 500 copies and sold out.', ''), ('This pressing was limited to 500 copies worldwide', '500'),
    ('The Dinked edition was limited to 500 copies', '500'), ('Limited to 500 featuring bonus remixes', '500'), ('Limited to 500 - includes unreleased demos', '500'),
    ('Limited edition of 500 featuring two live recordings', '500'), ('Limited to 300 exclusively through our stores', '300'),
    ('Limited to 500 only through independent shops', '500'), ('Limited to 1000 - indie record shops only', '1000'),
    ('Limited to 500 hand-numbered red vinyl albums', '500'), ('Red vinyl LP. Limited to 500 featuring three bonus remixes.', '500'),
    ('Clear vinyl LP. Limited to 300 exclusively through our stores.', '300'), ('Limited to 300 across our stores', '300'), ('Limited to 500 via indie shops', '500'),
    ('Limited to 500, sold at shows', '500'), ('Limited to 250 people', ''), ('A run of 20 sold-out shows', ''), ('A run of 14 number one singles', ''),
    ('A total of 14 Grammy Awards', ''), ('a run of 12 sold out UK arena shows', ''), ('Red vinyl. Straight in at number one, 35,000 copies in week one.', ''),
    ('Red vinyl. Warehouse find, 40 copies with corner dings.', ''), ('HMV Leeds: 15 copies in', ''), ('HMV Leeds: 15 copies in stock', ''),
    ('Red vinyl: 300 copies in a hand-stamped sleeve', '300'), ('Red vinyl, 300 copies on red wax', '300'), ('300 copies in the UK', '300'),
    ('Red, 500 copies across our shops', ''), ('Straight in, 900 copies in its first week', ''), ('Limited edition LP. Max Qty: 45', ''),
    ('Limited edition. Remaining quantity: 45', ''), ('Limited per customer. Max Qty: 10', ''), ('Limited edition. Order quantity: 10', ''),
    ('Limited edition. Available quantity: 45', ''), ('A total of 500 were pressed.', '500'), ('Total of 500 worldwide.', '500'),
    ('A small batch of 300 on red vinyl.', '300'), ('Pressing quantity: 500', '500'), ('Pressing Qty: 1000', '1000'), ('Limited edition. Quantity: 500 copies', '500'),
    ('RSD 2027 exclusive. Quantity: 1500 copies', '1500'), ('Copies available: 300 worldwide', '300'), ('A total of 500 were pressed on red vinyl.', '500'),
    ('Red vinyl. Pressing quantity: 500', '500'), ('Limited edition red vinyl LP. Quantity: 500 copies', '500'), ('Quantity: 500', ''),
    ('Limited edition. Quantity: 500', '500'), ('Copies available: 12', ''), ('Copies available: 300 in store', ''), ('A total of 500 fans voted', ''),
    ('A total of 500 were sold in a day', ''), ('A batch of 12 new songs', ''), ('A total of 40 on the guest list', ''),
    ('This edition is limited to 500 copies after the original pressing of 300 sold out', '500'),
    ('The previous pressing was limited to 500 copies. This one is limited to 1000 copies', '1000'), ('Taken from the original tapes and limited to 500 copies', '500'),
    ('From the original 1973 master tapes in an edition of 500', '500'), ('The original album artwork, limited to 500 copies', '500'),
    ('Limited to 500 copies. The first pressing sold out in a day', '500'), ('First ever vinyl pressing, limited to 500 copies', '500'),
    ('First pressing limited to 500 copies', '500'), ('First pressing of 500 on red vinyl', '500'), ('First time on vinyl since 1994. Limited to 1000', '1000'),
    ('First vinyl release since the original 1994 issue, limited to 1000', '1000'), ('Limited to 500 copies for the UK tour', '500'),
    ('Limited to 500 copies with signed art cards', '500'), ('limited to 500 signed albums', '500'),
    ("Fontaines D.C.'s debut album pressed on red vinyl and limited to 500 copies.", '500'), ('Debut LP on clear vinyl limited to 300 copies', '300'),
    ("Wet Leg's self-titled debut album on yellow vinyl limited to 1000 copies worldwide", '1000'),
    ('Their last record before the split on splatter vinyl limited to 500 copies', '500'), ('The Debut EP on pink vinyl in a limited edition of 300', '300'),
    ('The long-awaited debut album in a limited run of 1,000 copies on blue vinyl', '1,000'), ('Their stunning debut LP in an exclusive pressing of 500', '500'),
    ('Debut album, limited to 500 copies.', '500'), ('The debut album is limited to 500 copies.', '500'),
    ('Blood Records exclusive, hand-numbered and limited to 500 copies.', '500'), ('Dinked Edition 312. Limited pressing of 1000.', '1000'),
    ('Assai Obi Edition, limited to 300 copies, hand numbered.', '300'), ('Rough Trade Exclusive - Limited to 1000 copies on Coke bottle clear vinyl', '1000'),
    ('Banquet exclusive limited to 400 on lilac vinyl with signed print', '400'), ('Indies only transparent red vinyl, limited to 2,000 units.', '2,000'),
    ('Limited to 500 including unreleased demos', '500'), ('Strictly limited to 300 featuring previously unreleased demos', '300'),
    ('Limited to 750 - features three live performances', '750'), ('Limited pressing of 1000 featuring exclusive remixes', '1000'),
    ('Limited to 500 copies including unreleased demos', '500'), ('Limited to 500 with bonus demos', '500'), ('Edition of 500 collecting the early singles', '500'),
    ('Limited to 500 hand numbered coloured vinyl singles', '500'), ('Limited to 1000 gathering their classic early singles', '1000'),
    ('A total of 500 have been made.', '500'), ('A total of 300 made, all on splatter vinyl.', '300'), ('A total of 500 copies have been pressed.', '500'),
    ('Only a total of 250 were made.', '250'), ('One batch of 500 pressed worldwide.', '500'), ('Run quantity: 750', '750'), ('Edition quantity: 300 copies', '300'),
    ('Record Store Day release. Quantity: 1000 units worldwide', '1000'), ('Pressing run: 500', '500'), ('Pressing size: 500', '500'),
    ('RSD First. Quantity: 1,500', '1,500'), ('Limited edition Units: 300', '300'), ('Copies: 300', '300'), ('Total available: 500 copies worldwide', '500'),
    ('LTD to 500', '500'), ('Ltd. to 500 copies', '500'), ('Splatter 2LP (/500)', '500'), ('Red LP - 500 only', '500'), ('Hand-numbered /300', '300'),
    ('Numbered out of 1,000', '1,000'), ('Each copy numbered 1 to 500', '500'), ('only 500 made', '500'), ('Only 300 pressed worldwide', '300'),
    ('one of only 200 copies', '200'), ('Ltd Edition - 500 copies', '500'), ('Exclusive blue vinyl pressing of 500 copies for Rough Trade', '500'),
    ('Repress limited to 300 copies on black vinyl', '300'), ('Reissue of the 1983 classic, limited to 1000 copies', '1000'),
    ('New 2027 pressing limited to 700', '700'), ('Second pressing limited to 500 copies', '500'), ('First pressing limited to 500 copies on red vinyl', '500'),
    ('First ever vinyl pressing. 1000 copies worldwide.', '1000'), ('Vinyl debut! Limited to 500 copies', '500'),
    ('Bad World exclusive liquid filled LP limited to 300 copies', '300'), ('Zoetrope picture disc, 2000 copies only', '2000'),
    ('Limited to 1,500 copies across all UK indies', '1,500'), ('Tour edition of 350 copies', '350'), ('Limited deluxe box set of 1,000 copies', '1,000'),
    ('Numbered box set limited to 2500 worldwide', '2500'), ('Strictly one pressing of 500', '500'), ('There are only 500 copies of this pressing', '500'),
    ('Just 100 signed copies', '100'), ('The first pressing was limited to 300 copies and is now highly sought after.', ''),
    ('The first vinyl edition was limited to 1000 copies and changes hands for £200.', ''),
    ('The 2015 vinyl was limited to 300 copies and has been unavailable since.', ''), ('The first run was limited to 200 copies. Now back on black vinyl.', ''),
    ('The 2012 release was limited to 500 copies and long out of print. Here it is again on black vinyl.', ''),
    ('The self-released version was limited to 100 copies.', ''), ('Out of print since the limited edition of 300 copies in 2014.', ''),
    ('The original 1977 self-released private pressing of 500 copies fetches thousands.', ''), ('The original pressing of 500 copies is long gone.', ''),
    ('Previously limited to 500 copies, now an open repress.', ''), ('Originally limited to 300 copies.', ''), ('Their first album had a run of 300 copies.', ''),
    ('Our previous edition of 500 sold out in a day.', ''), ('Initial copies were limited to 500.', ''), ('The initial run was limited to 500 copies.', ''),
    ('The colour variant was limited to 500 copies and has sold out, this is black vinyl.', ''),
    ('The blue vinyl was limited to 500 copies and is no longer available.', ''), ('Winner of 14 Grammy Awards', ''), ('Their 12th studio album', ''),
    ('UK tour: 14 dates in March', ''), ('Number 1 in 12 countries', ''), ('Peaked at number 23 on the UK album chart', ''), ('spent 40 weeks in the Top 100', ''),
    ('It has sold over 10,000 copies', ''), ('The album was a sleeper hit, 40,000 copies in its first week.', ''),
    ('Straight in at number one, 35,000 copies in week one', ''), ('Her debut went gold, 100,000 copies in the UK', ''), ('A cult hit: 20,000 copies across Europe', ''),
    ('Includes a 24 page booklet', ''), ('180g black vinyl', ''), ('Running time 45 minutes', ''), ('12 tracks', ''), ('Playing time: 43:12', ''),
    ('Recorded in 1973 at Abbey Road', ''), ('45 RPM', ''), ('Cat no: DOC 312LP', ''), ('Catalogue number: 45612', ''), ('Barcode 5051234567890', ''),
    ('The lead single is one of 12 on the LP', ''), ('one of 11 on the new album', ''), ('One of 10 on the vinyl', ''), ('one of 20 in the series', ''),
    ('one of 50 records to hear before you die', ''), ('Only 20 left in stock', ''), ('Stock: 45', ''), ('In stock: 12', ''), ('Stock level: 120 units', ''),
    ('Qty: 45', ''), ('Quantity: 12', ''), ('Only 20 copies in stock', ''), ('20 copies left', ''), ('Last 15 copies', ''), ('Max quantity: 10', ''),
    ('Limited edition LP. Max quantity: 10', ''), ('Limited Edition Vinyl | Qty: 45', ''), ('Limited edition vinyl. Remaining quantity: 45', ''),
    ('Exclusive red LP. Order quantity: 20', ''), ('Limited edition vinyl. Total stock: 120', ''), ('Rough Trade East: 12 copies on the shelf', ''),
    ('Price £29.99, 20 copies in Manchester', ''), ('Order limit: 10', ''), ('Limited to 1 per customer', ''), ('Limited to 10 per household', ''),
    ('Capped at 10 per person', ''), ('Limited to 500 fans at the Brixton show', ''), ('Capacity limited to 250 people', ''),
    ('Universal Music Operations Ltd 2026', ''), ('Domino Recording Co Ltd, 50 Atlantic Road', ''), ('The band celebrate 30 years', ''),
    ('A run of 14 dates in the UK', ''), ('a run of 12 sold out London shows', ''), ('Tracklist: 1. Intro 2. Slug 3. 500 Miles', ''),
    ('500 Days of Summer soundtrack LP', ''), ('The Proclaimers - I\'m Gonna Be (500 Miles) 12"', ''), ('a total of 14 weeks at number one', ''),
    ('a total of 100 million streams', ''), ('with a total of 12 songs', ''), ('a total of 23 pieces of music', ''), ('Blink-182 limited edition LP', ''),
    ('Sum 41 - limited edition vinyl', ''), ('Level 42 limited vinyl', ''), ("Limited edition of Sum 41's", ''), ('Ships 12/03/2027', ''),
    ('Limited edition LP £28.99', ''), ('The Limited 12" Mix', ''), ('First 100 orders get a signed print', ''), ('First 500 copies include a bonus 7"', ''),
    ('The first 250 come with a signed insert', ''), ('Limited edition. Choose from 10 different colours', ''),
    ('Also available: 20 other classic Blue Note LPs available', '')])
def test_a_run_is_that_of_this_pressing(text, copies):
    assert stated_copies(text) == copies


@pytest.mark.parametrize("text,yes", [
    ('The band sat down and they hand-numbered every copy.', True), ("Vinyl's days were said to be numbered but the LP is back.", False),
    ('They numbered the days until the LP', False), ('Hand-numbered red vinyl', True), ('Their days are numbered', False),
    ('each copy individually numbered by the band', True), ('numbered red marbled vinyl', True), ('Individually numbered on the obi strip', True),
    ('Numbered edition of 500', True), ('Numbered, signed and sealed', True), ('The band sat down and they hand-numbered every copy', True),
    ('They individually numbered each sleeve at the pressing plant', True), ('They hand numbered all of these themselves', True),
    ('For the fans numbered edition', True), ('Numbered red and black splatter vinyl', True), ('Numbered gatefold', True), ('Comes numbered.', True),
    ('Each sleeve is numbered by hand', True), ('a numbered, die-cut sleeve', True), ('Numbered 180g LP', True), ('A numbered run on red', True),
    ('numbered foil stickers', True), ('Machine numbered', True), ('each one numbered', True), ('numbered tote and LP bundle', True),
    ('Their days may be numbered but this LP says otherwise', False), ("Vinyl's days were said to be numbered but the LP is back", False),
    ('Her days in the city felt numbered so this record is a farewell LP', False), ('The collective numbered nine members when this LP was made', False),
    ("The band's days seemed numbered until this third LP", False), ('the audience numbered thousands', False), ('Days Are Numbered LP', False),
    ('Not hand numbered', False), ('unnumbered edition', False), ('the sides are not numbered', False), ('Copies numbered 1 to 100 are signed', True),
    ('The numbered version is sold out', False), ('the days are numbered for this limited edition', False), ('Numbered Account by the Swiss duo LP', False)])
def test_copies_get_numbers_and_days_do_not(text, yes):
    assert is_numbered(text) is yes


@pytest.mark.parametrize("text,yes", [
    ('Hand-numbered. Only available until they sell out', False), ('Only available until stocks last', False),
    ("This numbered edition is only available until they're gone", False), ('Limited edition only available until stocks run out', False),
    ('Hand-numbered red vinyl. Only available until sold out.', False), ('Red vinyl. Only available until stocks last.', False),
    ('Only available until all copies are gone', False), ('Only available until we run out', False), ('Only available until the last copy is sold', False),
    ('Only available until supplies last', False), ('Only available until gone', False), ('Only available until Sunday', True), ('Only available until 5 January', True),
    ('only available until the vault closes', True), ('Only available until midnight', True),
    ('If the quantity ordered exceeds our allocation we will refund you', False), ('We will press the exact quantity ordered', True),
    ('pressed to match the number ordered', True), ('Vault closes Sunday 6pm', True), ('Pre-orders close on Sunday at midnight', True),
    ('Pressed to order after the window closes', True), ('Only available until sold out', False), ('Only available until stock runs out', False),
    ('Only available while stocks last', False), ('We may cut orders if the number ordered exceeds our stock', False), ('Order window closes 3 January', True),
    ('Pre-order ends 3 January', True), ('As many as are ordered will be made', True), ('Open edition', True), ('Timed edition', True), ('Limited time vinyl', True),
    ('Music from the vault. Open your ears', False), ('Pre-orders close once we hit 500', False), ('Pre-orders close when sold out', False),
    ('Pre-orders will close if we sell out', False), ('Not on a timed release', False), ('available for the first time only on vinyl', False)])
def test_until_sold_out_is_no_window(text, yes):
    assert is_timed(text) is yes


@pytest.mark.parametrize("names,about,found", [
    (['Dave'], 'Produced by Mark Ronson and Dave, the new album from the Leeds band', ''),
    (['Slayer'], "Inspired by Black Sabbath and Slayer, the Leeds band's debut album", ''), (['Bicep'], 'Remixed by Four Tet and Bicep for the club', ''),
    (['Pink'], 'The debut album from Sprints. Pink gatefold sleeve', ''), (['Blue'], 'The new LP by Squid. Blue vinyl', ''),
    (['Radiohead'], 'The new album from Squid. Radiohead collaborator Nigel Godrich mixes', ''),
    (['Slipknot'], 'Slipknot frontman Corey Taylor returns with his second solo album', ''),
    (['Radiohead'], 'Radiohead, Portishead and Massive Attack are the touchstones on this debut', ''),
    (['Sparks'], 'Sparks fly on the second album from the Leeds quartet', ''),
    (['English Teacher'], 'English teacher turned songwriter Holly Jones releases her debut LP', ''),
    (['Pale Waves'], 'Pale waves of guitar wash over the third LP from Bdrmm', ''), (['Nirvana'], 'Nirvana producer Steve Albini recorded this', ''),
    (['Gorillaz'], 'Gorillaz 9th studio album', 'Gorillaz'), (['Sparks'], 'Sparks, brothers Ron and Russell Mael, return', 'Sparks'),
    (['Charli xcx'], 'Charli xcx returns with her sixth album', 'Charli xcx'), (['Twenty One Pilots'], 'The new album by twenty one pilots', 'Twenty One Pilots'),
    (['Noah Kahan'], 'The new album from Grammy nominee Noah Kahan', 'Noah Kahan'), (['Dave'], 'The new album by Dave', 'Dave'),
    (['Slayer'], "Slayer's third album on red vinyl", 'Slayer'), (['Bicep'], 'The third album from Belfast duo Bicep', 'Bicep'),
    (['English Teacher'], 'English Teacher release their second album', 'English Teacher'), (['Pale Waves'], "Pale Waves' new album", 'Pale Waves'),
    (['Charli XCX'], 'The new album from Charli xcx', 'Charli XCX'), (['Self Esteem'], 'Self esteem is a theme on the record from Dave', ''),
    (['Radiohead'], "Radiohead's ninth album", 'Radiohead'), (['Radiohead'], 'Radiohead, A Moon Shaped Pool on white vinyl', 'Radiohead'),
    (['Oasis'], 'Produced by Owen Morris. Oasis release their debut album', 'Oasis'),
    (['Fontaines D.C.'], "Dublin's Fontaines D.C. return with Romance", 'Fontaines D.C.'), (['Mogwai'], 'For fans of Slint, Tortoise and Mogwai', ''),
    (['Mogwai'], 'Members of Slint and Mogwai join forces', ''), (['Dave'], 'Produced by Mark Ronson and Dave, the new album arrives on red vinyl', ''),
    (['Slayer'], "Inspired by Black Sabbath and Slayer, the Leeds band's debut is a beast", ''),
    (['Radiohead'], 'Influenced by My Bloody Valentine and Radiohead, this is a debut to treasure', ''), (['Bicep'], 'Remixed by Bicep for the club', ''),
    (['Bicep'], 'Remixes by Four Tet and Bicep', ''), (['Radiohead'], 'Radiohead drummer Philip Selway returns with his third solo album', ''),
    (['Radiohead'], 'Radiohead producer Nigel Godrich is at the controls', ''), (['Sublime'], 'Sublime indie pop from Glasgow, pressed on blue vinyl', ''),
    (['Madness'], 'Madness reigns on the third album from the Bristol noise trio', ''), (['Hope'], 'Hope springs eternal on this gorgeous debut', ''),
    (['Placebo'], 'Placebo return with their eighth album', 'Placebo'), (['Gorillaz'], 'Gorillaz tribute album by the string quartet', ''),
    (['Radiohead'], 'Radiohead covers album from the Royal Philharmonic', ''), (['Blue'], 'The new album by Wet Leg. Blue sleeve and lyric sheet', ''),
    (['Dave'], 'The new album by Olivia Dean. Dave guests on one track', ''), (['New Order'], 'New order of the acclaimed album just landed', ''),
    (['White Lies'], 'White lies and dark secrets abound on the debut from Mary Jones', ''),
    (['Simple Minds'], 'Simple minds will find this one hard work, a noise LP', ''), (['Glass Animals'], 'Glass animals adorn the sleeve of this debut by Kiran', ''),
    (['Dry Cleaning'], 'Dry Cleaning return with their third album', 'Dry Cleaning'), (['Drake'], 'Drake Bell returns with new album', ''),
    (['Drake'], 'Nick Drake reissue on black vinyl', ''), (['Drake'], 'The final album by Nick Drake returns to vinyl', ''),
    (['The Used'], 'The Used return with their ninth album', 'The Used'), (['Pink'], 'Pink vinyl limited to 500 copies', ''),
    (['Pink'], 'Pink and blue splatter vinyl', ''), (['Raye'], 'The debut album from RAYE on clear vinyl', 'Raye'),
    (['Dave'], 'South London rapper Dave returns with his third album', 'Dave'), (['Charli XCX'], 'The sixth album by Charli xcx', 'Charli XCX'),
    (['Bicep'], 'Bicep return with Chroma', 'Bicep'), (['Fred again..'], 'The new album from Fred again.. on clear vinyl', 'Fred again..'),
    (['Dave'], 'Dave Gahan and Soulsavers team up', ''), (['Oasis'], 'Oasis return with a reissue', 'Oasis'), (['Oasis'], 'An oasis of calm', ''),
    (['Oasis'], 'A tribute by strings to Oasis', ''), (['Suede'], 'Suede sleeve LP limited', ''), (['Elbow'], 'The tenth album from Elbow', 'Elbow'),
    (['Lorde'], 'Lorde is back with Virgin', 'Lorde'), (['Bjork'], 'Björk returns with a new LP', 'Bjork'), (['Slowdive'], 'For fans of Slowdive and Ride', ''),
    (['Ride'], 'For fans of Slowdive and Ride', ''), (['Slowdive'], 'Recommended if you like Slowdive', ''), (['Slowdive'], 'Reminiscent of Slowdive', ''),
    (['Muse'], 'A tribute to her muse by the poet', ''), (['Adele'], 'Songwriter to the stars, from Adele to Dua Lipa, steps out alone', ''),
    (['Adele'], 'The debut solo album from Adele and Dua Lipa songwriter Tobias', ''), (['Stormzy'], 'The debut from Croydon. Stormzy approves', ''),
    (['Blossoms'], 'Blossoms fall on this quiet folk record from Kent', ''), (['Mogwai'], "Produced by Mogwai's Barry Burns", ''),
    (['Low'], 'Low lights, slow songs', ''), (['Sleaford Mods'], 'Sleaford Mods return', 'Sleaford Mods'),
    (['Portishead'], 'Portishead singer Beth Gibbons returns with her solo debut', ''), (['Swans'], 'Swans glide across the cover of this LP', '')])
def test_who_is_only_mentioned_is_not_the_artist(names, about, found):
    assert on_list(names, "", "", about) == found


@pytest.mark.parametrize("text,day", [
    ('Free UK delivery to the end of March 2027. In stock now.', ''), ('Dispatch by the end of March 2027', '2027-03'),
    ('The first 7" single is released on 12 January 2027', ''), ('The 7" single is released on 12 January 2027', '2027-01-12'),
    ('Released at the end of March 2027', '2027-03')])
def test_a_date_that_is_about_something_else(text, day):
    assert out_date(text, date(2026, 12, 26)) == day


# ---- the last check, 26 Dec 2026: sentences whose answers were written down before any version read them ----

@pytest.mark.parametrize("text,copies", [
    ('Geese - Getting Killed. Indies-only cloudy blue vinyl, one pressing of 1,500 worldwide.', '1,500'), ('Pressed on 180g eco-mix vinyl. 750 copies.', '750'),
    ('500 copies on neon pink vinyl with a fold-out poster', '500'), ('Edition of 300 copies in a hand-screened sleeve, each one stamped by the band.', '300'),
    ("We've only pressed 400 of these so don't hang about!", '400'), ('Only 250 of these have been pressed.', ''),
    ('Dinked Edition #355: transparent orange vinyl, bonus flexi disc, signed print. 800 copies only.', '800'),
    ('DINKED ARCHIVE EDITION. * Marbled vinyl * Numbered obi * Limited pressing of 700 *', '700'), ('Limited Edition Splatter Vinyl (500 Copies)', '500'),
    ('Yellow 7", limited to 300 copies worldwide, no repress.', '300'), ('Ltd edition of 1000 on gold vinyl. Will not be repressed.', '1000'),
    ('Limited to just 200 hand-numbered copies, each with a unique lathe cut.', '200'),
    ('RSD Black Friday 2026 title. 2,200 copies pressed for the UK and Europe.', '2,200'),
    ('Record Store Day 2027 exclusive. 1,000 numbered copies on white vinyl.', '1,000'), ('Worldwide edition: 3000', '3000'),
    ('Pressing info: 300 x red, 200 x blue, 100 x splatter', ''), ('Pressing of 100 on clear with black smoke', '100'), ('A one-time pressing of 1000 units.', '1000'),
    ('This is a strictly limited one-off pressing of 600 copies.', '600'), ('Rough Trade exclusive edition of 500 with alternate artwork', '500'),
    ('Limited to 1000 copies on translucent green vinyl. The black vinyl edition is unlimited.', '1000'), ('Limited cream vinyl of 500 copies', '500'),
    ('Limited 12" of 300', '300'), ('Limited edition box set of 500 copies with lithograph and tote', '500'),
    ('Super deluxe box, limited to 2,500 numbered units', '2,500'), ('Box set of 10 LPs in a lift-off lid box. Limited edition.', ''),
    ('Limited edition box set of 12 LPs', ''), ('Limited deluxe boxset of 6 x 180g LPs, 1,500 copies worldwide', '1,500'),
    ('Limited Edition of 1500: oxblood vinyl, gatefold sleeve, printed inners', '1500'), ('LIMITED EDITION 500 COPIES', '500'), ('LIMITED EDITION - 1000 ONLY', '1000'),
    ('Limited edition (1,000 worldwide) blue marble vinyl', '1,000'), ('Edition size: 350', '350'), ('Number of copies: 500', '500'), ('No. of copies: 500', '500'),
    ('Copies pressed: 500', '500'), ('Units made: 1,000', '1,000'), ('Number pressed: 666', '666'), ('Quantity pressed: 300 copies', '300'),
    ('RSD Exclusive Release. Quantity: 2000', '2000'), ('Release type: RSD Exclusive. Qty: 1500', '1500'), ('Limited edition. Units: 750', '750'),
    ('Limited edition gold vinyl. Quantity: 85', ''), ('Limited edition cassette. Quantity: 50 copies', '50'),
    ('Limited lathe-cut 7", quantity: 40 copies worldwide', '40'), ('There were only 500 pressed so grab one while you can.', '500'),
    ('This Indies Exclusive was limited to 500 copies worldwide - we have a handful left', '500'),
    ('The Blood Records variant was limited to 1000 and hand numbered. Last few.', '1000'), ('This colourway was pressed in a run of 500.', '500'),
    ('This version was limited to 750 copies.', '750'), ('Our exclusive variant was limited to 300 copies, final copies now in.', '300'),
    ('Originally released in 1979 on Factory, this reissue is limited to 1000 copies.', '1000'),
    ('Originally released in 1979 on Factory. Now reissued on clear vinyl in an edition of 1000.', '1000'),
    ('Previously only available on CD, now on vinyl for the first time, limited to 500 copies', '500'),
    ('Once available only digitally, now pressed on red vinyl limited to 500', '500'), ('Previously released digitally and now limited to 500 copies on vinyl', '500'),
    ("The band's last ever record, limited to 1000 copies on ash grey vinyl", '1000'),
    ('Their previous album sold out in a week; this one is limited to 700 copies.', '700'),
    ("Following the sold out first pressing, here's a second run of 500 on white vinyl", '500'),
    ("After the first pressing sold out in 48 hours we've made another 500 copies on blue.", ''),
    ('Second pressing of 500 on moss green vinyl following the sold-out first edition', '500'),
    ('Original copies change hands for hundreds. Limited to 500 copies.', '500'), ('The original soundtrack album, limited to 1000 copies', '1000'),
    ('Original motion picture soundtrack release limited to 1000 copies', '1000'), ('Original Broadway cast recording LP limited to 750 copies', '750'),
    ('The original version of the album, limited to 500 copies on red vinyl', '500'), ('Original mono version limited to 1000 copies', '1000'),
    ('Remastered from the original master tapes, pressed on 180g vinyl and limited to 3,000 copies', '3,000'),
    ('Reproduction of the original UK sleeve, limited to 1000 copies', '1000'), ('Features the original sleeve art. A limited pressing of 1000.', '1000'),
    ('Original pressings go for £300. This reissue: 1000 copies.', '1000'), ('An exact replica of the original UK pressing, limited to 500 copies', '500'),
    ('Faithful to the original 1971 issue, this pressing is limited to 500 copies', '500'), ('Mastered at half-speed. Edition of 2,000.', '2,000'),
    ('Was £34.99, now £24.99! Limited to 500 copies.', '500'), ('The album was recorded in a week in Wales and is limited to 500 copies on vinyl', '500'),
    ('The album was recorded over ten days and pressed in an edition of 300', '300'), ('Recorded when the band were teenagers, limited to 500 copies', '500'),
    ('All tracks were recorded live. Limited to 500.', '500'), ("Limited to 500 copies and once they're gone they're gone.", '500'),
    ("Limited to 500 copies - when they're gone, they're gone!", '500'), ("Limited to 300 copies. Once gone, that's it.", '300'),
    ('Only 300 copies pressed, and most are already gone', '300'), ('Limited to 300 copies, half of which are already gone on pre-sale', '300'),
    ('Limited to 500 copies and they are going fast', '500'), ('Limited to 1000 copies across all formats', '1000'), ('Limited to 1000 across Europe', '1000'),
    ('Limited to 500 units per colour', '500'), ('Limited to 1000 copies each', ''), ('300 copies with a signed insert', '300'),
    ('Clear vinyl, 300 copies with obi strip', '300'), ('Green vinyl, 500 copies with different artwork on each', '500'),
    ('Clear vinyl, 500 copies in die-cut sleeve', '500'), ('Yellow vinyl - 500 copies in a gatefold sleeve with lyric booklet', '500'),
    ('Pink vinyl: 1000 copies for Europe', ''), ('Pink vinyl: 1000 copies for the world', '1000'), ('Lilac vinyl, 500 copies for RSD', ''),
    ('Splatter vinyl, 200 copies on sale at the merch stand', ''), ('Red vinyl, 500 copies available', '500'), ('Red vinyl, 500 copies available worldwide', '500'),
    ('Just 150 copies available on tangerine vinyl', '150'), ('Transparent vinyl. 400 copies only, each with a download code', '400'),
    ('In total 500 copies were made', '500'), ('In total, just 300 copies exist.', '300'), ('Limited to 333 pieces', '333'), ('500 pieces worldwide', '500'),
    ('Limited to 1000 pieces of coloured vinyl', '1000'), ('Limited edition of 100 pieces of art vinyl', '100'), ('Jigsaw edition: LP plus 500 piece puzzle', ''),
    ('Limited to 500 deluxe gatefold albums on purple vinyl', '500'), ('Limited to 500 transparent blue 7" singles', '500'), ('Limited to 300 white label singles', '300'),
    ('Limited to 1000 numbered 12" singles', '1000'), ('Limited to 500 for independent record stores', '500'), ('Limited to 1000 for UK indie stores', '1000'),
    ('Limited to 300 UK indie store copies', '300'), ('Limited to 500 hand-poured splatter albums', '500'), ('Limited to 250 for the first shows of the tour', '250'),
    ('Edition of 500 split between three colours', '500'), ('Edition of 1,000 unique records - no two are alike', '1,000'), ('one of 300 on blood red wax', '300'),
    ('Yours will be one of 500 on tri-colour vinyl', '500'), ('One of 500 hand-numbered copies', '500'), ('Own one of only 750 copies that will ever be made', '750'),
    ('One of 500 copies we have pressed exclusively for this release', '500'), ('Hand-numbered out of 500', '500'), ('Hand numbered from 1-500', '500'),
    ('Numbered /1000', '1000'), ('Numbered 0001-1000', '1000'), ('Individually numbered up to 750', '750'), ("500 copies. That's it.", '500'),
    ('Vinyl reissue of the album that sold 2 million copies worldwide', ''), ('Certified gold with 100,000 copies sold in the UK', ''),
    ('Selling 15,000 copies in its first week, the album hit number one', ''), ('A total of 15,000 copies sold in week one', ''),
    ('Only 500 people were at the gig, now a legendary live LP', ''), ('Recorded in front of just 200 people in Leeds', ''),
    ('Recorded in front of just 200 lucky fans at the Brudenell', ''), ('The band played a run of 25 sold out headline shows', ''),
    ('Following a run of 15 European festival dates', ''), ('One of the 500 greatest albums of all time (Rolling Stone)', ''),
    ("Number 38 in NME's 500 Greatest Albums", ''), ('Our stock: 25 copies', ''), ('Only 5 copies left', ''), ('Last 10 copies in the warehouse!', ''),
    ('Just in: 30 copies of the red vinyl', ''), ('Back in stock: 40 copies on orange', ''), ('Just landed - 25 copies on orange vinyl', ''),
    ('Restocked - 20 copies', ''), ('We have 12 copies of this at our Leeds shop', ''), ('We have just 15 copies', ''), ('Only 15 copies per store', ''),
    ('First 50 orders come with a signed postcard', ''), ('The first 100 copies come with a signed print', ''), ('Limited to 2 per customer', ''),
    ('Limited to one copy per customer', ''), ('140 gram vinyl, 45 RPM, 12 page booklet, running time 38 mins', ''), ('Tracks: 01 Intro 02 Red 03 100 Horses', ''),
    ('Crate of 100 LPs', ''), ('Pack of 50 poly sleeves', ''), ('Includes 24 previously unreleased recordings', ''), ('Label: 4AD. Cat: 4AD0900LP. Released 2027', ''),
    ('The first pressing of 500 sold out in minutes; this is the black vinyl.', ''),
    ("The original run of 250 copies sells for silly money, here's the unlimited repress", ''), ("Initially pressed in a run of 200, it's back on black vinyl", ''),
    ('This was limited to 500 copies', '500'), ('Limited to 500 copies. Now sold out.', '500'), ('Limited to 500 copies. Once they are gone, they are gone.', '500'),
    ('Limited to 500 copies, once they are gone they are gone!', '500'), ('Limited to 500 copies - once they are gone, they are gone', '500'),
    ('Limited to 500 copies worldwide and once these are gone they are gone for good', '500'), ('Limited to 300 copies and when they are gone they are gone', '300'),
    ('Limited to 300 so when it is gone it is gone', '300'), ("Limited to 1000 copies, when it's gone it's gone", '1000'),
    ('Limited pressing of 1000, when they are all gone that is it', '1000'), ('Limited run of 500 (once they are gone, they are gone)', '500'),
    ('Limited to 500 copies: when they are gone, they are gone', '500'), ("Strictly limited to 300 copies, don't miss out before they are all gone", '300'),
    ('Limited to 250 copies and will be gone fast', '250'), ('Limited to 500 copies which are now gone', ''), ('Limited to 500 copies and all gone in a day', ''),
    ('500 copies, once they are gone they are gone', '500'), ('One of only 300 copies to be pressed on splatter vinyl', '300'),
    ('One of 500 copies to be made worldwide', '500'), ('One of only 250 copies to come with a signed print', '250'), ('One of only 500 copies we had pressed', '500'),
    ('Be one of 500 to own this hand-numbered edition', ''), ('The splatter variant was limited to 500 copies worldwide', '500'),
    ('RSD 2026 title. The release was limited to 1500 copies.', '1500'), ('RSD 2026 release was limited to 1500 copies worldwide', '1500'),
    ('This was limited to 1500 copies for Record Store Day', '1500'), ('These were limited to 500 copies worldwide and we have the last few', '500'),
    ('The LP was limited to 500 copies worldwide', '500'), ('The vinyl was limited to 750 copies', '750'),
    ('Clear vinyl edition was limited to 750 copies, last ones', '750'), ('The edition was limited to 500 copies', '500'),
    ('The pressing was limited to 1000 copies and is now very hard to find. We have one last box.', '1000'), ('The run was limited to 300 copies', '300'),
    ('The limited edition variant was limited to 500 copies', '500'), ('RSD26 exclusive. The vinyl was pressed in an edition of 2000', '2000'),
    ('This hand-numbered LP was limited to 500 copies', '500'), ('This Record Store Day 2026 exclusive was limited to 500 copies', '500'),
    ('Limited to 500 copies, these were pressed at Press On Vinyl in Middlesbrough', '500'),
    ('Original Motion Picture Soundtrack on 180g vinyl, limited to 1000 copies', '1000'), ('Original Game Soundtrack pressing limited to 1000 copies', '1000'),
    ('Original motion picture soundtrack edition of 500', '500'), ('Original score release limited to 1000 copies', '1000'),
    ('The original motion picture soundtrack in a limited edition of 500 copies', '500'), ('The original UK mono mix in a limited pressing of 1000', '1000'),
    ('The original album in a run of 1000 on blue', '1000'), ('Faithful reissue of the original 1968 Island Records release limited to 1000 copies', '1000'),
    ('Reissue of the original album release limited to 1000 copies', '1000'), ('Recreates the original release in an edition of 500', '500'),
    ('Limited to 500 pieces of each colour', '500'), ('Limited to 300 pieces of vinyl worldwide', '300'), ('Limited to 500 pieces.', '500'),
    ('500 pieces of clear vinyl with black splatter', '500'), ('Limited to 500 hand numbered pieces of blue vinyl', '500'),
    ('Limited edition. 300 pieces of pink splatter', '300'), ('Limited to 300 bundles with signed poster', '300'), ('Limited to 500 bone coloured LPs', '500'),
    ('Limited to 500 for all UK stores', '500'), ('Limited to 500 for UK shops', '500'), ('Limited to 500 worldwide for all territories', '500'),
    ('Limited to 500 signed CD albums', '500'), ('Limited to 1000 double albums on clear vinyl', '1000'), ('Limited to 1000 red vinyl singles', '1000'),
    ('Limited to 500 picture disc singles', '500'), ('Limited to 200 lucky fans', ''), ('Limited to 500 season ticket holders', ''),
    ('Limited to 300 sold out in store tickets', ''), ('Edition of 500 for shows on the UK tour', '500'), ("A run of 500 for the artists' own store", '500'),
    ('In a run of 500 for indie stores', '500'), ('Run of 1000 for UK stores', '1000'), ('A total run of 1000 split across the two colours', '1000'),
    ('Pressing of 500 for European stores', '500'), ('Limited run of 300 white label promo singles', '300'), ('Limited run of 500 white 7" singles', '500'),
    ('A run of 500 white vinyl singles', '500'), ('Limited run of 1000 double vinyl albums', '1000'), ('A limited run of 250 lathe cut singles', '250'),
    ('In a limited run of 500 individually hand painted albums', '500'), ('Limited run of 500 with 2 bonus demos', '500'),
    ('Limited run of 500 including rare demos', '500'), ('Limited run of 500, plus demos', '500'), ('Limited run of 500 clear vinyl copies including demos', '500'),
    ('Limited batch of 300 indie store albums', '300'), ("A total of 300 copies made for the band's shows", '300'),
    ('Limited edition vinyl in a run of 1000 - includes live recordings', '1000'), ('Limited run of 1000 previously unreleased live recordings on vinyl', ''),
    ('Clear vinyl, 500 copies in the UK', '500'), ('Clear vinyl, 300 copies in the world', '300'), ('Red vinyl - 500 copies in total', '500'),
    ('Clear vinyl, 500 copies in screenprinted sleeves', '500'), ('Clear vinyl, 500 copies in hand-numbered sleeves', '500'),
    ('Red vinyl: 500 copies in a PVC wallet', '500'), ('Red vinyl, 500 copies in a heavyweight tip-on gatefold', '500'),
    ('Red vinyl. 500 copies in a spined sleeve with insert', '500'), ('Red vinyl. 500 copies in brown kraft card packaging', '500'),
    ('Red vinyl. 500 copies in the UK and Ireland', '500'), ('Red vinyl. 500 copies in a one-time pressing', '500'), ('Red vinyl. 500 copies in a special edition', '500'),
    ('Red vinyl, 500 copies across Europe', '500'), ('Red vinyl, 500 copies across Europe and the UK', '500'), ('Red vinyl, 500 copies across the UK', '500'),
    ('Red vinyl, 500 copies across the world', '500'), ('Red vinyl, 500 copies across all indie shops', '500'), ('Red vinyl, 500 copies across all indies', '500'),
    ('Red vinyl, 1000 copies for indie stores', '1000'), ('Red vinyl, 1000 copies with alternate cover and marks 10 years of the band', '1000'),
    ('Black vinyl, 500 copies on order', ''), ('Exclusive: 500 copies on splatter', '500'), ('Green vinyl, only 500 copies in stores worldwide', '500'),
    ('Only 500 copies in shops across the UK', '500'), ('Just 300 copies in stores from Friday', '300'),
    ('Only 1000 copies on order at the plant, never to be repressed', ''), ('Only 500 copies are in shops on Friday', '500'),
    ('Limited edition of 500 copies in stores Friday', '500'), ('Limited to 500 copies in stock now', '500'), ('Limited to 500 copies, in stock now', '500'),
    ('Limited edition of 500 copies in stock and ready to ship', '500'), ('Limited edition gold vinyl. Units: 95', ''),
    ('Limited art edition. Quantity: 99 worldwide', '99'), ('RSD title. Quantity: 750 for the UK', '750'), ('Record Store Day 2027. Quantity: 5000 (worldwide)', '5000'),
    ('RSD First Release. QTY: 1000 UK copies', '1000'), ('RSD Limited Run. Quantity: 1000 Format: 12" Vinyl', '1000'),
    ('Format: LP Label: Domino Release type: RSD Exclusive Release Quantity: 1000 More info', '1000'), ('Limited edition. Order Quantity: 500 copies minimum', ''),
    ('Limited edition. Production quantity: 500', '500'), ('Limited edition. Total quantity: 500', '500'), ('Limited edition. Current quantity: 500', ''),
    ('Limited edition. Worldwide quantity: 500', '500'), ('Back in print! Limited to 500 copies on blue vinyl', '500'),
    ('Restock - limited to 1000 copies, hand numbered', '1000'), ('Just in: limited edition of 500 on red', '500'), ('Just in! Red vinyl, 500 copies worldwide', '500'),
    ('Back in on cream vinyl - 500 copies', '500'), ('Found sounds and field recordings on green vinyl, 300 copies', '300'), ('Found sound collage, 300 copies', '300'),
    ('Newly found recordings, 500 copies on clear vinyl', '500'), ('Lost and found tapes, 500 copies only', '500'),
    ('The album has been out of print since the original run and is now limited to 500 copies', '500'),
    ('First time on vinyl since the original 1994 pressing. 500 copies', '500'), ('First pressing since the 1994 original, limited to 500 copies', '500'),
    ("The first vinyl since the band's debut EP, limited to 500 copies", '500'), ('After selling out twice, a third pressing limited to 500 copies', '500'),
    ('After selling out in minutes it is back in a new edition of 500', '500'),
    ('Available again after selling out at the end of last year, limited to 500 copies', '500'), ('Our earlier in the year favourite, limited to 500', '500'),
    ("Their former label's reissue, limited to 500 copies", '500'), ("Former Beta Band man's new album limited to 500 copies", '500'),
    ('Previous single Slug included. Limited to 500 copies', '500'), ('Includes previous single Slug and is limited to 500 copies', '500'),
    ("Limited vinyl of the band's earlier EPs, 500 copies", '500'), ("Compiles the band's two earlier EPs in an edition of 500", '500'),
    ('Collects the previous EPs in a limited run of 500', '500'), ('AC/DC - Back In Black LP (500 copies)', '500'), ('Jorja Smith - Lost & Found LP (500 copies)', '500'),
    ('Back in print, 500 copies on red vinyl.', '500'), ('Back in print, 500 copies only.', '500'), ('Back in print: 500 copies.', '500'),
    ('Back in print for 2026, 1000 copies.', '1000'), ('Finally back in print, 300 copies', '300'), ('Back in print on 180g vinyl, 750 copies.', '750'),
    ('Restocked, 500 copies left', ''), ('Long out of print, now back in a new edition, 500 copies.', '500'), ('Recorded back in 1994, 500 copies.', '500'),
    ('Back in 2015 they self-released this; now on vinyl, 300 copies.', '300'), ('Comes with found photos, 300 copies.', '300'),
    ('Recordings found in a loft in Hull, 300 copies.', '300'), ('Unheard tapes found in the vaults, 500 copies on black vinyl', '500'),
    ('Clear vinyl, 500 copies on sale Friday 10am', '500'), ('Only 500 copies on sale Friday 10am', '500'), ('Limited to 500 copies, on sale Friday 10am', '500'),
    ('Hand-numbered, limited to 500 copies and once they are gone, they are gone.', '500'), ('Limited to 500 copies. When they are gone, they are gone.', '500'),
    ("A strictly limited pressing of 1,000, once they are gone they won't be repressed.", '1,000'),
    ("Limited to 500 copies so don't delay as once they are gone, they are gone forever", '500'), ("Limited to 500 copies with 'Long Gone' as a bonus track", '500'),
    ("Limited to 300 copies including the single 'All Gone'", '300'), ("Limited edition of 400 copies - when these are gone, that's it!", '400'),
    ('Limited to 500 copies. Now gone!', '500'), ('Limited to 500 copies, now gone', ''), ('Limited to 500 copies - all gone', ''),
    ('Limited to 500 copies (all gone)', '')])
def test_the_run_in_the_exam(text, copies):
    assert stated_copies(text) == copies


@pytest.mark.parametrize("text,yes", [
    ('Hand numbered on the back by the artist', True), ('Hand-Numbered Obi', True), ('Foil-numbered sleeve', True), ('All copies are numbered', True),
    ('Each LP is individually numbered', True), ('Individually numbered and signed by the band', True), ('Numbered Limited Edition', True),
    ('Limited numbered edition', True), ('Limited & Numbered', True), ('LIMITED NUMBERED VINYL', True), ('Numbered 2LP', True), ('Numbered and signed', True),
    ('numbered but not signed', True), ('Copies are numbered but this is an open edition', True), ('Signed and numbered.', True), ('The sleeves are numbered.', True),
    ('numbered on the reverse', True), ('each copy numbered and stamped', True), ('Numbered certificate of authenticity', True), ('numbered art print inside', True),
    ('Fans get a numbered copy', True), ('For fans, numbered copies come with a print', True), ('With a numbered insert for the fans', True),
    ('The fans numbered in the thousands', False), ('Sides are numbered A to D', False), ('Tracks numbered in the order they were recorded', False),
    ('My days are numbered', False), ('Track 3: Days Numbered', False), ('His days were numbered when he recorded this', False), ("This version isn't numbered", False),
    ('The black vinyl is not numbered', False), ('non-numbered version', False), ('numbered edition now sold out', False),
    ('Numbered edition of 500 has now sold out', False), ('Numbered the way the band wanted', True), ("Numbered, once they're gone they're gone", True),
    ('Numbered while stocks last', True), ('Numbered (while stocks last)', True), ('numbered until sold out', True),
    ('Every single copy numbered until they run out', True), ('They have individually numbered every copy', True), ('Numbered so you know which one you have', True),
    ('Hand-numbered. Already gone at most shops.', True), ('Hand-numbered copies, most are gone already', True), ('Hand-numbered edition, nearly all gone', True),
    ('Hand-numbered and long gone at the source', True), ('Numbered wraparound band', True), ('Numbered: 1-500', True), ('Numbered - 500 only', True),
    ('Numbered/signed', True), ('Hand-numbered. Once they are gone they are gone.', True), ('Hand-numbered, once they are gone they are gone', True),
    ('Hand-numbered copies - once they are gone, they are gone!', True), ('Individually numbered and when they are gone they are gone', True),
    ('Numbered edition, when it is gone it is gone', True), ('Numbered the old fashioned way, by hand', True), ('Every sleeve is numbered the same as the print', True),
    ('Hand-numbered to 300 and when these are all gone there will be no more', True), ('Tracks to be numbered on release', False),
    ('A 12-page booklet and pages are numbered', False), ('The band numbered and signed each copy', True), ('The band have numbered each copy', True),
    ('People have numbered copies on eBay already', True), ('Our days are numbered, but this numbered edition is forever', True),
    ('With 12 songs, numbered sleeve and poster', True), ('Songs, numbered edition', True), ('10 songs. Numbered.', True), ('Six new songs - numbered 7"', True),
    ('12 tracks, numbered edition of 500', True), ('6 tracks numbered edition', True), ('2 bonus tracks numbered edition of 500', True),
    ('With bonus tracks, individually numbered', True), ('Bonus tracks + numbered sleeve', True), ('Includes unreleased songs and numbered print', True),
    ('12 pages numbered edition', True), ('Hand-numbered and limited, once they are gone they are gone.', True),
    ('Individually numbered - once these are gone they are gone!', True), ('Numbered obi strip, when they are gone they are gone', True),
    ('Hand-numbered, all gone', False), ('The first numbered run is gone, this is black vinyl', False), ('The hand-numbered edition is long gone', False),
    ('Hand-numbered copies are now gone', False)])
def test_numbered_in_the_exam(text, yes):
    assert is_numbered(text) is yes


@pytest.mark.parametrize("text,yes", [
    ('Vault closes in 2 days', True), ('The vault is now open', True), ('Vault open until Sunday 9pm', True), ('Available for 72 hours only', True),
    ('Only available for one week', True), ('Pressed to order.', True), ('Made to order, please allow 12 weeks', True),
    ('Pre-order window closes 14 January at 6pm', True), ('72 hour pre-order', True), ('48-hour drop, made to demand', False),
    ('Only available to order until 10th January', True), ('Only available until Monday 9am', True), ('Only available until 23:59 on Sunday', True),
    ('Only available until the end of January', True), ('Only available until the end of the month', True), ('Only available until this Friday', True),
    ('Only available until 9pm tonight', True), ('Only available until the 5th of January or until sold out', True),
    ('Only available until the window closes on Sunday, not until sold out', True), ('Only available until our stock is gone', False),
    ('Only available until stock is exhausted', False), ('Only available until all 500 are sold', False), ('Only available until all 500 copies are sold', False),
    ("Only available until we've sold 500", False), ('Only available until next week', True), ("Only available until New Year's Day", True),
    ('Only available until tomorrow', True), ('Only available until tonight', True), ('Pre-orders close Friday', True),
    ('Pre-orders will close at midnight on Sunday', True), ('Pre-orders close as of Sunday', True), ('Pre-orders close as soon as we hit the limit', False),
    ('Pre-orders end Monday', True), ('Pre-orders will end as the album is released', True), ('The exact number ordered will be pressed', True),
    ('We only press the number ordered', True), ('The number ordered is the number pressed', True), ('The number ordered is what we press', True),
    ('As many as ordered will be pressed, no more', True), ('The quantity ordered is final', False), ('Limited time pressing', True), ('This is an open pre-order', True),
    ('Not a timed edition - 500 copies only', False), ('Only available until December 31st', True), ('Only available until the vault shuts', True),
    ('Only available until Christmas Eve', True), ('Only available until Boxing Day while supplies last', True), ("Only available until the band's tour is over", True),
    ('Only available until the album comes out', True), ('Only available until release day', True), ('Only available until the record sells out', False),
    ('Only available until the album is out on 5 February', True), ('Only available until we close the vault, never sold again', True),
    ('Only available until January. Sold out soon', True), ("Only available until Thursday's cut-out date", True), ('Only available until the countdown runs out', True),
    ('Only available until the clock runs out', True), ('only available until the timer runs out', True), ('Only available until time runs out', True),
    ('Only available until Sunday or while stocks last', True), ('Only available until sold', False), ('Only available until all copies are sold', False),
    ('Only available until all the 300 copies have sold', False), ('Only available until 500 are sold', False), ('Only available until our 300 copies sell out', False),
    ('Only available until our allocation of 50 has gone', False), ('Only available until the 500 are gone', False),
    ('Only available until every one of the 500 is sold', False), ('Only available until the 1,000 copies are sold out', False), ('Available until sold out', False),
    ('Only available until the 31st', True), ('Only available until launch day, when it goes out of print', True), ('Only available until 2pm', True),
    ('Only available until the drop ends', True), ('Only available until the pre-order closes. No more once sold out', True)])
def test_a_window_in_the_exam(text, yes):
    assert is_timed(text) is yes


@pytest.mark.parametrize("text,listed,day", [
    ('Released 30th January 2027 on Partisan', None, '2027-01-30'), ('Release Date: 13/02/2027', None, '2027-02-13'), ('Out 6 February', '2026-12-20', '2027-02-06'),
    ('Pre-order now. Ships w/c 8 March 2027', None, '2027-03-08'), ('Expected to ship at the end of April 2027', None, '2027-04'),
    ('Shipping from 15 January 2027', None, '2027-01-15'), ('Free UK shipping until 31 January 2027. In stock now.', None, ''),
    ('Free UK delivery on orders to 31 January 2027', None, ''), ('Delivered to you at the end of March 2027', None, '2027-03'),
    ('Due to land at the end of January 2027', None, '2027-01'), ('Pushed back to the end of March 2027. Release date to be confirmed', None, ''),
    ('Release date moved to the end of March 2027', None, '2027-03'), ('Release delayed to the end of May 2027', None, '2027-05'),
    ('Dispatch pushed back to the end of February 2027', None, '2027-02'), ('Shipping now expected to be towards the end of February 2027', None, '2027-02'),
    ('Release has been put back to end of April 2027', None, '2027-04'), ('The first single is out now, album released 20 March 2027', None, '2027-03-20'),
    ('Lead single out now. LP out 20 March 2027', None, '2027-03-20'), ("The band's first 7-inch single on yellow vinyl. Released 13 February 2027", None, '2027-02-13'),
    ('Vinyl shipping mid March 2027', None, '2027-03'), ('Pre-orders close 10 January 2027. Ships 12 March 2027', None, '2027-03-12'),
    ('Ships in 10-12 weeks', '2026-12-26', '2027-03-20'), ('Released 1997, reissued on 26 March 2027', None, '2027-03-26')])
def test_a_date_in_the_exam(text, listed, day):
    assert out_date(text, date(2026, 12, 26), date.fromisoformat(listed) if listed else None) == day


@pytest.mark.parametrize("names,artist,title,about,found", [
    (['Fontaines D.C.'], '', 'Romance', 'The fourth album from Fontaines D.C. on pink vinyl', 'Fontaines D.C.'),
    (['Wolf Alice'], '', 'The Clearing', 'Wolf Alice return with their fourth album The Clearing', 'Wolf Alice'),
    (['Wolf Alice'], '', 'The Clearing', 'The fourth album from London four-piece Wolf Alice', 'Wolf Alice'),
    (['Wolf Alice'], '', 'The Clearing', 'Mercury Prize-winning band Wolf Alice are back', 'Wolf Alice'),
    (['Olivia Dean'], '', 'The Art Of Loving', "Olivia Dean's second album The Art Of Loving", 'Olivia Dean'),
    (['Olivia Dean'], '', 'The Art of Loving', 'BRIT Award winner Olivia Dean returns with her second album', 'Olivia Dean'),
    (['Sam Fender'], '', 'People Watching', 'The third studio album from North Shields singer-songwriter Sam Fender', 'Sam Fender'),
    (['Sam Fender'], '', 'People Watching', "Produced with Adam Granduciel, Sam Fender's third album is on blue vinyl", 'Sam Fender'),
    (['Sam Fender'], '', 'People Watching', "Produced by Adam Granduciel and Markus Dravs, Sam Fender's third album", 'Sam Fender'),
    (['Sam Fender'], '', 'People Watching', 'Written with Joe Atkinson and Dean Thompson, Sam Fender returns with his third album', 'Sam Fender'),
    (['Lola Young'], '', "I'm Only F**king Myself", 'Lola Young releases her third album', 'Lola Young'),
    (['Lola Young'], '', 'x', 'With hit single Messy, Lola Young has become a star', 'Lola Young'),
    (['CMAT'], '', 'EURO-COUNTRY', "CMAT's third album EURO-COUNTRY", 'CMAT'), (['CMAT'], '', 'EURO-COUNTRY', 'CMAT, the Irish country-pop star, returns', 'CMAT'),
    (['CMAT'], '', 'EURO-COUNTRY', 'CMAT is back with her third album', 'CMAT'), (['Bicep'], '', 'Chroma', 'Bicep are back with a new album', 'Bicep'),
    (['Bicep'], '', 'Chroma', 'Bicep (Andy Ferguson and Matt McBriar) follow Isles with Chroma', 'Bicep'),
    (['Bicep'], '', 'Chroma', 'Bicep launch their CHROMA project on vinyl', 'Bicep'),
    (['Radiohead'], '', 'Hail To The Thief Live', 'Radiohead release a live album', 'Radiohead'),
    (['Radiohead'], '', 'Hail', 'Radiohead live recordings from 2003 to 2009', 'Radiohead'),
    (['Placebo'], '', 'x', 'Placebo celebrate 30 years of their debut album', 'Placebo'), (['Placebo'], '', 'x', 'Placebo re-record their debut', 'Placebo'),
    (['Mogwai'], '', 'x', "Mogwai's 11th album The Bad Fire", 'Mogwai'), (['Slowdive'], '', 'x', "Slowdive's self-titled album from 2017 on white vinyl", 'Slowdive'),
    (['Charli XCX'], '', 'Wuthering Heights', "Charli xcx's soundtrack to Wuthering Heights", 'Charli XCX'),
    (['Charli XCX'], '', 'BRAT', 'BRAT is the sixth album by Charli xcx', 'Charli XCX'), (['Charli XCX'], '', 'BRAT', 'New from Charli xcx.', 'Charli XCX'),
    (['Noah Kahan'], '', 'x', 'Noah Kahan follows Stick Season with The Great Divide', 'Noah Kahan'),
    (['Taylor Swift'], '', 'x', 'The Life of a Showgirl is the twelfth studio album by Taylor Swift', 'Taylor Swift'),
    (['Hayley Williams'], '', 'x', "The third solo album from Paramore's Hayley Williams", 'Hayley Williams'),
    (['Paramore'], '', 'x', 'Hayley Williams of Paramore returns with a solo record', ''),
    (['Hayley Williams'], '', 'x', 'Paramore singer Hayley Williams returns with a solo record', 'Hayley Williams'),
    (['Paramore'], '', 'x', 'Paramore singer Hayley Williams returns with a solo record', ''),
    (['Thom Yorke'], '', 'x', "Radiohead's Thom Yorke and Mark Pritchard team up for Tall Tales", 'Thom Yorke'),
    (['Damon Albarn'], '', 'x', 'The new solo album by Blur frontman Damon Albarn', 'Damon Albarn'),
    (['Blur'], '', 'x', 'The new solo album by Blur frontman Damon Albarn', ''), (['Oasis'], '', 'x', 'Oasis singer Liam Gallagher returns', ''),
    (['Liam Gallagher'], '', 'x', 'Former Oasis singer Liam Gallagher returns', 'Liam Gallagher'),
    (['Raye'], '', 'x', "RAYE's second album. Produced by Mike Sabath.", 'Raye'),
    (['Raye'], '', 'x', 'Produced by Mike Sabath and RAYE, the second album from the BRIT winner', ''),
    (['Four Tet'], '', 'x', 'The new album from Four Tet, featuring Bicep remixes', 'Four Tet'),
    (['Bicep'], '', 'x', 'The new album from Four Tet, featuring Bicep remixes', ''),
    (['The Last Dinner Party'], '', 'From The Pyre', "The Last Dinner Party's second album From The Pyre", 'The Last Dinner Party'),
    (['The Last Dinner Party'], '', 'From The Pyre', 'The second album from The Last Dinner Party', 'The Last Dinner Party'),
    (['The Cure'], '', 'Songs of a Lost World', 'The Cure return with their first album in 16 years', 'The Cure'),
    (['The Cure'], '', 'Songs', 'The first album in 16 years from The Cure', 'The Cure'),
    (['The Cure'], '', 'Songs', 'The first new album in 16 years by The Cure.', 'The Cure'), (['Pulp'], '', 'More', "Pulp's first album in 24 years", 'Pulp'),
    (['Pulp'], '', 'More', 'The first album in 24 years from Pulp', 'Pulp'), (['Pulp'], '', 'More', 'Pulp return with More', 'Pulp'),
    (['Suede'], '', 'Antidepressants', 'Suede return with their tenth album', 'Suede'), (['Suede'], '', 'Antidepressants', 'The tenth studio album from Suede', 'Suede'),
    (['Suede'], '', 'Antidepressants', 'The tenth studio album by the mighty Suede', 'Suede'),
    (['Gorillaz'], '', 'The Mountain', 'Gorillaz present The Mountain', 'Gorillaz'),
    (['Gorillaz'], '', 'The Mountain', 'Gorillaz, featuring Sparks and IDLES', 'Gorillaz'),
    (['Gorillaz'], '', 'The Mountain', 'Gorillaz: The Mountain on black vinyl', ''), (['Gorillaz'], '', 'The Mountain', "Gorillaz' ninth studio album", 'Gorillaz'),
    (['IDLES'], '', 'x', 'Gorillaz, featuring Sparks and IDLES', ''), (['Ariana Grande'], '', 'petal', 'Pop icon Ariana Grande returns with petal', 'Ariana Grande'),
    (['Ariana Grande'], '', 'petal', 'The eighth album from Ariana Grande, produced by Max Martin and Ilya', 'Ariana Grande'),
    (['Billie Eilish'], '', 'Hit Me Hard And Soft', "Produced by Finneas, Billie Eilish's third album", 'Billie Eilish'),
    (['Tame Impala'], '', 'Deadbeat', 'Kevin Parker returns as Tame Impala with Deadbeat', 'Tame Impala'),
    (['Tame Impala'], '', 'Deadbeat', "The fifth album from Kevin Parker's Tame Impala", 'Tame Impala'),
    (['Little Simz'], '', 'Lotus', 'Written, recorded and produced in London, Little Simz returns with Lotus', 'Little Simz'),
    (['Loyle Carner'], '', 'hopefully!', 'The fourth studio album from Loyle Carner, on eco vinyl', 'Loyle Carner'),
    (['Yungblud'], '', 'Idols', "YUNGBLUD's fourth album Idols", 'Yungblud'), (['Ghost'], '', 'Skeleta', 'Ghost return with their sixth album', 'Ghost'),
    (['Sleep Token'], '', 'x', "Sleep Token's fourth album", 'Sleep Token'),
    (['Deftones'], '', 'private music', 'Deftones return with private music, their tenth album', 'Deftones'),
    (['Deftones'], '', 'private music', 'Deftones, private music, on clear vinyl', ''), (['Rosalía'], '', 'LUX', 'The fourth studio album by ROSALÍA', 'Rosalía'),
    (['Rosalia'], '', 'LUX', 'The fourth studio album by ROSALÍA', 'Rosalia'), (['Kneecap'], '', 'Fenian', 'Kneecap are back with FENIAN', 'Kneecap'),
    (['Kneecap'], '', 'Fenian', 'Belfast rap trio Kneecap return with their second album', 'Kneecap'),
    (['Kneecap'], '', 'x', 'Co-produced by Dan Carey, Kneecap unleash their second album', ''),
    (['Geese'], '', 'Getting Killed', 'Geese are back. Getting Killed is the third album from the Brooklyn band', 'Geese'),
    (['Turnstile'], '', 'NEVER ENOUGH', "Turnstile's fourth album NEVER ENOUGH", 'Turnstile'),
    (['Lorde'], '', 'Virgin', "Lorde's fourth album, made with Jim-E Stack", 'Lorde'), (['Djo'], '', 'The Crux', 'Djo (Joe Keery) returns with The Crux', 'Djo'),
    (['Sparks'], '', 'MAD!', 'Sparks are back with their 28th album', 'Sparks'),
    (['Mumford & Sons'], '', 'Rushmere', 'Mumford & Sons return with their fifth album', 'Mumford & Sons'),
    (['Florence + The Machine'], '', 'Everybody Scream', 'The sixth album by Florence + The Machine', 'Florence + The Machine'),
    (['Self Esteem'], '', 'A Complicated Woman', 'Self Esteem returns with A Complicated Woman', 'Self Esteem'),
    (['Self Esteem'], '', 'A Complicated Woman', 'The third album from Self Esteem', 'Self Esteem'), (['Wet Leg'], '', 'moisturizer', "Wet Leg's second album", 'Wet Leg'),
    (['Haim'], '', 'I quit', 'HAIM return with I quit', 'Haim'), (['HAIM'], '', 'I quit', 'The fourth album from HAIM', 'HAIM'),
    (['Laufey'], '', 'A Matter of Time', "Laufey's third studio album", 'Laufey'), (['J.Cole'], '', 'x', "J. Cole's seventh album", 'J.Cole'),
    (['St. Vincent'], '', 'x', "St. Vincent's seventh album All Born Screaming", 'St. Vincent'),
    (['St. Vincent'], '', 'x', 'The seventh album by St. Vincent', 'St. Vincent'),
    (['St. Vincent'], '', 'x', 'The new album from St. Vincent, produced by Annie Clark', 'St. Vincent'),
    (['Mrs. Green Apple'], '', 'x', 'The new album from Mrs. Green Apple', 'Mrs. Green Apple'), (['Dr. Dre'], '', 'x', "Dr. Dre's 2001 on black vinyl", 'Dr. Dre'),
    (['Dr. Dre'], '', 'x', 'Produced by Dr. Dre, the classic debut from 50 Cent', ''),
    (['50 Cent'], '', 'x', 'Produced by Dr. Dre, the classic debut from 50 Cent', '50 Cent'),
    (['Gorillaz'], '', 'x', 'Gorillaz announce their ninth album The Mountain', 'Gorillaz'), (['Gorillaz'], '', 'x', 'Gorillaz ninth album The Mountain', 'Gorillaz'),
    (['Slowdive'], '', 'x', 'Slowdive reissue Souvlaki on vinyl', 'Slowdive'),
    (['Biffy Clyro'], '', 'x', 'Biffy Clyro frontman Simon Neil and drummer Ben Johnston return', ''),
    (['Sleep Token'], '', 'x', 'Sleep Token to release Even In Arcadia on limited vinyl', 'Sleep Token'),
    (['Sleep Token'], '', 'x', 'Sleep Token fans rejoice: Even in Arcadia is here on vinyl', ''),
    (['Taylor Swift'], '', 'x', 'Taylor Swift fans, this one is for you', ''), (['Sam Fender'], '', 'x', 'Sam Fender to Release People Watching deluxe', 'Sam Fender'),
    (['Beabadoobee'], '', 'x', "From Coffee to This Is How Tomorrow Moves, beabadoobee's rise continues", 'Beabadoobee'),
    (['Nick Cave'], '', 'x', 'Nick Cave and Warren Ellis collaborator returns', ''),
    (['Lana Del Rey'], '', 'x', 'Lana Del Rey covers Tammy Wynette on her tenth album', 'Lana Del Rey'),
    (['Brian Eno'], '', 'x', 'Brian Eno collaborator Fred again.. releases Secret Life', ''),
    (['Mitski'], '', 'x', 'Mitski, singer and songwriter, returns with her seventh album', 'Mitski'),
    (['Bon Iver'], '', 'x', 'Bon Iver founder Justin Vernon returns', ''), (['Madlib'], '', 'x', 'Hip hop producer Madlib returns with a new album', 'Madlib'),
    (['Burial'], '', 'x', 'South London producer Burial returns with Untrue', 'Burial'),
    (['Laura Marling'], '', 'x', 'Laura Marling, produced by Dom Monks, returns with Patterns In Repeat', 'Laura Marling'),
    (['Laura Marling'], '', 'x', "Self-produced with Dom Monks and Rob Moose, Laura Marling's eighth album", 'Laura Marling'),
    (['Big Thief'], '', 'x', 'Adrianne Lenker of Big Thief returns with a solo album', ''),
    (['Adrianne Lenker'], '', 'x', "Big Thief's Adrianne Lenker returns with Bright Future", 'Adrianne Lenker'),
    (['Father John Misty'], '', 'x', "Mixed by Dave Cerminara and Jonathan Wilson. Father John Misty's sixth album.", 'Father John Misty'),
    (['Black Country, New Road'], '', 'x', 'Black Country, New Road return with Forever Howlong', 'Black Country, New Road'),
    (['Tyler, The Creator'], '', 'x', "Tyler, The Creator's Chromakopia on green vinyl", 'Tyler, The Creator'),
    (['Tyler, The Creator'], '', 'x', 'The eighth album from Tyler, The Creator', 'Tyler, The Creator'),
    (['Lady Gaga'], '', 'x', 'Lady Gaga, MAYHEM, on limited edition vinyl', 'Lady Gaga'), (['Beyoncé'], '', 'x', 'Beyoncé, Cowboy Carter on white vinyl', 'Beyoncé'),
    (['Adele'], '', 'x', 'Adele, 30, on clear vinyl and with bonus tracks', 'Adele'), (['Sparks'], '', 'x', 'Sparks on Island: the classic years', 'Sparks'),
    (['Drake'], '', 'x', 'Drake and PARTYNEXTDOOR team up on $ome $exy $ongs 4 U', 'Drake'),
    (['Skepta'], '', 'x', 'Skepta and Fred again.. drop Skepta .. Fred on vinyl', 'Skepta'),
    (['Fred again..'], '', 'x', 'Skepta and Fred again.. team up on vinyl', 'Fred again..'),
    (['Michael Kiwanuka'], '', 'x', 'The fourth album from Michael Kiwanuka, produced by Danger Mouse and Inflo', 'Michael Kiwanuka'),
    (['Beth Gibbons'], '', 'x', 'With James Ford and Lee Harris, Beth Gibbons has made her solo debut', 'Beth Gibbons'),
    (['Beth Gibbons'], '', 'x', 'Produced by James Ford and Beth Gibbons, Lives Outgrown is her solo debut', ''),
    (['Fontaines D.C.'], '', 'x', 'Produced by James Ford. Fontaines D.C. return with Romance', 'Fontaines D.C.'),
    (['The Smile'], '', 'x', "Produced by Sam Petts-Davies, The Smile's third album", 'The Smile'), (['R.E.M.'], '', 'x', 'R.E.M. return to vinyl with Up', 'R.E.M.'),
    (['A.G. Cook'], '', 'x', 'A.G. Cook returns with Britpop', 'A.G. Cook'),
    (['Holly Humberstone'], '', 'x', "Featuring the singles Die Happy and To Love Somebody, Holly Humberstone's second album", 'Holly Humberstone'),
    (['Holly Humberstone'], '', 'x', 'Featuring Die Happy and Beauty Pageant, Holly Humberstone returns', 'Holly Humberstone'),
    (['Holly Humberstone'], '', 'x', 'With hits like Scarlett and Falling Asleep At The Wheel, the album from Holly Humberstone', 'Holly Humberstone'),
    (['Suki Waterhouse'], '', 'x', 'Featuring singles OMG and Supersad and the new album from Suki Waterhouse', 'Suki Waterhouse'),
    (['Djo'], '', 'x', 'Stranger Things star Joe Keery aka Djo returns', 'Djo'),
    (['Dua Lipa'], '', 'x', "Following collaborations with Elton John and Megan Thee Stallion, Dua Lipa's third album", 'Dua Lipa'),
    (['Dua Lipa'], '', 'x', 'Collaborating with Kevin Parker and Danny L Harle, Dua Lipa returns with Radical Optimism', 'Dua Lipa'),
    (['Dua Lipa'], '', 'x', "Made with Kevin Parker and Danny L Harle, Dua Lipa's Radical Optimism", 'Dua Lipa'),
    (['Little Simz'], '', 'The Mountain', 'The new album from Gorillaz feat. Little Simz on red liquid LP', ''),
    (['Taylor Swift'], '', 'The Mountain', 'The new single from Ed Sheeran feat. Taylor Swift, pressed to splatter 7"', ''),
    (['Drake'], '', 'x', 'The new album from Future and Metro Boomin ft. Drake is out now', ''),
    (['Billie Eilish'], '', 'x', 'Charli\'s Guess remix ft. Billie Eilish on lime green 7"', ''),
    (['Billie Eilish'], '', 'x', 'BRAT remixes feat. Billie Eilish and Lorde', ''),
    (['Bruce Springsteen'], '', 'x', 'Ten Years Gone (feat. Bruce Springsteen) opens the new Waterboys album', ''),
    (['Bruce Springsteen'], '', 'x', 'The Waterboys return with a new album ft. Bruce Springsteen, pressed to red LP', ''),
    (['Olivia Dean'], '', 'x', 'Sam Fender\'s Rein Me In ft. Olivia Dean on 7" vinyl', ''),
    (['Olivia Dean'], '', 'x', 'Sam Fender\'s Rein Me In featuring Olivia Dean on 7" vinyl', ''),
    (['Sam Fender'], '', 'x', 'Sam Fender\'s Rein Me In ft. Olivia Dean on 7" vinyl', 'Sam Fender'), (['Doja Cat'], '', 'x', "SZA's Kill Bill remix feat. Doja Cat", ''),
    (['Dave'], '', 'x', 'The new album from Central Cee ft. Dave has landed', ''),
    (['Sabrina Carpenter'], '', 'Tears', 'Tears by Sabrina Carpenter on glitter vinyl', 'Sabrina Carpenter'),
    (['Mr. Bungle'], '', 'x', 'The new album from Mr. Bungle', 'Mr. Bungle')])
def test_an_artist_in_the_exam(names, artist, title, about, found):
    assert on_list(names, artist, title, about) == found


# ---- ordinary shop wording, written by two readers who had not seen the code (26 Dec 2026) ----

@pytest.mark.parametrize("text,copies", [
    ('Banquet Records exclusive colour vinyl of 500 copies. Buy the album to get entry to the 6pm show at Pryzm, Kingston on 14th February.', '500'),
    ('HMV Exclusive Vinyl Week release. 1,500 copies on gold vinyl. One per customer, in store from 10am.', '1,500'),
    ('Super Rare Games #118. 4,000 copies for Nintendo Switch. Comes with full-colour manual, interior artwork, exclusive sticker and trading cards.', '4,000'),
    ('Pressing info: 300 x oxblood, first time on vinyl since 1994.', '300'),
    ('Pressing Information:\n500 - Clear w/ Red Splatter (Banquet exclusive)\nTracklist:\n1. Intro\n2. 1985\n3. Good Grief', '500'),
    ("We've pressed just 500 of these on 'Midnight Sun' swirl vinyl. When they're gone, they're gone.", '500'),
    ('There are 1,000 copies of this record in existence, each with a unique hand-written number on the back sleeve.', '1,000'),
    ('There will only ever be 750 copies of this edition. Each one comes with a signed print.', '750'),
    ('Indies only green vinyl, 1000 copies for the UK. RRP £27.99.', '1000'),
    ('Bad World exclusive. 1 of 500 on half black / half gold vinyl with foil numbering.', '500'),
    ('Edition Size - 1,000 | Vinyl - Red/White split | Hand-numbered | Gatefold', '1,000'),
    ('Extremely limited! 100 copies on hand-poured splatter vinyl, one per household.', '100'), ('1000 copies on marbled vinyl with an exclusive cover.', '1000'),
    ("Ezra Collective: Where I'm Meant To Be. Blue marble 2LP, limited x500, with OBI.", '500'),
    ('Out February 5th. 500 copies on translucent blue. 10 tracks. Side A: 21 minutes. Side B: 19 minutes.', '500'),
    ('Initial pressing of 1,000 on cloudy clear vinyl. Repress will be on black.', '1,000'),
    ('Limited edition coloured vinyl, exclusive to independent record shops. 12 tracks across 2 x 140g LPs. Includes 24-page booklet.', ''),
    ('Rough Trade Exclusive. Limited copies available on tangerine vinyl with a signed print. First 100 orders receive a free tote bag.', ''),
    ('Signed copies are available on a first come, first served basis while stocks last. One copy per customer.', ''),
    ('The debut album from Olivia Dean sold over 100,000 copies in its first year and won 3 awards. Now on 180g vinyl.', ''),
    ('Having sold more than 500,000 copies worldwide, The Thursday Murder Club author returns with a brand new mystery. Exclusive edition with sprayed edges.', ''),
    ('Originally released in 1977 and limited stock ever since, this reissue is cut from the original master tapes at Abbey Road.', ''),
    ('Only 5 copies left in stock! Order in the next 3 hours for dispatch today.', ''),
    ('We have 20 copies in our Leeds shop and more on the way. Limited edition indies-only blue vinyl.', ''),
    ('Limit: 2 copies per customer. HMV exclusive picture disc of the 1984 soundtrack.', ''),
    ('Limited to 1 per customer. Exclusive white vinyl pressing with alternate sleeve.', ''),
    ('Limited to one copy per person. Orders over this quantity will be cancelled.', ''), ('Limited edition gold vinyl, 180g, 2LP, £34.99. Released 13th March 2027.', ''),
    ('First edition, first printing. Signed by the author to the title page. Hardback, 512 pages, 234 x 156mm.', ''),
    ('Exclusive first edition with 3 extra chapters, a map, and sprayed edges. Published by Tor on 9 February 2027, 640 pages.', ''),
    ('Limited edition 25th anniversary vinyl. The album went to number 1 in 14 countries and has sold 8 million copies to date.', ''),
    ('Box set includes 5 LPs, a 60-page book, 10 art prints and a numbered certificate. Limited edition.', ''),
    ('Fans of 500 Days of Summer will love this soundtrack, back on vinyl in a limited edition exclusive colour.', ''),
    ('Limited edition Dinked pressing with bonus 7", postcard set and numbered sleeve. Dinked Edition 301.', ''),
    ('Dinked Edition No. 250! Exclusive colour vinyl, hand-numbered sleeve, bonus flexi. Quantities are limited so be quick.', ''),
    ('The 1975 – Being Funny In A Foreign Language. Limited edition clear vinyl, exclusive to HMV.', ''),
    ("Blink-182's ninth album on limited edition sea-blue vinyl. Indies exclusive. 17 songs.", ''),
    ('Maximum of 2 copies per household. This exclusive Assai edition includes an obi strip and a print.', ''),
    ("Super Rare Games #101 is an open pre-order: we'll make as many copies as are ordered. Includes a 32-page manual, sticker and 3 trading cards.", ''),
    ('Hardback. 400 pages. Signed exclusive edition with a new short story. £22.', ''),
    ('Limited edition 180g vinyl. Limited time only: 20% off all vinyl over £50 until 31 December.', ''),
    ('Wet Leg play an intimate in-store show for 300 people. Buy the exclusive green vinyl album bundle to get entry on 12th February.', ''),
    ('Album + ticket bundle. Venue capacity is 500. Doors 7pm. Collect your copy on the night.', ''),
    ('The first 200 people through the door on Record Store Day get a free goodie bag. Limited edition releases go on sale from 8am.', ''),
    ('The first 50 orders will come with a signed insert, chosen at random. Exclusive coloured vinyl LP.', ''),
    ('50 copies chosen at random will contain a golden ticket to see the band at Wembley Arena. Exclusive red vinyl.', ''),
    ('Limited edition vinyl reissue of the 1000-selling cult private press LP from 1971. Remastered with new liner notes.', ''),
    ('The original 1969 pressing ran to just 99 copies and now changes hands for £3,000. This new reissue is on 180g black vinyl with a facsimile sleeve.', ''),
    ('Original copies were limited to 500 in 1982 and are impossible to find. Back in print at last on black vinyl, with an unlimited run.', ''),
    ('Limited edition splatter vinyl. Mastered at 45rpm, pressed at 180g, housed in a 350gsm sleeve.', ''),
    ("Exclusive edition limited to stock on hand. We don't expect any more.", ''),
    ('Limited edition clear vinyl, 3 LPs, 33 tracks, recorded at Royal Albert Hall over 2 nights in October 2025. 5,000 fans attended each night.', ''),
    ('Folio Society edition. 16 colour illustrations, 480 pages, set in Garamond, bound in printed cloth, blocked in 2 foils. 10" x 6¾".', ''),
    ('New copies of the Waterstones exclusive edition with a red ribbon marker and 2 bonus letters. First come first served.', ''),
    ('Waterstones Exclusive Edition with an additional chapter. Winner of the 2025 Booker Prize. Over 1 million copies sold.', ''),
    ("Pre-order now. Limited edition white vinyl. Last year's Christmas single sold 10,000 copies in a week.", ''),
    ('Limited edition coloured vinyl. All 2,000 reviews on Trustpilot give us five stars. Free delivery over £75.', ''),
    ("Limited edition of the band's third album on orange vinyl, featuring '500 Miles' and 'Sunshine on Leith'.", ''),
    ('The Proclaimers. I\'m Gonna Be (500 Miles) 7" single, limited edition tartan vinyl.', ''),
    ('Released in a limited edition on 12 February 2027. Heavyweight 180 gram. Side D etching. Numbered.', ''),
    ('Limited to pre-orders only. Order before Sunday 10th January at midnight to guarantee a copy.', ''),
    ('Pre-order window closes 17 January. Every copy ordered will be pressed and hand-numbered. No limit on copies.', ''),
    ('Our copy of this is a limited edition from 2017, pressed on blue vinyl. Sleeve EX, vinyl NM.', ''),
    ("Limited stock! This 2xLP exclusive won't be around for long. 1000s of records in store and online.", ''),
    ('Enjoy this limited edition 7" of \'Common People\', backed with \'59 Lyndhurst Grove\'. Recorded in 1994.', ''),
    ('Limited edition vinyl. Stream count: 500 million. Tour: 40 dates. Hype: off the scale.', ''),
    ('Limited editions sell fast – 300 other people are looking at this right now.', ''),
    ("A limited number of signed copies are available. We'll allocate these at random to 100 customers.", ''),
    ("Limited edition print: 300mm x 300mm, 300gsm. Included with the exclusive 'moss green' vinyl.", ''),
    ("Exclusive white vinyl of the 2016 album, including the number 1 singles '7 Years' and 'Mama Said'. Limited.", ''),
    ('Limited deluxe CD in a 48-page hardback book. 2CD, 36 tracks, 14 previously unreleased. Catalogue number 500123.', ''),
    ('A limited edition run on recycled vinyl. For each copy sold, £1 goes to War Child. Last time we raised over £15,000.', ''),
    ('The Beatles 1962-1966. 3LP limited red vinyl. 38 tracks.', ''), ('Black Friday exclusive. Limited copies on red vinyl. Only 1 day to go!', ''),
    ('Exclusive colour vinyl from Fred again.. USB. Limited 4LP edition. 100 minutes of music.', ''),
    ('Catalogue number: LTD500. Limited edition cassette, clear shell. 11 tracks.', ''),
    ("In stock: 14 copies. Limited edition of the soundtrack on 'Heisenberg blue' vinyl.", ''),
    ('Tiny number of copies in stock of this limited 12". 5 remixes on 180g vinyl.', ''),
    ('These are the last 30 copies in the warehouse of the limited yellow vinyl edition. Now £15, was £28.', ''),
    ("Rough Trade's Album of the Year 2026. Exclusive edition with bonus CD of 6 demos. Copies are limited.", ''),
    ('Hand-numbered. Limited edition. Exclusive colour. Pre-order now, released 26.02.27.', ''),
    ("A new pressing of Bill Callahan's classic after 1,000s of requests. 180g black vinyl, limited quantities.", ''),
    ('Limited edition 40th anniversary cassette. £12. Buy 2 get 1 free across 1,000 titles.', ''),
    ('Exclusive edition featuring stencilled edges, 8 full page illustrations and a letter from the author. Limited to Waterstones shops only.', ''),
    ('Limited edition. Exclusively at HMV. 1000 Purehmv points with every purchase this weekend.', ''),
    ('Super Rare Games is a UK company that has published over 100 limited physical games since 2018. This title comes with a 40-page manual.', ''),
    ('Coming to Switch on cartridge this spring. More than 300,000 players on Steam. Limited physical edition, 3 cards in every pack.', ''),
    ('This 2LP set is limited edition and features 21 tracks with a total running time of 90 minutes. Edition includes 2 posters.', ''),
    ('Standard black vinyl version. The limited edition coloured version is sold out.', ''),
    ('Limited edition vinyl of the song that spent 12 weeks in the Top 40 and shifted 600,000 copies.', ''),
    ('Exclusive vinyl colour. Final copies! This was one of our best sellers in 2026 with over 800 sold.', '')])
def test_the_run_in_everyday_words(text, copies):
    assert stated_copies(text) == copies


@pytest.mark.parametrize("text,yes", [
    ('Signed, lined, dated and numbered first edition hardback by Robert Galbraith.', True), ('Every sleeve is stamped with its own unique number, from 1 to 400.', True)])
def test_numbered_in_everyday_words(text, yes):
    assert is_numbered(text) is yes


@pytest.mark.parametrize("text,yes", [
    ("Open vault! Order any time before 11.59pm on Sunday 17th January and we'll press exactly as many as you order.", True),
    ('Limited time pressing. Available until Friday 15th January at 5pm, then gone for good.', True),
    ("Pressed on demand: we'll only make as many records as are ordered during the pre-order period.", True),
    ('Available for 48 hours only. The number of copies pressed will be determined by how many are ordered.', True),
    ('Limited to the number of copies ordered by 9am Monday 11 January. Marble vinyl with print.', True),
    ('Limited to orders placed before midnight on 24th January. Hand-numbered, foil sleeve.', True),
    ('Final edition size will be set by demand. Ordering closes 12th January.', True),
    ("Pre-order by 14 January to guarantee your copy – we're pressing only what's been ordered.", True),
    ('Unlimited copies for a limited time. Order closes Tuesday 9am.', True),
    ('You have 7 days to order this one. When the window shuts we count up the orders and send that number to the plant.', True),
    ('Orders are open until 10 January, and the edition will be numbered to however many we sell.', True),
    ('Physical edition for Switch and PS5. Pre-orders are open for five weeks, until 5th February, with no cap on quantity.', True),
    ("500 copies only. Pre-order closes on Sunday or when they're all gone, whichever comes first.", False)])
def test_a_window_in_everyday_words(text, yes):
    assert is_timed(text) is yes


@pytest.mark.parametrize("text,day", [
    ('Shipping in March. 500 copies on splatter vinyl.', '2027-03'), ('Dispatching early February. Limited to 300.', '2027-02'),
    ('Hardback | Published 18 February 2027 | 384 pages | Signed exclusive edition', '2027-02-18'),
    ('Publication date: 04/03/2027. ISBN 9781529912345. Waterstones exclusive.', '2027-03-04'),
    ('Publishes 11th May 2027. Goldsboro exclusive, signed and numbered.', '2027-05-11'),
    ('The release date has moved from 22 January to 19 February 2027. All orders remain valid.', '2027-02-19'),
    ('Pressing plant delays mean this will now ship in late April. Thanks for your patience.', '2027-04')])
def test_a_date_in_everyday_words(text, day):
    assert out_date(text, date(2026, 12, 26)) == day


@pytest.mark.parametrize("names,artist,title,about,found", [
    (['Radiohead', 'The Cure', 'Taylor Swift', 'Oasis'], '', 'The Cure - Disintegration (Picture Disc)', '', 'The Cure'),
    (['Radiohead', 'The Cure', 'Taylor Swift', 'Oasis'], '', 'Pre-order: Radiohead - Hail to the Thief Live', '', 'Radiohead'),
    (['The Beatles', 'Queen'], '', 'Queen - A Night at the Opera (Clear)', '', 'Queen'), (['Queen'], 'Universal Music', 'Queen - Queen II (2026 Mix)', '', 'Queen'),
    (['Blink-182'], '', 'blink-182 - Enema of the State LP', '', 'Blink-182'), (['Charli XCX'], '', 'Charli xcx - Brat (Lime Vinyl)', '', 'Charli XCX'),
    (['Yes'], '', 'Yes - Close To The Edge (180g LP)', '', 'Yes'), (['Air'], '', 'Air - Moon Safari (25th Anniversary)', '', 'Air'),
    (['Love'], '', 'Love - Forever Changes LP', '', 'Love'), (['Pulp'], '', 'Pulp - More (Green Vinyl)', '', 'Pulp'),
    (['Garbage'], '', 'Garbage - Version 2.0 (2LP)', '', 'Garbage'), (['Low'], '', 'Low - HEY WHAT (LP)', '', 'Low'),
    (['The The'], '', 'The The - Soul Mining LP', '', 'The The'), (['Television'], '', 'Television - Marquee Moon', '', 'Television'),
    (['Heart'], '', 'Heart - Dreamboat Annie LP', '', 'Heart'), (['Doves'], '', 'Doves - Constellations For The Lonely', '', 'Doves'),
    (['Eagles'], '', 'Eagles of Death Metal - Death By Sexy', '', ''), (['James'], '', 'James Blake - Overgrown (2LP)', '', ''),
    (['Dave'], '', 'Dave Brubeck Quartet - Time Out', '', ''),
    (['Little Simz'], '', 'Gorillaz - Humanz (2LP)', 'Features guest spots from Little Simz, Vince Staples and Grace Jones.', ''),
    (['Kendrick Lamar'], '', 'SZA - SOS Deluxe: LANA', 'With guest appearances from Kendrick Lamar and Travis Scott.', ''),
    (['Damon Albarn'], '', 'Africa Express - Bahidorá', 'Guests include Damon Albarn and Fatoumata Diawara.', ''),
    (['Robert Smith', 'The Cure'], 'Chvrches', 'Screen Violence LP', "Features The Cure's Robert Smith on How Not To Drown.", ''),
    (['Steve Albini'], '', 'PJ Harvey - Rid of Me', 'Recorded by Steve Albini at Pachyderm Studio.', ''),
    (['Pink Floyd'], '', 'Easy Star All-Stars - Dub Side of the Moon', "Reggae reworking of Pink Floyd's classic.", ''),
    (['David Bowie'], 'Philip Glass', '"Heroes" Symphony', 'From the music of David Bowie and Brian Eno.', ''),
    (['Joy Division', 'The Cure'], '', 'Molchat Doma - Etazhi', 'RIYL: Joy Division, The Cure, New Order.', ''),
    (['Radiohead'], 'Thom Yorke', 'Anima', 'Third solo album from the Radiohead frontman.', ''),
    (['Radiohead'], '', 'The Smile - Cutouts LP', "The trio of Radiohead's Thom Yorke and Jonny Greenwood with Tom Skinner.", ''),
    (['Arctic Monkeys'], '', 'The Last Shadow Puppets - The Age of the Understatement', 'Alex Turner of Arctic Monkeys and Miles Kane.', ''),
    (['Aphex Twin'], '', 'Bogdan Raczynski - Boku Mo Wakaran', "Released on Aphex Twin's Rephlex label.", ''),
    (['The Beatles'], '', 'Badfinger - No Dice LP', 'Signed to Apple by The Beatles, produced by Geoff Emerick.', ''),
    (['Madlib'], '', 'Freddie Gibbs & Madlib - Piñata (10 Year Edition)', '', 'Madlib'),
    (['Alison Krauss'], '', 'Robert Plant & Alison Krauss - Raise The Roof', '', 'Alison Krauss'),
    (['Metallica'], '', 'Metallica & San Francisco Symphony - S&M2 4LP', '', 'Metallica'),
    (['Pharoah Sanders'], '', 'Floating Points, Pharoah Sanders & The London Symphony Orchestra - Promises', '', 'Pharoah Sanders'),
    (['Brian Eno'], '', 'Fred again.. & Brian Eno - Secret Life LP', '', 'Brian Eno'),
    (['The Band'], '', 'Bob Dylan & The Band - The Basement Tapes (2LP)', '', 'The Band'),
    (['Danny Brown'], '', 'JPEGMAFIA x Danny Brown - Scaring The Hoes (LP)', '', 'Danny Brown'), (['Queen'], '', 'Queen & David Bowie - Under Pressure 7"', '', 'Queen'),
    (['Kurt Vile'], '', 'Courtney Barnett / Kurt Vile - Lotta Sea Lice', '', 'Kurt Vile'), (['Wolf Alice', 'IDLES', 'Squid'], '', 'Idles - Ultra Mono LP', '', 'IDLES'),
    (['Blur', 'Pulp'], 'Various Artists', 'Trainspotting (Original Soundtrack) 2LP', 'Includes tracks by Blur, Pulp, Underworld and Iggy Pop.', ''),
    (['Eminem'], '', '8 Mile (Music From The Motion Picture) - Various', 'Includes Lose Yourself by Eminem.', '')])
def test_an_artist_in_everyday_words(names, artist, title, about, found):
    assert on_list(names, artist, title, about) == found
