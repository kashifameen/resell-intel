"""SQLAlchemy 2.0 database engine, session management (SQLite WAL), and safe schema migrations."""

from __future__ import annotations

import logging
import secrets
from collections.abc import Generator
from pathlib import Path

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker


logger = logging.getLogger("resell-intel.database")


class Base(DeclarativeBase):
    pass


def _configure_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA busy_timeout=5000;")
    cursor.execute("PRAGMA foreign_keys=ON;")
    cursor.close()


def create_app_engine(database_url: str) -> Engine:
    connect_args: dict = {}
    if database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
        if database_url.startswith("sqlite:///") and not database_url.endswith(":memory:"):
            raw_path = database_url.replace("sqlite:///", "", 1)
            db_path = Path(raw_path)
            if db_path.parent and str(db_path.parent) not in ("", "."):
                db_path.parent.mkdir(parents=True, exist_ok=True)

    engine = create_engine(database_url, connect_args=connect_args, future=True)
    if database_url.startswith("sqlite"):
        event.listen(engine, "connect", _configure_sqlite_pragmas)
    return engine


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


def _ensure_sqlite_columns(engine: Engine) -> None:
    """Idempotently add new columns to existing SQLite tables without losing data."""
    if not str(engine.url).startswith("sqlite"):
        return

    migrations = {
        "price_points": [("product_key", "VARCHAR(120)")],
        "watch_items": [
            ("source", "VARCHAR(8) NOT NULL DEFAULT ''"),
            ("product_key", "VARCHAR(120) NOT NULL DEFAULT ''"),
            ("value_gbp", "FLOAT"),
            ("payout_gbp", "FLOAT"),
            ("sold_30d", "INTEGER"),
            ("rrp_gbp", "FLOAT"),
            ("last_win_at", "DATETIME"),
            ("expires_at", "DATETIME"),
            ("dismissed", "BOOLEAN NOT NULL DEFAULT 0"),
            ("auctions_checked_at", "DATETIME"),
        ],
        "search_misses": [("few_json", "TEXT"), ("seen_json", "TEXT"), ("best_is_dearest", "BOOLEAN NOT NULL DEFAULT 0")],
        "deals": [
            ("posted_at", "DATETIME"),
            ("also_at_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("vinted_price_gbp", "FLOAT"),
            ("live_market_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("before_move_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("page_answer_json", "TEXT NOT NULL DEFAULT '{}'"),
            ("sold_30d_count", "INTEGER"),
            ("price_signal", "VARCHAR(160) NOT NULL DEFAULT ''"),
            ("seen_in", "VARCHAR(300) NOT NULL DEFAULT ''"),
            ("cart_url", "VARCHAR(200) NOT NULL DEFAULT ''"),
            ("value_low_gbp", "FLOAT"),
            ("value_market_gbp", "FLOAT"),
            ("value_high_gbp", "FLOAT"),
            ("comps_used", "INTEGER NOT NULL DEFAULT 0"),
            ("price_confidence", "VARCHAR(8) NOT NULL DEFAULT ''"),
            ("confidence_score", "INTEGER NOT NULL DEFAULT 0"),
            ("confidence_note", "VARCHAR(300) NOT NULL DEFAULT ''"),
            ("cashback_gbp", "FLOAT NOT NULL DEFAULT 0"),
            ("category", "VARCHAR(64) NOT NULL DEFAULT 'retail_tech'"),
            ("source_platform", "VARCHAR(32) NOT NULL DEFAULT 'retail'"),
            ("disqualification_reason", "TEXT NOT NULL DEFAULT ''"),
            ("owner_user_id", "INTEGER REFERENCES users(id) ON DELETE CASCADE"),
            ("payout_matrix_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("best_exit_platform", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("best_exit_net_gbp", "FLOAT"),
            ("best_exit_roi_pct", "FLOAT"),
            ("active_listings_count", "INTEGER"),
            ("sold_90d_count", "INTEGER"),
            ("saturation_label", "VARCHAR(64) NOT NULL DEFAULT ''"),
            ("saturation_source", "VARCHAR(32) NOT NULL DEFAULT ''"),
            ("image_url", "TEXT NOT NULL DEFAULT ''"),
            ("identified_from_image", "BOOLEAN NOT NULL DEFAULT 0"),
            ("bundle_items_json", "TEXT NOT NULL DEFAULT '[]'"),
            ("price_basis", "VARCHAR(16) NOT NULL DEFAULT ''"),
            ("price_basis_note", "TEXT NOT NULL DEFAULT ''"),
            ("search_query", "VARCHAR(200) NOT NULL DEFAULT ''"),
            ("comps_rejected", "INTEGER NOT NULL DEFAULT 0"),
            ("link_status", "VARCHAR(16) NOT NULL DEFAULT 'unchecked'"),
            ("link_status_detail", "VARCHAR(160) NOT NULL DEFAULT ''"),
            ("link_checked_at", "DATETIME"),
            ("link_dead_since", "DATETIME"),
            ("is_gem", "BOOLEAN NOT NULL DEFAULT 0"),
            ("link_dead_strikes", "INTEGER NOT NULL DEFAULT 0"),
            ("link_unknown_streak", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "app_settings": [
            ("auction_min_profit_gbp", "FLOAT NOT NULL DEFAULT 15.0"),
            ("auction_min_roi_pct", "FLOAT NOT NULL DEFAULT 25.0"),
            ("auction_digest", "BOOLEAN NOT NULL DEFAULT 1"),
            ("auction_alerts", "BOOLEAN NOT NULL DEFAULT 1"),
            ("auction_digest_day", "VARCHAR(10) NOT NULL DEFAULT ''"),
            ("auction_results_per_day", "INTEGER NOT NULL DEFAULT 20"),
            ("auction_checks_per_day", "INTEGER NOT NULL DEFAULT 2"),
            ("vinyl_artists", "TEXT NOT NULL DEFAULT ''"),
            ("notify_high_roi", "BOOLEAN NOT NULL DEFAULT 1"),
            ("notify_categories", "TEXT NOT NULL DEFAULT ''"),
            ("user_id", "INTEGER REFERENCES users(id) ON DELETE CASCADE"),
            ("ntfy_topic", "VARCHAR(160) NOT NULL DEFAULT ''"),
            ("ebay_business_fee_pct", "FLOAT NOT NULL DEFAULT 12.8"),
            ("ebay_business_order_fee_gbp", "FLOAT NOT NULL DEFAULT 0.30"),
            ("ebay_regulatory_fee_pct", "FLOAT NOT NULL DEFAULT 0.35"),
            ("stockx_fee_pct", "FLOAT NOT NULL DEFAULT 9.5"),
            ("stockx_processing_pct", "FLOAT NOT NULL DEFAULT 3.0"),
            ("stockx_shipping_gbp", "FLOAT NOT NULL DEFAULT 4.0"),
            ("default_cashback_pct", "FLOAT NOT NULL DEFAULT 0.0"),
            ("notify_min_tier", "VARCHAR(16) NOT NULL DEFAULT 'watchlist'"),
            ("packaging_gbp", "FLOAT NOT NULL DEFAULT 0.0"),
            ("min_roi_box_pct", "FLOAT NOT NULL DEFAULT 8.0"),
            ("high_priority_on_stacked", "BOOLEAN NOT NULL DEFAULT 0"),
            ("notify_fast_sellers_only", "BOOLEAN NOT NULL DEFAULT 0"),
            ("sniper_min_profit_gbp", "FLOAT NOT NULL DEFAULT 30.0"),
            ("sniper_min_roi_pct", "FLOAT NOT NULL DEFAULT 35.0"),
            ("sniper_min_sold_30d", "INTEGER NOT NULL DEFAULT 10"),
            ("sniper_require_high_confidence", "BOOLEAN NOT NULL DEFAULT 1"),
        ],
        "server_posts": [
            ("category", "VARCHAR(32) NOT NULL DEFAULT ''"),
            ("sampled_profit_gbp", "FLOAT"),
            ("sampled_sold_30d", "INTEGER"),
            ("sampled_at", "DATETIME"),
            ("ai_score", "INTEGER"),
            ("ai_note", "VARCHAR(160) NOT NULL DEFAULT ''"),
        ],
        "ledger_entries": [
            ("printed_unit_gbp", "FLOAT"),
            ("sale_fees_gbp", "FLOAT"),
            ("sale_postage_gbp", "FLOAT"),
            ("sale_packaging_gbp", "FLOAT"),
            ("sale_group", "VARCHAR(16) NOT NULL DEFAULT ''"),
            ("split_from_id", "INTEGER"),
            ("target_sell_gbp", "FLOAT"),
            ("target_roi_pct", "FLOAT"),
            ("target_hit_at", "DATETIME"),
            ("target_told_at", "DATETIME"),
            ("value_gbp", "FLOAT"),
            ("value_low_gbp", "FLOAT"),
            ("value_market_gbp", "FLOAT"),
            ("value_high_gbp", "FLOAT"),
            ("value_comps", "INTEGER NOT NULL DEFAULT 0"),
            ("value_sold_30d", "INTEGER"),
            ("value_confidence", "VARCHAR(8) NOT NULL DEFAULT ''"),
            ("value_note", "VARCHAR(300) NOT NULL DEFAULT ''"),
            ("valued_at", "DATETIME"),
            ("value_checked_at", "DATETIME"),
        ],
        "backlog_leads": [
            ("posted_at", "DATETIME"),
        ],
        "raffles": [
            ("source", "VARCHAR(16) NOT NULL DEFAULT 'discord'"),
            ("recommendation", "VARCHAR(8) NOT NULL DEFAULT ''"),
            ("est_profit_high_gbp", "FLOAT"),
            ("closing_alert_at", "DATETIME"),
            ("preorder_state", "VARCHAR(16) NOT NULL DEFAULT ''"),
            ("preorder_alert_at", "DATETIME"),
            ("told_to", "TEXT NOT NULL DEFAULT ''"),
        ],
        "drops": [
            ("told_to", "TEXT NOT NULL DEFAULT ''"),
            ("numbered", "BOOLEAN NOT NULL DEFAULT 0"),
            ("uncapped", "BOOLEAN NOT NULL DEFAULT 0"),
            ("taken_off", "BOOLEAN NOT NULL DEFAULT 0"),
        ],
        "drop_items": [
            ("out_at", "VARCHAR(5) NOT NULL DEFAULT ''"),
            ("hour_said", "BOOLEAN NOT NULL DEFAULT 1"),
        ],
        "radar_runs": [
            ("cost_usd", "FLOAT NOT NULL DEFAULT 0"),
        ],
        "sold_comps": [
            ("image_url", "TEXT NOT NULL DEFAULT ''"),
        ],
        "waiting_emails": [
            ("given_up_at", "DATETIME"),
        ],
        "device_tokens": [
            ("user_id", "INTEGER REFERENCES users(id) ON DELETE CASCADE"),
        ],
        "users": [
            ("forwarding_verification", "TEXT NOT NULL DEFAULT ''"),
            ("forwarding_verification_at", "DATETIME"),
            ("last_inbound_at", "DATETIME"),
            ("session_epoch", "INTEGER NOT NULL DEFAULT 0"),
        ],
    }
    indexes = [
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_app_settings_user_id ON app_settings(user_id)",
        "CREATE INDEX IF NOT EXISTS ix_deals_owner_user_id ON deals(owner_user_id)",
        "CREATE INDEX IF NOT EXISTS ix_device_tokens_user_id ON device_tokens(user_id)",
        "CREATE INDEX IF NOT EXISTS ix_deals_link_status ON deals(link_status)",
        "CREATE INDEX IF NOT EXISTS ix_deals_price_confidence ON deals(price_confidence)",
        "CREATE INDEX IF NOT EXISTS ix_raffles_source ON raffles(source)",
        "CREATE INDEX IF NOT EXISTS ix_price_points_product_key ON price_points(product_key)",
        "CREATE INDEX IF NOT EXISTS ix_watch_items_expires_at ON watch_items(expires_at)",
    ]

    with engine.begin() as conn:
        for table, cols in migrations.items():
            existing = {
                row[1]
                for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()
            }
            for col_name, col_ddl in cols:
                if col_name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_ddl}"))
                    if (table, col_name) == ("waiting_emails", "given_up_at"):  # the time was kept in received_at before
                        conn.execute(text("UPDATE waiting_emails SET given_up_at = received_at WHERE next_try_at IS NULL"))
        for ddl in indexes:
            conn.execute(text(ddl))


def _sync_admin_password(db: Session, admin, settings) -> None:
    """ADMIN_PASSWORD in .env opens the account again when it was *changed* there (a way back in for who forgot theirs).

    A password that was changed on the Settings page stays: before, every restart quietly put the one from .env back."""
    from app.security import hash_password, verify_password_hash

    db.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations (name VARCHAR(64) PRIMARY KEY, applied_at VARCHAR(40))"))
    applied = db.execute(text("SELECT applied_at FROM schema_migrations WHERE name = 'admin_password'")).scalar_one_or_none()
    wanted = settings.admin_password
    if verify_password_hash("replace_with_strong_admin_password", admin.password_hash):  # the example in .env.example: known to everyone
        admin.password_hash = hash_password(secrets.token_urlsafe(24))
        admin.session_epoch = (admin.session_epoch or 0) + 1
        db.commit()
        logger.error("The admin's password was the public example, so it was switched off. Set ADMIN_PASSWORD in .env and restart.")
    if not wanted or (applied and verify_password_hash(wanted, applied)):
        return
    if not verify_password_hash(wanted, admin.password_hash):
        admin.password_hash = hash_password(wanted)
        admin.session_epoch = (admin.session_epoch or 0) + 1
        logger.info("Admin password set from ADMIN_PASSWORD.")
    db.execute(text("INSERT OR REPLACE INTO schema_migrations (name, applied_at) VALUES ('admin_password', :hash)"), {"hash": hash_password(wanted)})
    db.commit()


def _migrate_private_seller_fee(db: Session, settings) -> None:
    """One-time migration: switch legacy 13% business-seller default rows to 0% UK private seller rate."""
    db.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations (name VARCHAR(64) PRIMARY KEY, applied_at VARCHAR(40))"))
    done = db.execute(text("SELECT applied_at FROM schema_migrations WHERE name = 'private_seller_fee_0pct'")).scalar_one_or_none()
    if done:
        return
    res = db.execute(text("UPDATE app_settings SET platform_fee_pct = 0.0 WHERE platform_fee_pct = 13.0"))
    db.execute(text("INSERT OR REPLACE INTO schema_migrations (name, applied_at) VALUES ('private_seller_fee_0pct', 'applied')"))
    db.commit()
    if res.rowcount:
        logger.info("Migrated %d app_settings row(s) from 13%% business fee to 0%% UK private seller fee.", res.rowcount)


def ensure_admin_user(session_factory: sessionmaker[Session], settings) -> int:
    """Create the primary admin account from ADMIN_EMAIL/ADMIN_PASSWORD if no admin exists. Returns admin id."""
    from sqlalchemy import select

    from app.models import User
    from app.security import hash_password

    with session_factory() as db:
        _migrate_private_seller_fee(db, settings)
        admin = db.execute(
            select(User).where(User.is_admin.is_(True)).order_by(User.id.asc()).limit(1)
        ).scalar_one_or_none()
        if admin is not None:
            _sync_admin_password(db, admin, settings)
            return admin.id

        email = (settings.admin_email or "admin@kashjelly.vip").strip().lower()
        existing = db.execute(select(User).where(User.email == email)).scalar_one_or_none()
        if existing is not None:
            existing.is_admin = True
            db.commit()
            return existing.id

        password = settings.admin_password or settings.dashboard_password
        if not password:
            password = secrets.token_urlsafe(18)
            logger.warning(
                "ADMIN_PASSWORD is not set: created admin %s with an unusable random password. "
                "Set ADMIN_PASSWORD in .env and restart to sign in.",
                email,
            )
        admin = User(
            email=email,
            password_hash=hash_password(password),
            display_name=settings.admin_display_name or "Admin",
            is_admin=True,
        )
        db.add(admin)
        db.commit()
        _sync_admin_password(db, admin, settings)
        logger.info("Created primary admin account (id=%s).", admin.id)
        return admin.id


def admin_addresses(settings) -> set[str]:
    """Addresses that are, or will become, an admin's."""
    listed = [settings.admin_email or "", *(settings.admin_emails or "").split(",")]
    return {e.strip().lower() for e in listed if "@" in e}


def promote_extra_admins(session_factory: sessionmaker[Session], settings) -> int:
    """Make the accounts listed in ADMIN_EMAILS admins. Only accounts that already exist. Returns how many changed.

    The first admin stays the owner of the shared feed's settings and the global alert channels."""
    from sqlalchemy import func, select

    from app.models import User

    emails = {e.strip().lower() for e in (settings.admin_emails or "").split(",") if "@" in e}
    if not emails:
        return 0
    with session_factory() as db:
        users = db.execute(select(User).where(func.lower(User.email).in_(emails), User.is_admin.is_(False))).scalars().all()
        for user in users:
            user.is_admin = True
            logger.info("User %s made admin from ADMIN_EMAILS.", user.id)
        db.commit()
        there = set(db.execute(select(func.lower(User.email)).where(func.lower(User.email).in_(emails))).scalars())
        if missing := len(emails - there):
            logger.warning("%d of the addresses in ADMIN_EMAILS have no account yet. Signing up with one takes the invite code.", missing)
        return len(users)


def _migrate_to_multi_user(engine: Engine, session_factory: sessionmaker[Session], admin_id: int) -> None:
    """One-time, idempotent move of single-user state (settings, devices, deal status/profit) onto the admin."""
    from sqlalchemy import select

    from app.models import Deal, LedgerEntry, UserDealState

    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations (name VARCHAR(64) PRIMARY KEY, applied_at VARCHAR(40))"))
        done = conn.execute(text("SELECT 1 FROM schema_migrations WHERE name = 'v2_multi_user'")).first()
        if done:
            return

        has_admin_settings = conn.execute(
            text("SELECT 1 FROM app_settings WHERE user_id = :uid"), {"uid": admin_id}
        ).first()
        if not has_admin_settings:
            conn.execute(
                text(
                    "UPDATE app_settings SET user_id = :uid WHERE id = "
                    "(SELECT MIN(id) FROM app_settings WHERE user_id IS NULL)"
                ),
                {"uid": admin_id},
            )
        conn.execute(text("UPDATE device_tokens SET user_id = :uid WHERE user_id IS NULL"), {"uid": admin_id})

    with session_factory() as db:
        legacy = db.execute(
            select(Deal).where(
                (Deal.status != "new")
                | Deal.realized_profit_gbp.is_not(None)
                | Deal.actual_buy_gbp.is_not(None)
            )
        ).scalars().all()
        for deal in legacy:
            db.add(UserDealState(user_id=admin_id, deal_id=deal.id, status=deal.status or "new"))
            if deal.status == "bought" or deal.actual_buy_gbp is not None or deal.realized_profit_gbp is not None:
                sold = deal.actual_sell_gbp is not None
                db.add(
                    LedgerEntry(
                        user_id=admin_id,
                        deal_id=deal.id,
                        title=deal.title,
                        retailer=deal.retailer,
                        sku=deal.sku,
                        quantity_bought=1,
                        actual_buy_gbp=deal.actual_buy_gbp if deal.actual_buy_gbp is not None else deal.buy_price_gbp,
                        target_exit_platform="",
                        bought_at=deal.ingested_at,
                        actual_sell_gbp=deal.actual_sell_gbp,
                        sold_at=deal.ingested_at if sold else None,
                        realized_profit_gbp=deal.realized_profit_gbp,
                        source="manual",
                    )
                )
        db.commit()
        if legacy:
            logger.info("Migrated %d legacy deal workflow rows onto admin user %s.", len(legacy), admin_id)

    with engine.begin() as conn:
        conn.execute(
            text("INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES ('v2_multi_user', datetime('now'))")
        )


def init_db(engine: Engine, settings=None) -> int | None:
    """Create tables, apply additive column migrations, bootstrap admin, and run one-time data moves."""
    from app import models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    _ensure_sqlite_columns(engine)
    if settings is None:
        return None
    session_factory = build_session_factory(engine)
    admin_id = ensure_admin_user(session_factory, settings)
    _migrate_to_multi_user(engine, session_factory, admin_id)
    promote_extra_admins(session_factory, settings)
    _run_once(engine, "gems_v1", _backfill_gems)
    _run_once(engine, "shoe_channels_v1", _open_shoe_channels)
    return admin_id


def _run_once(engine: Engine, name: str, step) -> None:
    """Run a one-time data step guarded by schema_migrations (safe across restarts and re-deploys)."""
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE IF NOT EXISTS schema_migrations (name VARCHAR(64) PRIMARY KEY, applied_at VARCHAR(40))"))
        if conn.execute(text("SELECT 1 FROM schema_migrations WHERE name = :n"), {"n": name}).first():
            return
        step(conn)
        conn.execute(text("INSERT OR IGNORE INTO schema_migrations (name, applied_at) VALUES (:n, datetime('now'))"), {"n": name})


def _backfill_gems(conn) -> None:
    from app.services.gems import GEM_BACKFILL_SQL
    from app.services.research import SATURATION_HIGH

    conn.execute(text(GEM_BACKFILL_SQL), {"high": SATURATION_HIGH})


SHOE_WORDS = {"sneakers", "trainers", "footwear", "shoes", "football-boots"}  # what the ignored list came with until 28 Dec 2026


def _open_shoe_channels(conn) -> None:
    """Take the shoe words out of the stored lists of ignored channels. What an admin added to them stays."""
    for row_id, names in conn.execute(text("SELECT id, ignored_channels FROM app_settings")).all():
        kept = [n.strip() for n in (names or "").split(",") if n.strip() and n.strip().lower() not in SHOE_WORDS]
        conn.execute(text("UPDATE app_settings SET ignored_channels = :names WHERE id = :id"), {"names": ", ".join(kept), "id": row_id})


def get_db_session(session_factory: sessionmaker[Session]) -> Generator[Session, None, None]:
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
