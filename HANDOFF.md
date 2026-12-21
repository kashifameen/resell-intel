# Handover: Resell Intel

_Last updated: 14 Dec 2026 (afternoon). Update this file at the end of any session that changes things._

## Goals
- UK retail-arbitrage deal finder: read Discord deal posts, price them against UK resale (eBay sold first), and alert only on real profit.
- **eBay prices are the key input**, and they must be **as cheap as possible**. No £20–100/month subscriptions. Free tiers and caches first.
- Keep valuing deals while Gemini's daily allowance is used up: a Claude backup valuer runs hourly.
- AI spend: $6 cap in December 2026, released hourly as a daily allowance. Back to $10/month in January automatically.
- Alerts: only qualified (green) deals notify. Disqualified ones still show on the dashboard.
- **LEGO focus, sealed only** (user, 14 Dec): used, opened or loose LEGO is dropped. LEGO is priced on eBay New sales.
- **Own research:** a daily Claude LEGO hunt searches UK retailers for sealed sets. Vinted is out: it blocks bots, and getting past that is evasion.
- **Brand-new stock only, nothing to do with Vinted** (user, 15 Dec).
  - Second-hand posts are dropped at ingest (`second_hand`: Vinted, Depop, Gumtree, used, pre-owned, refurbished…) and again after the AI.
  - Old second-hand deals were moved to Passed once.
  - TCGdex single-card pricing is off.
- **No single trading cards; sealed TCG is fine** (user, 16–17 Dec: "I just don't want to be buying single pokemon cards").
  - 16 Dec removed all cards; on 17 Dec the user narrowed that to singles only.
  - `normalizer.is_single_card`: a card number such as 125/197, PSA/BGS/CGC grades, slabs, singles, alt/full art, SIR, card lots. Sealed words (ETB, booster box/bundle, tin, collection, UPC…) are allowed unless there's a card number or grade.
  - Dropped at ingest as `single_card`, after the AI, and in Claude imports. Card channels are watched again; channels named singles/graded/slabs/psa are skipped.
- **The Claude plan does the valuing** (user, 17 Dec: use the $100/month Claude plan instead of raising the Gemini cap). Scheduled tasks run on the plan; the app's own API calls can't.
  - The hourly valuer takes 40 leads per run, at :58, plus a second run at :28. If the plan hits its usage limits, drop the :28 run.
  - `/api/backlog` is ranked by screened profit, then `lead_priority`: proven/focus channel +3, a brand that resells +2, 50%+ off +1, £20–£400 +1. Then newest.
  - Junk never enters the backlog (`is_backlog_junk`: Blu-ray/DVD/books/cables/supplements/refills…, except steelbooks and limited editions). `/health` → `backlog.junk_skipped`.
- **eBay tracker posts are not deals** (user, 18 Dec: "Buy Now leads to a full-price listing, not the £25"). Posts like "Pokémon 30th Booster Bundle SOLD!" from *-ebay-tracker channels report an eBay sale and quote retail; their only link is that eBay listing.
  - Dropped at ingest (`ebay_tracker`: every product link is eBay, and the post says SOLD! or the channel name has "tracker").
  - Open ones moved to Passed once (`hide_ebay_tracker_v1.done`, `/health` → `hidden_ebay_tracker`).
- **Sold comparables are labelled by their link** (`links.marketplace_from_url`): the AI used to call eBay sales "Vinted UK". It applies to new comps and, through the `marketplace_label` filter, to old ones. The Vinted UK button is a Vinted search.
- **Busiest channels we skip:** Settings → channels (admin) lists skipped channels by posts since restart, each with a Watch button.
- **Channels earn their place on new-item deals, last 30 days:**
  - **proven** = 2+ winners at a 5%+ win rate: watched, and AI first;
  - under a 2% win rate after 20 deals: free check only;
  - the online-flips channel is always focus/proven; raffle, release and drop channels are never pruned;
  - scorecard on Settings → channels (admin).
- **No listing-scraping integrations** (user decision, 14 Dec): no Vinted/eBay cheap-listing finder and no value book. Just keep an eye on LEGO sets.
- **Realistic sold prices** (user, 14 Dec: "cards sell for £15, the odd rare one £200, you averaged it into a win"). One rule for every sold-price figure: `price_basis.realistic_price`.
  - Outliers above 2× or below 0.4× the median are left out.
  - With 2 sales, the lower one is used.
  - A wide spread is priced at the lower quartile.
  - An AI figure is never used above the comps.

## System map
- **`lxc-forwarder/`**
  - Discord forwarder on the home Proxmox LXC 104.
  - Also fetches eBay pages for the VPS from the home IP.
  - Auto-updates from `main` every 5 minutes; a restart resets its in-memory eBay pause.
- **`vps-app/`**
  - FastAPI + SQLite + HTMX at https://deals.kashjelly.vip, running under docker compose on the VPS (`/opt/resell-intel/vps-app`).
  - Instant deploy when `main` changes (GitHub Action, plus a 5-minute timer), with health-check rollback.
- **Scheduled cloud tasks:**
  - release & raffle radar (`trig_018KSyXbARanqszDL2Tgm3zG`), twice daily at 06:38 and 17:38 UK, posts to GitHub issue #3. It covers every new-product category except footwear and tickets, keeps items at £30+ profit or 50%+ ROI, up to 40 items;
  - hourly backup valuer (`trig_015VLHg9NeVVYpnHooDX219a`) at :58: Claude values `/api/backlog` leads and writes JSON to issue #4, which the app imports;
  - daily LEGO hunt (`trig_01WwCf7JehY4i8RAUJFjSr57`), 10:41 UK: Claude searches UK retailers for sealed LEGO below eBay new sold and writes `{"finds": [...]}` to issue #5, which the app imports.
- **eBay price chain, in order:**
  1. 24 h sold cache.
  2. Home forwarder lookup. It backs off 1 h → 6 h → 24 h on 403/429.
  3. Apify `caffein.dev/ebay-sold-listings`, free plan:
     - only for leads with a buy price of £15 or more;
     - capped at 1200 results a month and spread across the day;
     - usage file `apify_usage.json`.
  4. TCGdex (Cardmarket) for Pokémon singles.
  5. BrickLink: built, but off because there are no keys.
  6. eBay Browse API asking prices, lower quartile. Turns on when the keys exist.
  7. Otherwise the lead goes to the Claude backlog unscreened.

## Rules (keep these)
- **The repo is public.** Never commit, paste or print secrets.
  - The user puts keys straight into the VPS `.env`: `APIFY_TOKEN`, `EBAY_CLIENT_ID`, `EBAY_CLIENT_SECRET`, `BRICKLINK_*`, `INGEST_SECRET`, and so on.
  - Never ask for keys in chat. Never put them in code, scheduled-task prompts or environment variables.
- Work on branch `claude/adoring-turing-87ldcu`. Push the branch, then fast-forward `main` with exactly:
  `git fetch -q origin main && git merge-base --is-ancestor origin/main HEAD && echo FF-OK && git push origin HEAD:main 2>&1 | tail -1`
  The user wants changes shipped straight away.
- Commits end with the Co-Authored-By and Claude-Session trailers. No model IDs in commits.
- **No bot-protection evasion:**
  - no browser-fingerprint impersonation;
  - no residential proxy rotation;
  - no use of the user's eBay login for scraping (it risks their seller account).
- Don't work around permission denials. No foreground `sleep N; cmd` chains: use until-loops or background jobs.
- Run tests with `cd vps-app && .venv/bin/python -m pytest tests -q`. Currently 428 pass.

## Fixed / built (all live on main)
| Commit | What |
|---|---|
| 972029b | Claude backup valuer: backlog table, `/api/backlog`, imports valuations from issue #4 |
| 64aa55b | Unreadable posts skipped before they use an hourly eBay slot |
| 039bd9d | Price parser reads `Price: 45.00` and bare decimals; leads reach the backlog when eBay blocks; status-coded eBay diagnostics; forwarder pauses on 403 |
| 7ac5082 | Unscreened leads under £10 are skipped |
| 4b06225 | Gentler home lookups, 24 h sold cache, Browse API fallback |
| c9b9c62 | TCGdex (Pokémon) and BrickLink (LEGO) reference prices |
| 3b7ecf6 | No eBay attempts from the VPS IP; home probe slows to 1 h/6 h/24 h |
| 0c61e2a | Apify eBay UK sold prices inside the free plan |
| c6cfe82 | No push alerts for disqualified deals |
| 29b46a3 | Realistic sold price everywhere + one-off re-price of the last 14 days' deals (775 checked, 502 lowered, 5 no longer wins) |
| (14 Dec pm) | Re-price v2 of **all** deals (`reprice_realistic_v2.done`): one stored sale caps the AI figure; AI-only deals get a "check before buying" note; bundles skipped. A single comp also caps the AI figure in research and in Claude imports |
| c0f481c | Sealed-LEGO-only filter (ingest + after AI), LEGO priced on New sales, daily Claude LEGO hunt feed (issue #5) |
| be9fdaf | Brand-new only: second-hand/Vinted dropped at ingest and after AI; TCGdex singles off; channels judged on 30-day new-item win rate (proven/pruned), online flips always first, raffle channels never pruned; admin scorecard in Settings; one-off hid 902 of 939 open second-hand deals (status → passed) |
| 99b0e57 | Comps labelled by their URL (no more "Vinted" badges opening eBay); eBay tracker posts (SOLD!/channel name "tracker") dropped at ingest |
| (18 Dec) | **Buy Now fix + monitor-embed reader.** (1) The shared feed now really hides `Deal.status == "passed"`: before this, every "hide" one-off was invisible because the feed only looked at per-user state. (2) `services/monitor_embed.py` reads monitor embeds (`URL:`/`Price:`/`Old Price:`/`Discount:`/`Stock:`/`ASIN:`/`Seller:`/eBay Solds `_nkw`): Buy Now becomes the shop page, and the post's price replaces the AI's when they differ >10%. A lead whose only link is an eBay/Vinted listing is dropped (`no_buy_link`); no link at all = in-store, kept. (3) Backlog stores the shop link; Claude imports with only an eBay/Vinted link are skipped. (4) Free screen searches eBay with the monitor's own query. (5) Report shows "From the post: £x (was £y, z% off · stock · seller)". (6) One-off `sweep_feed_v1.done` (`/health` → `feed_sweep`): second-hand/single card/tracker/eBay-or-Vinted-only deals hidden, fixable eBay links swapped for the shop link |
| 89f57c1 + next (18 Dec pm) | **ROI upgrades from a full channel review.** `GET /api/channels` (public, names + counts) lists every channel with its watch decision and record. `services/prefilter.py`: monitor posts that cannot clear the profit bar even at the shop's old price are dropped at ingest (`ingest_no_margin_at_rrp`; hype products and proven channels exempt; no old price = only judged in restock feeds). `services/product_memory.py` (`/health` → `product_memory`): a product checked in the last 7 days (winner) or 48 h (loser) is answered without AI: winner restock → new deal at once, dearer shop → "also at" on the card (`deals.also_at_json`), same loser price → skipped. Feed hides disqualified by default (cookie `hide_dq=0` to show), new "Near misses" tab (within £5 of the bar). Backlog junk list covers beauty/consumables/kitchen basics. Channel picker: hidden (`passed`) deals no longer count towards a channel's record, "tracker" channels are skipped and can never be "proven" (the eBay tracker channel had been "proven" on unbuyable wins and was taking the AI budget) |
| (18 Dec eve) | **More-money upgrades.** Product memory also matches open release-radar items (`Raffle.source == "radar"`, not "skip"): a shop post at ≤110% of RRP that clears the bar at the low resale estimate becomes a "Hot list" deal with no AI call (`product_memory.radar_in_stock`). Restock/Hot-list pushes say why, go at ntfy priority 5 and open the shop link directly. Near-miss tab also includes deals that clear the bar on their best exit (e.g. Vinted). Card shows "Suggested: buy up to N" from 90-day sales vs listings (`services/quantity.py`). Ledger shows real profit by channel. Raffles get one "closes soon" push in their last 24 h (`raffles.closing_alert_at`). Weekly Claude channel review task (push summary) |
| (18 Dec late) | **Pre-order list + cashback in the profit.** `/raffles` has a "Pre-order now" table (radar items with `preorder_state == "open"`, best profit first) and a "pre-orders opening" line; one push per product when its pre-order opens (`raffles.preorder_alert_at`, tap opens the pre-order page). `calculate_uk_roi(cashback_pct=)`: the admin's "Default Cashback / Voucher %" (Settings) now comes off the cost in every new deal's profit, ROI, qualification and payout matrix; `deals.cashback_gbp` stores it and the card says "incl. £x cashback". Default is 0, so nothing changes until the user sets it |
| (18 Dec night) | **Free hourly deal feed, no AI** (`services/deal_feeds.py`, `/health` → `deal_feeds`). The VPS reads HotUKDeals' public RSS tag feeds once an hour (`DEAL_FEED_TAGS`, default lego, pokemon, nintendo-switch, ps5, playstation, xbox-series-x, funko-pop, dyson, ninja, apple-airpods, board-games; `DEAL_FEEDS_ENABLED`, `DEAL_FEED_INTERVAL_MINUTES`). Each new item becomes a monitor-style post (Title/URL/Price/Old Price/Retailer) from channel `hotukdeals-<tag>-deals` and goes through `ingest.handle_payload` (the forwarder route's logic, now callable in-process): no-margin filter, product memory, then the free eBay screen / normal budget rules. Honest User-Agent, one request per feed per hour; other deal sites tried (latestdeals) refuse datacenter requests, so they are not used. The user has no Claude credit beyond the plan: don't add more Claude scheduled tasks |
| (18 Dec late) | **Wider free feed.** The reader now takes HotUKDeals' site-wide `/rss/trending` first (`DEAL_FEED_TRENDING`, vote score stripped from titles) plus 33 product tags (see `config.py`). Other sources checked and **not usable, don't retry**: Reddit (robots.txt disallows everything, 429s), CamelCamelCamel UK and pricehistory (403), latestdeals (403), MoneySavingExpert (no feed), Eurogamer deals (stale, no prices), Brickset/Brick Fanatics (news, no prices). HotUKDeals tags that 404: toys, trading-cards, pokemon-cards, amazon, argos, costco, squishmallows, jellycat. The user said keep the Claude scheduled tasks on |
| (18 Dec late 2) | **Small postable items only** (user: "smaller easily postable items that have good roi", complained about office desks). `prefilter.is_bulky(title)` drops furniture, large appliances, air fryers, 40"+ TVs, garden/gym kit, bikes, prams, Christmas trees; toy/model versions (LEGO, Playmobil, Barbie…) are exempt. Applied at ingest (`ignored: bulky`, `/health` → `pipeline.ingest_bulky`), in the worker after analysis, in the Claude valuer's junk check, and in `sweep_feed` (flag bumped to `sweep_feed_v2.done`, hides bulky deals already on the feed). Feed tags shark, ninja, air-fryer, dewalt, makita removed (28 feeds + trending) |
| (18 Dec late 3) | **Dead Buy links** (user: "a lot of them are dead"). The existing `services/link_checker.py` was too slow and too cautious: it spent its 60-per-30-min batch on hidden deals and needed two strikes. Now: Passed deals are never checked and winners go first; a certain answer (404/410, or a Shopify shop's public `/products/<name>.js` saying sold out or >10% dearer than the deal price) hides at once; a deal whose shop blocks the check (Argos, LEGO, John Lewis, Boots, AO all do) is hidden once it is 2 days old; a page that merely loads (Amazon) is hidden at 5 days unless stock is confirmed. Hidden deals sit under the 'gone' filter and come back on a live result. Found by hand: all 4 character.com Pokémon 30th links were 404 | **Cause found:** character.com and other Shopify shops answer the VPS with HTTP 429 (rate limit). Checker now waits 4 s between requests to one shop, stops a shop for the run after a 429, never follows a 429 with a second request, and re-checks winners every 30 min. Confirmed 21:59 UTC: a single request to character.com / eclipsecards.com still gets 429, so it is an IP-level refusal. Leave it (no workarounds); the 2-day rule hides those deals. Earlier note: after two live runs the 4 character.com deals were still on the feed although the pages 404 from outside, so the VPS gets a different answer there. `/health` → `link_checker.by_shop` now shows each shop's latest answer from the VPS: read it after the next run (deals are re-checked every 2 h) and fix whatever character.com returns. First runs: feed 113 → 94 deals |
| (19 Dec) | **Dead links, part 2** (user: "hide the four dead character.com deals now improve everything add new features"). New `services/dead_links.py`: `retire(deal, detail, runtime)` moves a deal to the cheapest other shop on its Also-at list (profit, ROI, payout matrix recomputed at that price) or marks it gone. Used by the link checker on a definite dead result (`/health` → `link_checker.last_counts.moved_to_other_shop`; age-based hiding never switches shop), by a new admin/owner **⛔ Dead link** button on cards (`POST /deals/{id}/dead`), and by a one-off startup job `hide_reported_dead_once` (flag `reported_dead_v1.done`, `/health` → `reported_dead`) for the 4 character.com 30th Celebration URLs listed in `reprice.REPORTED_DEAD_URLS`. **Bug fixed:** product memory used to skip a same-shop restock of a winner whose link had died (as a 'repeat') or file other shops under the hidden card; a dead known deal now yields a new Restock deal. Cards now show post age (🕒 green under 6 h) and link trust: ✓ In stock (shop data confirmed within 6 h) or ⚠ Unverified link (the shop refused the check) |
| (19 Dec) | **Postage by parcel size** (user asked). `services/postage.py`: `parcel_size(title, price, category)` → large_letter (single booster packs, blind-bag minifigures, keyrings, pins, codes; £1.85, never above the user's rate) / small (= the user's Settings postage) / medium (UPCs, consoles, Dyson, LEGO £70+; at least £6.50) / large (LEGO £180+, UCS, vacuums; at least £9.99). `with_postage(runtime, …)` wraps the settings so `default_shipping_gbp` is the item's postage; used in research `analyze_extracted`, worker `apply_monitor_post`, Claude valuer, product memory (memory + radar), free screen, no-margin prefilter, raffle profit, realistic-price reprice, dead-link shop switch and the report's payout matrix. Bundles keep `bundle_parcel_rate`. One-off `reprice_postage_once` (flag `postage_by_size_v2.done`; v2 fixed games → large letter and Pokémon tins/decks/LEGO → parcels after a live check, `/health` → `postage_repriced`) re-works open deals. Cards show '📦 <size> · £x post'. Settings help text explains the bands. Rates are estimates, not live courier quotes |
| (20 Dec) | **Priority channel** (user, after the LEGO 76178 Daily Bugle win: Debenhams £104.99, sold £425, +£258, from `#⚡┇restock-oos-monitor` in 🧩LEGO INVESTING HUB): `PRIORITY_CHANNELS` env (comma list, emoji ignored, default `restock-oos-monitor`) makes a channel focus-grade: always watched, `is_proven` true, AI budget first. Only one channel has that name (the Amazon hub's is `restock-monitor`, not matched) |
| (20 Dec) | **🚫 Out of stock button** (user asked) next to ⛔ Dead link on cards (admin, or owner of a scan): `POST /deals/{id}/out-of-stock` → `dead_links.retire(..., status='sold')`: moves to an Also-at shop if one had it, else `link_status='sold'` (badge 'Sold out', off the feed, under 'Gone'; the link checker re-checks daily and restores it if it finds the page in stock) |
| (20 Dec) | **Upgrade roadmap, all 11 items** (user: long brief, then "do all of it"). **Phase 1 (20d6c4d):** (1) **Watchlist** `/watchlist` (`services/watchlist.py`, `routers/watchlist.py`, model `WatchItem`): keyword / set-or-model number / link + optional target price; `_check_watchlist` in `routers/ingest.py` runs before the channel filters, so a match alerts from ANY channel with no AI (second-hand, single cards, footwear, chatter still excluded); same watch + page alerts once per 12 h; "I bought it" writes a `LedgerEntry(source="watchlist")`. (2) **Alert tiers** `services/alert_tier.py`: pure function of the deal → HIGH PRIORITY (Restock/Hot list, or ≥£30 and ≥40% ROI plus a confidence reason: 3+ sold comps, 2+ shops, proven/priority channel, gem, price drop) / WATCHLIST (other qualified) / IGNORE; badge on cards (`data-tier`); Alerts page select `notify_min_tier` ("high" = HIGH only). (3) **Leaner alerts** `notifier.build_deal_alert`: headline + buy/RRP line + profit line + stock line, with Buy / eBay sold / Price history buttons (Keepa for Amazon ASINs, PriceSpy search otherwise); same text to FCM, ntfy, Telegram and a **Discord webhook** (`discord_webhook_ok` only posts to real discord.com webhook addresses). Telegram/Discord/Reddit keys are entered on Settings → Integrations (encrypted) or the VPS `.env`, never in chat. (4) **AI budget carry-forward** `ai_budget.carry_forward()` / `catch_up_today()`: `ai_carry_forward_share` (0.34) of what earlier days left unspent against an even pace is usable today from midnight, never more than the month's remainder; live it lifted today's allowance from about $0.30 to $0.65 and un-paused searches. (5) **Trending feed every 15 min** (`deal_feed_trending_minutes`), other feeds hourly. Also: **per-channel daily counts** (`ChannelDay`, kept 30 days; `/api/channels` → `posts_7d`, `queued_7d`, `deals_7d`, `left_out_7d` reasons) and **packaging cost** per sale (`AppSettings.packaging_gbp`, added to postage in `postage._SizedRuntime`). |
| (20 Dec) | **Phases 2 and 3.** (6) **Price history / error prices** `services/price_history.py` (`PricePoint`, keyed by product page): a price ≥30% (`price_drop_pct`) under the average of 2+ earlier prices for the same page is a "📉 drop": it skips the no-margin filter and the free-only route and counts as a tier confidence reason; ≥30% under the shop's was-price is a "🏷 clearance" (shown only). Stored on `Deal.price_signal`, shown on the card and in alerts. (7) **Shop watchers** `services/shop_watch.py`: Total Cards public `/products.json` (new / restock / 15% cheaper → normal pipeline as `shop-total-cards-*` channels) and Magic Madhouse sitemap last page (new pages → watchlist only, no prices in a sitemap); hourly, honest User-Agent; a 401/403/429 pauses that shop for 24 h and shows on `/health` → `shop_watch`. **Smyths now refuses automated readers (Incapsula page), so it is left out.** (8) **Source switches** `services/sources.py` (`SourceSwitch` table): Settings → Integrations → "Deal sources and alert channels" turns HotUKDeals feeds, trending, each shop watcher, Reddit, watchlist alerts, Telegram and Discord on/off at once. (9) **Reddit via the official API only** `services/reddit_feed.py`: app-only OAuth, `oauth.reddit.com/r/<sub>/new`, every 30 min, silent until the user adds their own `reddit_client_id` / `reddit_client_secret`; subreddits in `reddit_subreddits`. (10) **Real ROI by month** on `/ledger` (`monthly_real_roi`). |

Checks that confirmed it works:
- The hourly valuer imported 2 valued and 13 skipped, end to end.
- A single Gemini + Apify test on the VPS found 4 sold comps. Net £77, ROI 106%: qualified.
| (20 Dec late) | **Trims after the user's review of the roadmap.** (a) **AI budget carry-forward OFF** (`ai_carry_forward_share = 0.0`; the code stays, don't turn it back on unasked) and the default cap is **$6** (`ai_monthly_budget_usd`), kept as the hard guard. (b) **Lean pushes:** alerts carry only Buy and eBay-sold links; price history is our own page `/price-history?url=` linked from watchlist and ledger rows only when that page has 2+ stored prices (`price_points` template global). (c) **Second-source confidence:** `Deal.seen_in`; when product memory sees a known product posted by a different source (Discord vs HotUKDeals) it records it, and "also posted on X" is a tier confidence reason. (d) **Shop watchers gated:** Total Cards events go to the pipeline only for products product memory already knows (`ShopWatch(known=...)`); everything else is checked against the watchlist and dropped, so no raw catalogue diffs. (e) **Reddit parked** (`reddit_enabled = False`; user: "drop it for now"). (f) **Packaging in all four selling routes** (`FeeConfig.packaging_gbp` in `payouts.platform_fees`: eBay private, eBay business, Vinted, StockX), not double counted with sized postage. |
| (20 Dec late) | **Order-forwarding address bounces: DNS missing, not a code bug.** `/health` → `inbound_smtp_listening: true`, but `orders.kashjelly.vip` and `mx.kashjelly.vip` return NXDOMAIN. The user must add in Cloudflare: `A mx → 192.255.232.91` (DNS only) and `MX orders → mx.kashjelly.vip` priority 10 (README "forwarding" section). **21 Dec: the user added both records (verified), but `/health` → `inbound_mail.last_received_at` is still null after they forwarded again**, so mail is not reaching the app: either the opt-in `mail-relay` container is not running (needs `COMPOSE_PROFILES=mail` in the VPS `.env`) or the provider blocks port 25. Port 25 can't be tested from a Claude cloud session (blocked outbound). `/health` → `inbound_mail` shows accepted / unknown-address counts since restart and the last-received time. |
| (21 Dec) | **Panini box missed** (user: "how come you didn't tell me about the panini disney box"). `#panini-uk-scraper` had 2 posts in 7 days, both left out as `excluded_category`. Likely cause (post text not stored, so unproven): `stockx.com` was in `EXCLUDED_DOMAINS` and monitor posts carry a StockX quick link. Now StockX/GOAT (`RESALE_LOOKUP_DOMAINS`) only exclude a post with no other shop link. `/api/channels` → `last_left_out` (reason, title, time; in memory since restart) shows the latest post each channel had left out, so the next miss can be explained. If Panini posts are still left out, read that field first. **Channel review, 7 days:** `excluded_category` also hit the TCG channels hard (pokemon-aio-scraper 24 of 79 posts, smythstoys-instore 24 of 43, mtg-aio-scraper 19 of 38, one-piece-aio-scraper 10 of 39, shopify-restocks-online 11 of 19, 70-percent-off-deals 25), consistent with the StockX-link cause. Footwear stays out: with a resale link present, any footwear word or UK size (`_FOOTWEAR_WITH_RESALE_RE`) still excludes the post. **Next session: read `last_left_out` for those channels and confirm `excluded_category` has dropped; if not, the cause is something else.** The user asked whether sneakers resell well: we hold no profit data for them (footwear channels are unwatched by the user's rule); only checkout-log volumes (cybersole 470, panaio 239, nsb 88 posts in 7 days). |
| (21 Dec) | **One-week sneaker study** (user: "log the sneaker channels for a week", deciding whether to start sneaker reselling). `services/sneaker_log.py` + `SneakerMention`: counts product names from the two sneaker hub categories (monitors and checkout logs; not the Vinted shoe channels), with shop host and price; no people, no AI, no alerts, footwear still excluded from the feed. Stops itself after `sneaker_log_until` (2026-12-28). Read it at `GET /api/sneaker-log` (checkouts first). **Due on or after 28 Dec:** read the log, price the most-mentioned pairs against UK eBay sold listings by web search, and tell the user whether sneakers are worth it. First read (US prices): Jordan 11 Space Jam about break-even, Nike Mind 001 about $15–30 a pair; advice so far was not worth it. A one-off reminder (`trig_018SfMix5ap8ekbvyUfGA287`, 28 Dec 18:00 UK, asked for by the user) fires into the 21 Dec session to do this and to re-check the TCG/Panini `excluded_category` counts; as of 21 Dec 19:38 UTC none of those channels had posted since the fix, so it is still unconfirmed. |

## Tried and failed / dropped
- **eBay blocks datacenter IPs:** the VPS and cloud sessions get 403 "Error Page".
- **eBay blocks the home forwarder's automated requests too,** even at one an hour. The user's normal browser works.
- **curl_cffi browser impersonation:** run once with the user's permission; every request got a 403. Don't pursue it (it's evasion).
- **webscraper.io:** $50/month, ebay.com only, active listings only. Rejected.
- **Apify `memo23` actor:** $0.02 start fee per run. Rejected for caffein.dev.
- **eBay developer keys:** the user's application was rejected (18 Dec). The Browse API code stays, off. Don't suggest it again.
- **BrickLink:** the API registration page is dead, and the user said to forget it. The code stays, off.
- **Issue #4 PATCH from the scheduled task got a 403** until the repo was added to that task. Fixed.

## Current state (15 Dec)
- `main` = 8ab8614, live (no trading cards). On restart: 32 of 82 open deals hidden as cards, 34 pending card backlog leads dropped; channels watched went from 128 to 107.
- Channels (before the card change): 470 known, 128 watched, 342 skipped, 1 proven (`/health` → `channels`). Scorecard: Settings → Watched Discord channels (admin).
- Raffles: 13 open. The radar's first evening run (14 Dec) added the Pokémon 30th Celebration UPC (RRP £169.99, about £78 profit) and found no open non-shoe raffles.
- Apify token is in the VPS `.env`; `/health` → `apify.enabled: true`.
- Home eBay lookups were getting 403 and are paused or probing slowly.
- The VPS `.env` names an unrecognised Gemini research model (`gemini-4-neon`), which the app ignores in favour of the default. The user said that's fine.

## What's next
0. **After the 20 Dec upgrade:** check `/health` → `watchlist`, `price_history`, `shop_watch`, `reddit`, and `ai_budget.carry_forward_usd` (should be 0 since the late trim). Price drops need 2 earlier prices per page, so they start appearing after a few days of history.
   - **Channel question (20 Dec):** the user asked about Lorcana, the discount channels, nintendo / shop-disney / smythstoys / shopify-restocks / ps-direct-uk online. All are already always-watched. In the hours since restart they had posted nothing; over 30 days only amazon-uk-online (1 win), ps-direct-uk-online (2 wins of 5), argos-online and currys-online produced deals. Re-read `/api/channels` → `posts_7d` and `left_out_7d` after a few days to tell quiet channels from filtered ones.
   - **User is considering a second group (Paragon Network) and a second Discord account.** Not built. Options: one forwarder listening to two servers (same account), or a second forwarder copy with its own token in its own `.env` on the LXC. The token must never be sent in chat. Self-bot tokens risk a Discord ban.
   - Reddit, Telegram and Discord alerts stay off until the user adds keys on Settings → Integrations.
0. **Channel review (18 Dec):** 473 channels, 128 watched. The watch list is right: all 50 online-flip monitors, 15 in-store monitors, the discount and Amazon hubs, TCG scrapers and the LEGO hub. The volume we skip is the Vinted hub (second-hand), sneaker monitors, chat and bots. Winners so far are hyped sealed product at retail (Pokémon 30th UPC, Prismatic ETB); generic discount channels win about 1 in 30.
   - Watch `/health` → `pipeline.ingest_no_margin_at_rrp`, `product_memory` and `ai_budget.blocked_today` (should fall).
   - Re-read `/api/channels` after a few days to see which channels now win.
0. **Buy Now links (18 Dec, c2a3e88):** the feed audit after deploy showed 83 deals, with 0 Vinted and 0 eBay `/itm/` Buy links. Both valuer tasks (:58 and :28) now need a shop `buy_url` and never an eBay or Vinted listing.
   - Watch `/health` → `worker.no_buy_link`, which counts leads dropped because they only linked to a listing.
   - Next idea: a footwear-brand filter at ingest.
0. **Second valuer run (`trig_015zhjTYT9qTqqZFjQaWYUK6`, :28) works** now that the repo is attached (17 Dec 22:43). A manual run published 40 (2 valued), and the app imported it at 22:49.
   - Seen in that run: 8 footwear leads and "SOLD" tracker posts (lego-ebay-tracker) reached the backlog. Possible next filter: footwear brands at ingest, and tracker "SOLD" posts as junk.
0. **LEGO hunt repo access fixed (15 Dec 22:49).** A manual run at 22:50 published issue #5 (0 finds), and the app read it at 22:56. With 0 finds, `imported_at` stays empty, which is correct. The three 15 Dec runs checked about 5, 14 and more sets: none qualified (the closest was 76452 at £35.99, about £13 profit).
0. **LEGO hunt:** check `/health` → `backlog.lego_hunt.last_result` after each 10:41 run.
   - Expect a few deals a day under LEGO & Toys.
   - If it finds nothing for several days, tune the hunt task's prompt: the retailers it searches, or the profit bar.
1. ~~eBay developer account~~ (rejected, see "Tried and failed"). Old notes:
   - when approved, the user adds `EBAY_CLIENT_ID` and `EBAY_CLIENT_SECRET` to the VPS `.env` and restarts;
   - then check `/health` for browse being enabled and `free_screen.browse_*` counts;
   - optional: apply for Marketplace Insights (sold data).
2. **Apify:** watch `/health` → `apify.month_used` once Gemini's allowance is back. Expect about 8 lookups a day, staying under 1200 a month.
3. **Billing check:** compare Google AI Studio's Dec 13–14 cost with `/health` → `ai_budget`. If Google is more than 25% higher, raise `ai_search_usd` or the token rates in `vps-app/app/config.py`.
4. **Home eBay probe:** check whether `ebay_last_status` returns to 200 over time. If it does, lookups resume by themselves.

## Quick health check
```bash
curl -s https://deals.kashjelly.vip/health | python3 -m json.tool | less
```
Keys to check: `git_sha`, `ai_budget`, `ebay`, `apify`, `backlog`, `free_screen`, `discord`, `radar`, `watchlist`, `price_history`, `shop_watch`, `reddit`.
