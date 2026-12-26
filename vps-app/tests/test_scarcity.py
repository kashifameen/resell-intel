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
