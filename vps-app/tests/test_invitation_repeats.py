"""The user, 25 Dec: "why is it repeatedly showing me the pokemon amazon link". A monitor posted the same Amazon invitation again and
again: after a day each one was a "winner back in stock", with no word that it is by invitation."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import Deal, Raffle, SeenLead
from test_hobby_boxes import launch, sale  # noqa: F401
from test_invites import BOX, post

PAGE = "https://www.amazon.co.uk/-/en/gp/product/B0F2BDXW4J/?tag=zephyrmonitorsuk-20"
SALES = [sale(p, f"{BOX} Sealed UK", n) for n, p in enumerate((165, 170, 172, 168), 1)]


def invite(price="£79.99", url=PAGE, status="Invite Only", title=BOX):
    return post(title, url, channel="pokemon-aio-scraper", Price=price, Type="Restock", ASIN="B0F2BDXW4J", Seller="Sold by Amazon", Status=status)


@pytest.fixture()
def later(app):
    def pass_days(days):
        back = timedelta(days=days)
        with app.state.session_factory() as db:
            for row in db.execute(select(SeenLead)).scalars():
                db.delete(row)  # the 24 hours are over
            for row in [*db.execute(select(Raffle)).scalars(), *db.execute(select(Deal)).scalars()]:
                for name in ("created_at", "ingested_at", "notified_at"):
                    if getattr(row, name, None):
                        setattr(row, name, getattr(row, name) - back)
            db.commit()
    return pass_days


def test_the_same_invitation_is_told_once_a_week(app, launch, later):  # noqa: F811
    alerts, _, _ = launch(SALES, invite())
    assert len(alerts) == 1
    for url in (PAGE, "https://www.amazon.co.uk/dp/B0F2BDXW4J", "https://www.amazon.co.uk/gp/product/b0f2bdxw4j?psc=1"):
        later(2)
        assert len(launch(SALES, invite(url=url))[0]) == 1 and launch.answer["reason"] == "invitation_told"
    with app.state.session_factory() as db:
        assert len(db.execute(select(Raffle)).scalars().all()) == 1  # and one card
    later(2)  # eight days
    assert len(launch(SALES, invite())[0]) == 2


def test_a_lower_price_or_plain_stock_is_news(app, launch, later):  # noqa: F811
    launch(SALES, invite())
    later(1.1)
    assert len(launch(SALES, invite("£69.99"))[0]) == 2
    later(1.1)
    alerts = launch(SALES, invite("£69.99", status="In Stock"))[0]  # anyone can buy it now
    assert len(alerts) == 3 and alerts[-1].stock_urgency == "Restock" and "invitation" not in alerts[-1].price_signal


def test_an_invitation_never_says_back_in_stock(launch, later):  # noqa: F811
    launch(SALES, invite(status="In Stock"))
    later(1.1)
    alert = launch(SALES, invite())[0][-1]  # priced from memory
    assert alert.model_used.startswith("Saved price") and "By invitation" in alert.price_signal and alert.stock_urgency != "Restock"


def test_another_product_or_one_nobody_was_told_of_still_comes(app, launch, later):  # noqa: F811
    launch(SALES, invite())
    with app.state.session_factory() as db:
        db.execute(select(Raffle)).scalar_one().notified_at = None
        db.commit()
    later(1.1)
    assert len(launch(SALES, invite())[0]) == 2
    launch(SALES, invite(url="https://www.amazon.co.uk/dp/B0DXYZ1234", title="Pokemon TCG: Ascended Heroes Elite Trainer Box"))
    assert launch.answer["reason"] == "raffle"
