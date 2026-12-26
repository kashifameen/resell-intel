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
