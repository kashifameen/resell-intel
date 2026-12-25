"""Posts written by people who had not seen the program (all invented): is a disc sold here, or a code to download the game?
A boxed game must never be taken for a download, or its alert is lost. A download that nobody notices is priced as the boxed game."""
import json
from pathlib import Path

from app.services.lanes import DIGITAL, never_worth
from app.services.said_elsewhere import full_title

POSTS = json.loads((Path(__file__).parent / "fixtures" / "download_wording.json").read_text(encoding="utf-8"))


def _refused(post: dict) -> bool:
    text = f"[Embed 1]\nTitle: {post['title']}\nURL: https://www.hotukdeals.com/deals/x-1\nPrice: £{post['price']:.2f}\nRetailer: {post['shop']}\nDescription: {post['text']}"
    return never_worth(full_title(post["title"], text), post["price"]) == DIGITAL


def test_no_boxed_game_is_taken_for_a_download():
    boxed = [post for post in POSTS if post["answer"] == "boxed"]
    assert len(boxed) > 200 and not [post["text"] for post in boxed if _refused(post)]


def test_most_downloads_are_noticed_and_all_of_a_shop_that_has_nothing_else():
    noticed = {name: [_refused(post) for post in POSTS if post["answer"] == "download" and post["set"] == name] for name in {post["set"] for post in POSTS}}
    assert all(noticed["all shops"]) and len(noticed["all shops"]) > 40
    assert sum(noticed["ordinary shops"]) >= 38 and sum(noticed["shops that sell both"]) >= 31  # of 45 and 40; before anything was made for them: 8 and 6
