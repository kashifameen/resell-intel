# UK Reselling & Retail Arbitrage Intelligence System

A production-ready, two-component retail arbitrage pipeline built for the UK market:

1. **`lxc-forwarder/`** — Strictly read-only Proxmox Ubuntu LXC daemon (`discord.py-self>=2.1.0` + `httpx`) that monitors a target Discord reselling server, extracts plain text and rich monitor embeds, and POSTs normalized JSON payloads to the VPS.
2. **`vps-app/`** — Dockerized FastAPI + asyncio + SQLite (SQLAlchemy WAL) + Jinja2/Tailwind/HTMX Deal Analyzer, Report Host, and Push Alerter behind Caddy with automatic HTTPS.

---

## Architecture Overview

- **Ingestion & 24h Deduplication (`POST /api/ingest`)**: Validates `X-API-Key`, filters ignored channels, non-product chatter, and excluded categories (event/show tickets, and ordinary shoes: see *Sneakers and streetwear*), canonicalizes product URLs, suppresses duplicates seen within 24 hours, and enqueues leads into a non-blocking `asyncio.Queue` worker pool.
- **Two-Tier UK Market Research & ROI Engine**:
  - **Extraction (`GEMINI_EXTRACTION_MODEL=gemini-3.5-flash-lite`)**: Extracts item title, brand, SKU/model, buy price (£), retailer, and buy URL, then prices from live eBay UK Completed & Sold listings; only when those can't price it does **research (`GEMINI_RESEARCH_MODEL=gemini-3.8-flash`)** use Google Search Grounding (`tools=[{"google_search": {}}]`) across eBay UK, Vinted UK, and UK retailers.
  - **Deterministic Server-Side ROI Math**: Deducts configurable platform selling fees (default `13%`) and tracked UK postage (default `£4.50`) to compute true Net Profit (£) and Net ROI (%).
  - **Qualification Gate**: Defaults to `Net ROI >= 25%` **AND** `Net Profit >= £15` (editable live at `/settings` without restarting containers).
  - **Deep report (research model, off by default: `REPORT_TIER2_ENABLED`)**: Triggered only on qualifying flips to synthesize the full Deal Report (Buy Action Card, ROI Breakdown, Why It's Worth More, Sales & Price History, and Risk & Liquidity Check).
- **100% Free Self-Hosted Push Alerts (`ntfy`)**: Posts directly to your VPS `ntfy` container (`http://ntfy:80/<NTFY_TOPIC>`, public `https://notify.kashjelly.vip/<NTFY_TOPIC>`) with clickable **Open Deal Report** and **Buy Now** buttons linking directly to `https://<APP_DOMAIN>/reports/<report_id>`. Optional free Telegram Bot API is also supported.
- **Passwordless 1-Tap Web Dashboard**: Opens directly without a login wall (optional password auth available via `DASHBOARD_AUTH_ENABLED=true`). Live filterable feed (`All`, `High ROI`, `Watching`, `Bought`, `Passed`) with one-click HTMX status updates, manual realized profit tracking, live `/settings`, and a one-click **Send Test Alert** button.

---

## Directory Structure

```text
resell-intel/
├── README.md
├── configure_all.py
├── lxc-forwarder/
│   ├── forwarder.py
│   ├── requirements.txt
│   ├── .env.example
│   └── discord-forwarder.service
└── vps-app/
    ├── Dockerfile
    ├── docker-compose.yml        # Standalone (includes Caddy on ports 80/443)
    ├── docker-compose.vps.yml    # Attaches to existing Caddy network (aio-vps_aio-net)
    ├── Caddyfile
    ├── requirements.txt          # what the app needs; requirements.lock has the exact versions (update_libraries.sh)
    ├── restore.sh                # puts an encrypted backup back in one command
    ├── .env.example
    ├── app/
    └── tests/
```

---

## Quick Start: Single-Command Interactive Config

Run `configure_all.py` once to enter your keys, auto-generate matching `INGEST_SECRET` and `SESSION_SECRET` values, write both `.env` files (`chmod 600`), and push them to your VPS and Proxmox LXC:

```bash
python3 /home/antigravity/resell-intel/configure_all.py --restart
```

Options:
- `--skip-push` — Write local `.env` files only.
- `--vps-host root@192.255.232.91` — Override SSH target for VPS (default: `vps`).
- `--pve-host pve --lxc-id 103` — Override Proxmox SSH host and LXC container ID.

---

## Step-by-Step Deployment

### 1. DNS A-Record Setup (Required for Caddy Automatic SSL)

At your DNS provider (e.g. Cloudflare, Namecheap, Porkbun), create an **A** record:
- **Type:** `A`
- **Name:** `deals` (for `deals.yourdomain.com`)
- **Value:** Your VPS public IPv4 (e.g. `192.255.232.91`)
- **Proxy status:** DNS Only (grey cloud) while Caddy provisions the Let's Encrypt certificate (or Full Strict if using Cloudflare proxy).

Verify propagation:
```bash
dig +short A deals.yourdomain.com
```

### 2. Deploy VPS Stack

#### Option A: Standalone VPS (No Existing Caddy on Ports 80/443)
```bash
cd /opt/resell-intel/vps-app
cp .env.example .env && chmod 600 .env
# Edit .env with your keys (or run configure_all.py)
docker compose up -d --build
docker compose logs -f vps-app caddy
```

#### Option B: Existing Caddy on RackNerd VPS (`aio-vps_aio-net`)
1. Start `vps-app` attached to the existing Caddy network (`mem_limit: 384m`):
   ```bash
   cd /opt/resell-intel/vps-app
   docker compose -f docker-compose.vps.yml up -d --build
   ```
2. Add the reverse-proxy block to `/opt/aio-vps/Caddyfile`:
   ```caddyfile
   deals.kashjelly.vip {
       encode zstd gzip
       request_body {
           max_size 12MB
       }
       reverse_proxy resell-intel-app:8000
   }
   ```
3. Reload Caddy cleanly:
   ```bash
   docker exec aio-vps-caddy-1 caddy reload --config /etc/caddy/Caddyfile
   ```

### 3. Deploy Proxmox Ubuntu LXC Forwarder

Inside your Ubuntu 24.04 LXC container:
```bash
apt-get update && apt-get install -y python3 python3-venv python3-pip
useradd --system --home /opt/discord-forwarder --shell /usr/sbin/nologin forwarder || true
mkdir -p /opt/discord-forwarder
# Copy forwarder.py, requirements.txt, .env.example, discord-forwarder.service to /opt/discord-forwarder
python3 -m venv /opt/discord-forwarder/.venv
/opt/discord-forwarder/.venv/bin/pip install --upgrade pip
/opt/discord-forwarder/.venv/bin/pip install -r /opt/discord-forwarder/requirements.txt
cp /opt/discord-forwarder/discord-forwarder.service /etc/systemd/system/discord-forwarder.service
chown -R forwarder:forwarder /opt/discord-forwarder
chmod 600 /opt/discord-forwarder/.env
systemctl daemon-reload
systemctl enable --now discord-forwarder
journalctl -u discord-forwarder -f
```

---

## Local Development & Automated Tests

```bash
cd vps-app
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock -r requirements-dev.txt
pytest tests -n 4 -q
```

---

## V2.2: Multi-User, Payout Matrix, HMRC Ledger, Order Sync & Shelf Scanner

### Upgrade checklist (before merging a pull request into `main`)
Nothing is pushed to `main` directly: work goes on a branch, and the owner merges its pull request. The VPS installs what `main` holds within minutes, so first add to its `vps-app/.env` (see `.env.example`):

| Variable | Purpose |
|---|---|
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | Primary admin, created on first V2 boot. All existing deals, statuses, realized profits, settings and FCM devices are moved onto this account (one-time, idempotent `schema_migrations` marker; no columns dropped). To recover access, change `ADMIN_PASSWORD` and restart; a password chosen in Settings stays until then. If blank, the legacy `DASHBOARD_PASSWORD` is used. |
| `OPEN_REGISTRATION` | `false` (the default when it is not set): only people with the invite code can sign up. `true`: anyone can. |
| `REGISTRATION_INVITE_CODE` | Required on `/register` when `OPEN_REGISTRATION=false` (blank = registration closed). |
| `MS_CLIENT_ID` / `MS_CLIENT_SECRET` / `MS_REDIRECT_URI` | Azure App Registration (personal + work accounts), Web redirect `https://deals.kashjelly.vip/auth/microsoft/callback`, delegated `Mail.Read`. Powers **Sign in with Microsoft** and Outlook/Hotmail/Live order sync (15-min Graph polling + "Sync Orders Now"). |
| `TOKEN_ENCRYPTION_KEY` | Fernet key for OAuth tokens at rest (falls back to an HKDF of `SESSION_SECRET`). |
| `INBOUND_EMAIL_SECRET` / `FORWARDING_EMAIL_DOMAIN` | Per-user `<token>@orders.kashjelly.vip` → `POST /api/inbound-email/{token}` with `X-Webhook-Secret`. Needs MX + email routing (e.g. Cloudflare Email Routing → Email Worker POSTing JSON `{message_id, from, subject, text, html}`). |

Login is now always required (the old passwordless mode is gone). The Android APK keeps its session for 30 days.

### Features
- **UK Net Payout Matrix** on every report: eBay Private (0% FVF + postage), eBay Business (12.8% + £0.30 + 0.35% + postage) and Vinted UK (0%/£0, at real Vinted prices when there are any). StockX is left out: it has no UK sold prices to work from (tested 23 Dec 2026). Fees are configurable per user in `/settings`. The **Cashback / Voucher %** box recalculates live over HTMX.
- **Saturation / Discord Dump Risk**: eBay UK active vs 90-day sold counts, with research-model Search Grounding fallback (off by default: `SATURATION_AI_FALLBACK`) when eBay blocks. Shows a badge: Low Competition / Moderate / High Dump Risk — Fast Flip Only.
- **Speed-to-Checkout bar** (sticky on mobile): Buy Now, Copy SKU/Model, eBay Sold/Active, Vinted UK and TopCashback deep links.
- **Best-exit push alerts**: FCM (non-collapsible) and ntfy include e.g. `Best on Vinted UK: +£28.50 / 63% ROI`. Alerts are routed per user, using each user's own ROI/profit gate, devices and ntfy topic.
- **HMRC ledger** `/ledger`: shows Capital Tied Up, Realized Net Profit, and UK tax-year gross sales against the Trading Allowance (£1,000 through 2026/27, £3,000 from 6 April 2027). `/ledger/export.csv` exports your own entries only.
- **Shelf Scanner** `/scan`: native camera in the APK (`@capacitor/camera`), with a `capture="environment"` file-input fallback on the web. It runs `POST /api/scan` and then redirects to the report.
- **Shop watchers**: 26 UK shops' own public product lists (LEGO, sealed cards, hobby boxes, collectibles, vinyl, games), read once an hour with an honest User-Agent. Free checks drop singles, used stock, accessories and poor margins before any eBay search is spent, and new shops are held to a few searches an hour. Each shop has its own switch and daily search count in `/settings`. Shops that refuse automated readers are left out.
- **Cross-shop price drops**: every price seen is stored under the product (LEGO set number, model number or name), so a listing 30% or more under the other shops, or under an RRP two shops agree on, is flagged even on a page never seen before. Listed on `/watchlist`.
- **Auto-watchlist**: High Priority deals that sell 10+ in 30 days, and strong finds from a weekly check of about 18 current releases, are watched at the price that still leaves your minimum profit. Marked "Auto", and gone after 30 days without a fresh win.
- **Price range and confidence**: every deal shows a careful, a market and a high price, and High / Medium / Low confidence with the reason. With too few eBay sales the other shops' prices stand in, clearly labelled and never High Priority.
- **Prep eBay Listing**: a title within 80 characters, a description, three prices with the profit at each, the Simple Delivery band and copy buttons.
- **Holdings** `/holdings`: what your unsold stock is worth after fees, a target price or ROI for each line, a chart, and one alert when a target is reached.
- **Gift cards and cashback**: a table in `/settings`; cards, reports and alerts show raw and stacked profit side by side. High Priority goes by raw profit unless you switch that on.
- **Straight to checkout**: for a Shopify shop whose exact variant is known, cards and alerts carry a cart link with one in the basket, beside the normal link. A product with several variants keeps the normal link only. The app never opens cart links itself.
- **Voucher codes**: the code a post asks for is on the card and in the alert, with a button that copies it.
- **Limited vinyl**: numbered and limited pressings at Bad World and Blood Records, read at most once an hour from what their `robots.txt` leaves open. Open editions are left out; no searches are spent.
- **Retiring LEGO**: LEGO.com's own "last chance to buy" list is read once a week, and each set goes on the watchlist at 30% under its UK retail price (`RETIRING_LEGO_*`).
- **Retailers' affiliate feeds** (off by default): official Awin product files (CSV or JSON, also gzipped) go through the same price-drop detector, free checks and search budget as the shop watchers. Switch on `AFFILIATE_FEEDS_ENABLED` and paste the addresses in Settings → Integrations.
- **Invite-only drops**: Amazon UK invitations and the like are treated as launch draws: free to ask for, listed on `/raffles`, never dropped for having no price or profit yet.
- **Order e-mails**: quantities and prices are checked with the receipt's own totals; vouchers and delivery count towards what a unit cost; copies of an order, and purchases already logged by hand, are not added twice.
- **Tax accounts**: first in, first out, part sales with undo, other costs and mileage, and a CSV and PDF for an accountant by tax year or month. Estimates, not tax advice.
- **Analytics** (admin): wins per 100 searches by channel, when profitable drops land, and a "What if" that replays the stored deals under other rules.
- **Phone app from the browser**: install the site from the browser's menu. Swipe right to log a purchase, left to dismiss.
- **Encrypted nightly backups**: `./restore.sh` in `vps-app/` puts one back (see `HANDOFF.md` for the set-up).
- **Whole-word channel exclusions**: `#boots-deals` (Boots the retailer) is no longer dropped by a `boots` substring. The default list now uses `football-boots`. If your live `/settings` list still contains `boots`, consider replacing it.

### Android APK v2.2.0 (versionCode 3)
Build on the machine that holds `android-app/release-keystore.jks` + `android/keystore.properties`. This keeps the same signature, so v2.1.0 upgrades in place. Requires Node ≥ 24, JDK 21 and the Android SDK:

```bash
./android-app/build_apk.sh   # npm install, cap sync, assembleRelease, apksigner verify, copies to releases/
```

### Order emails: forwarding inbox (any provider, no OAuth app)
Microsoft and Google only give mailbox access to a website registered with them; the client ID/secret identify the site, not the user. Gmail's read scope also needs Google's paid security audit before a public site may use it. Every user therefore gets a personal address, `<token>@orders.kashjelly.vip`, and sets a Gmail filter or Outlook/iCloud rule to forward receipts to it. The app runs its own SMTP receiver (aiosmtpd, port 2525 inside the container). It accepts mail only for existing users' addresses (never an open relay), caps messages at 2 MB, and imports receipts into the ledger. Gmail's "confirm forwarding" code is shown on the user's Settings page.

Turn it on (one time):
1. In `vps-app/.env`, add `COMPOSE_PROFILES=mail`. The next auto-update starts `mail-relay`, which publishes host port 25 to the receiver.
2. DNS: `A mx.kashjelly.vip → 192.255.232.91` (DNS-only; Cloudflare's proxy can't carry SMTP) and `MX orders.kashjelly.vip → mx.kashjelly.vip`, priority 10.
3. `/health` shows `inbound_smtp_listening: true`. Test it by sending an order email to your own address from Settings.

`POST /api/inbound-email/{token}` (with `X-Webhook-Secret`) still works for an external router such as a Cloudflare Email Worker.

### Integrations page (admin)
Settings → **Integrations** (`/settings/integrations`): set the Gemini API key, Microsoft client ID/secret/redirect URI, and the inbound webhook secret from the browser. Values are Fernet-encrypted in SQLite (keyed by `TOKEN_ENCRYPTION_KEY`, or derived from `SESSION_SECRET`). They override `.env`, apply immediately with no restart, and are never shown again after saving. Optional one-click Outlook sync: register a free app at entra.microsoft.com (personal + work accounts, Web redirect `https://deals.kashjelly.vip/auth/microsoft/callback`, delegated `Mail.Read offline_access openid profile email`) and paste its ID and secret there.

### Discord forwarder: live, catches up, reports in
The forwarder doesn't poll: it holds a live Discord connection and forwards each post the moment it appears.
- **Catch-up:** it remembers the last forwarded message per channel (`state.json`). After a restart or reconnect it reads back up to 50 missed messages per channel (skipping anything over 6 h old). The VPS's 24 h dedup drops repeats.
- **Edits:** when a monitor edits a post within 15 min to add a photo, link or £ price, the edit is forwarded too.
- **Heartbeat:** every 60 s it reports to `/api/forwarder/heartbeat`. `/health` → `discord` and Settings → App Version show connected/offline, messages received in the last hour and the latest one. If heartbeats stop for 15 min the admin gets a push (ntfy + Android), and another when it's back.
- The forwarder runs on the Proxmox LXC and checks `main` every 5 minutes. It is updated and restarted only when `lxc-forwarder/forwarder.py` or its `requirements.txt` changed, and only if the new file loads; a merge that changes the app alone leaves it running. A change copied in by hand is replaced by `main`'s version at the next check, unless you pause `discord-forwarder-updater.timer`. To copy one in and restart:
  `pct push <ctid> lxc-forwarder/forwarder.py /opt/discord-forwarder/forwarder.py && pct exec <ctid> -- systemctl restart discord-forwarder`

Both models use `GEMINI_API_KEY` (Google AI Studio). The old `GEMINI_MODEL` / `GEMINI_REPORT_MODEL` names still work as fallbacks; `gemini-4-neon` is refused and the default used.

### Gemini cost control (target: under $10 a month)
**Since 29 Dec 2026 the AI makes no web searches** (`AI_WEB_SEARCH_ENABLED`, off). It reads Scan photos, order e-mails and draw posts, for pennies a month; what a thing sells for comes from eBay's sales alone, and where there are none the app says so. The rules on searches below hold when it is switched on again.

Tokens are cheap. **Google Search grounding is billed per search** and was the whole bill. Now:
- **Free pre-filter:** posts with no buy price anywhere (no `£`, `GBP`, `Price: 12.50`, `12.99`, `% off`) never reach Gemini (`/health` → `pipeline.ingest_no_price`). Photo posts with deal wording still go through, since the price can be on the sticker.
- **eBay first:** when at least `SKIP_SEARCH_MIN_COMPS` (2) eBay UK sold listings match the photo, the price is their median and **no search is made**. Search is only used when eBay can't price the item.
- **Extras off by default:** the second "deep report" search on qualifying deals (`REPORT_TIER2_ENABLED`) and the search-based saturation fallback (`SATURATION_AI_FALLBACK`). Bundles use the cheap model and skip the search when every item already has eBay sales. 2 photos per listing (`VISION_MAX_IMAGES`).
- **Hard cap:** every Gemini call is costed from its reported token counts plus `AI_SEARCH_USD` per search, and stored per day. `AI_MONTHLY_BUDGET_USD` (10) is spread over the month and released hour by hour, so deals keep arriving all day (unused money rolls forward). Search fees may use at most half of the day's allowance (`AI_SEARCH_BUDGET_SHARE`), so cheap eBay-priced analyses always have room; all AI calls stop at 100% until the next hour's allowance. The admin gets one push a day when that happens. `/health` → `ai_budget` and Settings show spend, projection, calls and searches. Rates (`AI_INPUT_USD_PER_M`, `AI_OUTPUT_USD_PER_M`, `AI_SEARCH_USD`) are configurable; the AI Studio Spend page is the exact figure.
- **Channel list:** Settings shows posts, analysed and deals per Discord channel since the last restart, and a ready-made `WATCH_CHANNEL_IDS` value for the channels that produce deals.
- **Only money-making channels are analysed** (`CHANNEL_AUTO_SELECT`, on). The forwarder sends its channel list with categories on start-up and every 6 h (`/api/forwarder/channels`). A channel is watched when its name or category says flips, releases, restocks, deals, price errors, TCG, LEGO, sneakers, clothing brands, UK retailers or tech. It is skipped when it mentions tickets, chat, rules/info, giveaways, betting/crypto or a non-UK region, or has no deal signal at all. Channels that have produced qualifying deals in the last 30 days stay in. Settings → Watched Discord channels lists every channel by category with the reason, and **Watch / Skip / Auto** buttons to override. Skipped posts show in `/health` as `pipeline.ingest_not_watched`.
- **Only big wins count (£30+).** The shared feed's profit bar default is now £30 (the old £15 is lifted once on deploy; change it in Settings). Per channel over 14 days: a deal over the bar makes the channel *proven* (always watched, gets the AI budget first). A channel with 40 analysed deals and none over the bar loses its AI time but is **watched for free**: each post's price and title are read with text rules, eBay UK sold listings are fetched (free, via home), and only if selling at their median would clear the bar does it go to the AI. Posts held back by the budget rule below get the same free check. Up to `FREE_SCREEN_PER_HOUR` (60) a hour; `/health` → `free_screen` shows escalations. An AI-confirmed £30+ deal makes the channel proven again. When over 60% of the hour's released allowance is spent (`UNPROVEN_BUDGET_SHARE`), only proven channels go straight to the AI; the rest get the free check (`pipeline.ingest_free_screen_budget_kept_for_proven`). If 2+ eBay sales exist and even the dearest can't clear the bar, the deal is priced from eBay with no further AI calls.
- **Budget default $10/month:** the full Pro credit. The tracker is an estimate, so check the AI Studio Spend page early in the month.
- **Same item, analysed once:** besides the product URL, each post gets a content fingerprint: title, model numbers and price with URLs, mentions, timestamps, "x mins ago" and stock/size/footer lines stripped. Every product URL in the post is also keyed. A reply, re-ping or cross-post of the same deal within 24 h matches any of these and is skipped. A new price is a new deal.

### 👟 Sneakers and streetwear (28 Dec 2026)
The sneaker and streetwear channels are read like any other. Of 3,538 releases looked at, 59.5% last sold below the shop's price, so `app/services/streetwear.py` decides post by post whether one is worth a price check: a collaboration or a label whose goods sell above the shop's price, a model many people look for, a scarce colour of the Nike Mind 001, one of the old Jordan colours, a deep enough cut on a name that keeps its price, or 12 orders within two days in the group's checkout logs (`app/services/demand.py`, `/api/wear-orders`). Everything else is left out as `ordinary_shoes` or `clothes_in_weak_channel` (`/api/blocked`). Paid searches: 3 an hour and 7 a day for each of the two (`LANE_SEARCH_CAPS` with `sneakers:` / `streetwear:` changes that), inside the shared cap of the lanes. A drop that eBay cannot price yet goes on `/drops`; a collaboration is also told, once per collection and three a day at most. Second-hand pairs stay out, and so does footwear in auctions.

### 💎 Gems (no extra AI cost)
A gem is a shared-feed deal that is qualified (clears the £30 bar and ROI gate), priced from eBay sales you can open (price basis *verified*, not an AI estimate) and not in a saturated market. Gems get a 💎 badge, their own **💎 Gems** feed tab (guests too) and a 💎 alert even when that category is muted. Existing deals are tagged once on deploy (`schema_migrations` → `gems_v1`).

### 🎟️ Raffles and ballots
Shop raffles, ballots and launch draws are picked up from watched channels before the no-price filter (tickets and ordinary shoes stay excluded; Discord giveaways are ignored). Each raffle is a **new release, so no sold prices exist and none are looked up**. Instead:
1. `GEMINI_EXTRACTION_MODEL` reads title, retailer, retail price, close time and entry link.
2. Free hint: eBay UK *Buy It Now asking prices* (pre-orders / in-hand), shown as asking prices, never as sales.
3. Only with `AI_WEB_SEARCH_ENABLED=true`: one grounded `GEMINI_RESEARCH_MODEL` call per raffle estimates a resale range and hype from pre-order asks, sell-out speed and how the brand's past releases resold.

Without that search (the default) a draw eBay has no sales for shows "profit unknown"; only an invitation to buy something hyped is told as such, a shop's draw waits on the page. Est. profit uses the low end of the range after fees and postage. When search is paused for budget the raffle shows as "valued later" and is researched when allowance is released (every 15 min). `/raffles` lists open raffles by est. profit with a close countdown and entry button; raffles past their close time or older than 7 days are hidden. Users whose profit bar is met get a "🎟️ Raffle: … closes 18:00, ~£45 profit" push. `/health` → `raffles`.

### 💷 eBay prices, as cheaply as possible

- **Sold prices** come from eBay UK's sold search, fetched through your home connection (gently: at most one a minute, 20 an hour) and **cached for 24 h**, so an item posted in 20 channels costs one lookup.
- Leads under £10 (`FREE_SCREEN_MIN_BUY_GBP`) aren't looked up at all.
- **Real sold prices when home is refused: Apify** (`caffein.dev/ebay-sold-listings`), kept inside Apify's **free plan** ($5/month = 1,250 results at $4/1,000). Used only for leads the AI has accepted as real priced products costing ≥ £15 (`APIFY_MIN_BUY_GBP`), 5 sales per check (~8 checks a day), cached 24 h. The month's allowance (`APIFY_MONTHLY_RESULTS`=1200) is spread over the days left and released hourly, so it can't run out early. Set up: free account at apify.com → Settings → API & Integrations → copy the token into the VPS `.env` as `APIFY_TOKEN=...`, restart. `/health` → `apify` shows usage.
- **Fallback: eBay's official Browse API** (free). Once your eBay developer account is approved, create a Production keyset at developer.ebay.com and add these to the VPS `.env`, then restart:
  ```
  EBAY_CLIENT_ID=your-app-id
  EBAY_CLIENT_SECRET=your-cert-id
  ```
  When sold results can't be read, the free screen then uses the lower quartile of current UK Buy It Now asking prices as a cautious resale price (shown as asks, never as sales). `/health` → `free_screen.browse_api` says whether it's on.

- **Single trading cards are not tracked** (dropped at ingest as `single_card`: card numbers, grades, slabs, singles). Sealed Pokémon/TCG (ETBs, booster boxes, collections) is. The TCGdex code below stays, off.
- **Pokémon singles: TCGdex** (free, no key, off by default). A post with a card number and set size ("125/197") is matched to the exact card; its Cardmarket 30-day average (€, converted at `EUR_TO_GBP`=0.86) prices it when eBay can't. Graded cards (PSA/BGS/CGC) are skipped. `TCGDEX_ENABLED=false` turns it off.
- **LEGO: BrickLink sold prices** (free, last 6 months, UK sales first, then Europe). Set up once:
  1. Log in at bricklink.com → My BrickLink → Account → API (bricklink.com/v2/api/register_consumer.page).
  2. Register a consumer and add the **VPS's IP address** as an allowed IP (BrickLink refuses other IPs).
  3. Add the four values to the VPS `.env` and restart:
     ```
     BRICKLINK_CONSUMER_KEY=...
     BRICKLINK_CONSUMER_SECRET=...
     BRICKLINK_TOKEN=...
     BRICKLINK_TOKEN_SECRET=...
     ```
  `/health` → `free_screen.bricklink` / `free_screen.tcgdex` show what's on; `priced_from_*` counts what each source priced.
- Order used: eBay sold results → BrickLink / TCGdex → eBay Browse asks → (AI paused) Claude researches it unscreened.

### 🧱 Sealed LEGO only + daily Claude LEGO hunt
- LEGO is **sealed only**. Posts saying used, opened, loose, built, no box or job lot are dropped at ingest, before any AI. If the AI reads a LEGO item as used, it isn't stored either.
- LEGO resale is priced on eBay UK **New** sold listings only (`LH_ItemCondition=1000`). Report links use the same filter.
- A scheduled Claude task runs every day at 10:41 UK. It searches public UK retailer pages for sealed LEGO priced well below eBay new sold, and writes `{"finds": [...]}` to GitHub issue #5 (`LEGO_HUNT_FEED_ISSUE`, 0 turns it off).
  - The app polls the issue and turns each find into a normal deal, with the same profit maths and alerts.
  - The same retailer link at the same price is ignored for 7 days.
  - Status is on `/health` → `backlog.lego_hunt`.
- Vinted isn't searched: it blocks automated tools, and this project doesn't work around bot protection.

### 🤖 Claude backup while Gemini is paused

When the day's Gemini allowance is used up, leads are no longer simply dropped:

1. Each lead the workers can't analyse gets the free eBay screen (buy price from the post vs the median of eBay UK sold prices).
2. Ones that would clear the profit bar wait in a backlog (`backlog_leads`, max 200, best kept, expire after 24 h).
3. A Claude scheduled task runs hourly. It reads `GET /api/backlog` and stops at once if Gemini isn't paused or nothing is waiting. Otherwise it researches sold prices for the top leads and writes JSON valuations into the body of GitHub issue #4.
4. The app polls that issue every 5 minutes and turns each valuation into a normal deal: same ROI, payout matrix and alerts, labelled "Claude".

Valuation JSON (in a fenced `json` block): `{"valuations": [{"id": 12, "title": "...", "avg_sold_price_gbp": 125, "comps": [{"price_gbp": 120, "title": "...", "url": "https://www.ebay.co.uk/itm/...", "sold_date": "10 Dec"}], "notes": "...", "risks": "...", "velocity": "...", "category": "tcg"}]}`, or `{"id": 13, "verdict": "skip", "notes": "why"}`.
`/health` → `backlog` shows pending/valued counts and the feed state. Turn it off with `BACKLOG_ENABLED=false`.

### 🔭 Release Radar (opportunities outside the Discord groups)
**Default: daily Claude research import (no Gemini spend).** A scheduled Claude Code task researches the web once a day for UK card and collectible releases due in the next 90 days (Pokémon incl. Pokémon Center exclusives, One Piece, Lorcana, MTG, strongly hyped LEGO), when UK pre-orders open, and open UK raffles/ballots, then POSTs them to `POST /api/radar/import` with header `X-API-Key: <INGEST_SECRET>` (the same key the forwarder uses). Body: `{"origin": "...", "sources": [{"title","url"}], "releases": [...]}`; each release has `title, product_type, game, release_date (YYYY-MM-DD), retailer, buy_url, preorders_open, rrp_gbp, est_resale_low_gbp, est_resale_high_gbp, hype, reasons[]`; an open raffle adds `"kind": "raffle"`, `entry_url` and `closes_at` (ISO date-time, UK time if no offset). Releases land under **🔭 Upcoming hype releases**, raffles in the raffles list ("found on the web"). Both are de-duplicated across runs, get the free eBay UK asking-price check, the **Enter / Maybe / Skip** verdict worked out from the profit maths with reasons, and the usual push when profit clears your bar. Past dates and non-http(s) links are dropped.

**Drops at a set time** go in the same JSON as `"drops"`; they show under **Coming drops** and give a phone message when first heard of (or the evening before, if that is more than three weeks ahead) and 15 minutes before they open (`services/drop_calendar.py`):

```json
{"drops": [{"lane": "warhammer", "kind": "book", "title": "Fire Caste", "edition": "Special Edition",
            "opens": "2027-01-13T15:00", "price_gbp": 45, "url": "", "limited_words": "while stocks last"}]}
```

- `lane`: `warhammer`, `book`, `popmart`, `jellycat`, `vinyl`, `game`, `fragrance`, `beauty_tech`, `diecast`, `doll` or `collectible`. `kind`: `book`, `box`, ... in plain words.
- `opens`: UK time, or the day alone when the hour is not known. Today to 120 days ahead. `url`: the shop's own page, or `""`.
- Optional: `shop`, `time_stated` (`false` for a guessed hour), `run_size`, `per_customer`, `members_only`. `null` for what is not known.
- Only limited, special, signed or numbered things at a shop the app knows give a message, the rest is only listed. Of Warhammer only special-edition Black Library books do; army sets and battleforces are listed, everything else is left out.
- The same drop needs the same title every day. What does not fit is left out and counted in `/health` → `drop_calendar`.

**Key-free feed (what the daily run uses):** instead of calling the endpoint, the run can write the same JSON into a ```json block in GitHub issue #3 (`RADAR_FEED_REPO` / `RADAR_FEED_ISSUE`). Only repo collaborators can edit an issue's text. The app polls it every 5 minutes (`RADAR_FEED_POLL_SECONDS`) with an ETag, so an unchanged check is a free 304. It imports whenever the issue's `updated_at` changes, so picks land within about 5 minutes of the run. `RADAR_FEED_ISSUE=0` turns the feed off. `/health` → `radar.feed`.

**Optional built-in Gemini radar** (`RADAR_ENABLED=true`): once a week (`RADAR_INTERVAL_HOURS`, 168) one grounded `GEMINI_RESEARCH_MODEL` search (~$0.05) does the same research inside the app. Its cost is measured and runs are spaced out to stay under 15% of the month's AI budget (`RADAR_BUDGET_SHARE`). The admin gets a **Run radar now** button. Either way these are unreleased, so **no sold prices are used**. Runs and imports are recorded in `radar_runs`. `/health` → `radar` (`mode`: `import` or `gemini`).

### Monthly AI caps
`AI_MONTHLY_BUDGET_USD` (10) is the normal monthly cap. `AI_BUDGET_MONTH_OVERRIDES` replaces it for listed months, e.g. `2026-12=6` (the default): December 2026 runs on about £6 of prepaid credit, so it is capped at $6 with headroom.

### eBay results must match the listing photo
A vague search ("coat") returns trench coats and double-breasted overcoats that look nothing like the item. Two fixes:
- **Tighter searches.** The extraction prompt builds the eBay query from the photo: brand + exact style (puffer, parka, harrington...) + colour + material, plus up to 3 `-exclusions` for styles it gets confused with (e.g. `-trench -overcoat -blazer`). The query is saved on the deal, so the report's eBay links run the same search, and the report shows it.
- **Visual check.** Each eBay sold result's thumbnail is compared with the listing photo by the vision model. Results that aren't the same product (different brand, style, colour; lots vs single items) are dropped before the price is worked out, and the report says how many were left out. With no photo it judges from titles. If the check fails, nothing is dropped. Report rows show each sale's thumbnail.

### eBay sold searches run from the Proxmox LXC (home connection)
**Off since 24 Dec 2026.** eBay's robots.txt closes its search pages (`/sch/`) to every robot, and the app now gives its own name instead of a browser's, so it leaves them alone: sold prices come from CompsAPI and Apify. `EBAY_PAGE_READS=true` in the VPS `.env` turns the reading back on. How it works then:

eBay blocks or empties searches from the VPS's datacenter IP, which left every price as an AI estimate. The forwarder long-polls `/api/forwarder/jobs` (outbound only, same API key), fetches the eBay sold/count pages from home and posts the HTML back gzip-compressed. The VPS parses it.
- Only `https://www.ebay.co.uk` URLs are ever handed out or fetched; both ends enforce it.
- Home IP protection: one eBay request a minute at most, `EBAY_FETCH_PER_HOUR` (20) an hour. If eBay shows a captcha or refuses (403/429), it switches to a slow probe: one try after 1 h, then 6 h, then every 24 h, back to normal as soon as a page comes through. The VPS doesn't try eBay directly (eBay refuses datacenter IPs); `EBAY_DIRECT_FALLBACK=true` turns that back on. Turn it off with `EBAY_VIA_HOME=false` in the LXC `.env`.
- If the LXC isn't polling, or a home fetch fails or times out (15 s), the VPS falls back to fetching directly.
- `/health` → `ebay` and Settings show how many searches went via home vs direct in the last hour, and how many were blocked. Settings also has **Re-run research on AI-estimated deals** (last 7 days, up to 30) so existing deals can pick up real sales.

### Re-run research
Report pages have a **↻ Re-run research** button (admin, or the owner of a private scan). It runs today's pipeline again (photo identification, bundle split, comps) and updates the deal in place. Watching/Bought state, the ledger and link-check status stay attached.

### Items identified from the listing photo; bundles priced per item
Sold-price research no longer relies on the listing title alone. The Discord message's photos (embed image, thumbnail, image attachments; or the Vinted/eBay page's own photo if Discord had none) go to the vision model with the text. It reads box art, LEGO set numbers, card names and collector numbers, model numbers and brand tags, and builds the eBay search from those.
- If the photo shows several items (a "bundle", job lot or "x3"), each item gets its own eBay UK sold search. An item's price is the **median of real eBay UK sales** when at least 2 are found (green), otherwise an AI web-search estimate (amber).
- The resale value is the sum of the items, and ROI is measured against the single bundle price, with postage counted once per distinct item (`CARD_POSTAGE_GBP`, default £1.20 large letter, for trading cards; your default postage otherwise).
- Cards show a "📦 Bundle · N items" chip with each item's price. The report has a **Bundle breakdown** table (qty, each, subtotal, where the price came from, an eBay-sold link per item) and the combined "sold separately" total.
- Photos are only downloaded from public https hosts (no private/internal addresses), up to `VISION_MAX_IMAGES` per lead and 6 MB each. Turn it off with `VISION_ENABLED=false`.

### Sold / expired buy links are hidden automatically
Every `LINK_CHECK_MINUTES` (default 30) the app opens up to `LINK_CHECK_BATCH` deal buy links from the last `LINK_CHECK_MAX_AGE_DAYS` days, one request at a time per site with a short gap. A link is marked **expired** on a 404/410 or a redirect to the homepage or a search page, or when eBay says the listing ended. It is marked **sold** when Vinted shows the item as sold, Amazon shows "Currently unavailable", or the page's schema.org availability says OutOfStock/SoldOut.
- A deal leaves the feed (and the counts) only after **2 dead results in a row**, at least 20 minutes apart. Bot walls, 403/429/5xx and timeouts count as *unknown* and never hide anything.
- Nothing is deleted: your Bought / Watching / Passed tabs and the ledger still show the deal, with a "Sold out" or "Listing ended" badge. Out-of-stock deals are re-checked daily and come back if they restock.
- Admins get a **Sold / expired** feed tab to audit what was hidden, and a **Check buy links now** button under Settings → App Version. `/health` reports `link_checker.last_run_at` and the last counts.
- Some retailers block datacenter IPs. Their links stay "unknown" (and visible); after 3 blocked tries the card shows a "Link check blocked" note.

### Public browsing and sign-up
Anyone can open the live feed and `/reports/<id>` without an account. Guests see only the shared Discord feed (never other people's scans) and can try the cashback calculator. Nothing they do is saved. Watch/Bought/Pass, the ledger, `/scan`, alerts and settings send them to **Sign up**, and they return to the page they were on afterwards. Sign-up needs `REGISTRATION_INVITE_CODE` (none set = closed) and has a hidden honeypot field to catch bots. `OPEN_REGISTRATION=true` lets anyone in without a code. `/health` reports `gemini_configured` (true/false only), so you can confirm the Gemini key is loaded without exposing it.

### Signed APK via GitHub Actions
`.github/workflows/android-release.yml` builds and signs the APK on GitHub's runners whenever a merge into `main` touches `android-app/`, on manual **Run workflow**, and on `v*` tags. A tag push also attaches the APK to a GitHub Release. Add these repository secrets once (Settings → Secrets and variables → Actions), running the commands from the machine that holds the release keystore:

```bash
gh secret set ANDROID_KEYSTORE_BASE64 --repo kashifameen/resell-intel < <(base64 -w0 android-app/release-keystore.jks)
```
```bash
gh secret set ANDROID_KEYSTORE_PASSWORD --repo kashifameen/resell-intel
```
```bash
gh secret set ANDROID_KEY_ALIAS --repo kashifameen/resell-intel --body resellintel
```
```bash
gh secret set ANDROID_KEY_PASSWORD --repo kashifameen/resell-intel
```
```bash
gh secret set GOOGLE_SERVICES_JSON_BASE64 --repo kashifameen/resell-intel < <(base64 -w0 android-app/android/app/google-services.json)
```

**Key rotation (Dec 2026):** the original v2.1.0 keystore was lost, so v2.2.0 onwards is signed with a new key. Every phone has to uninstall v2.1.0 once before installing v2.2.0, because Android rejects an update signed with a different key. The app's push token re-registers on first launch. Back up the new `release-keystore.jks` and its passwords offline: losing them again means another uninstall for everyone.

**Push notifications:** get `google-services.json` from the Firebase console (Project settings → Your apps → Android app `com.resellintel.app` → download). Without `GOOGLE_SERVICES_JSON_BASE64`, the workflow still builds the APK but warns that FCM push is disabled.

Optional: set `ANDROID_CERT_SHA256` to the signer digest printed by `apksigner verify --print-certs` on your current v2.1.0 APK. The workflow then refuses to publish an APK signed with any other key. The job fails early if any signing secret is missing, so it never falls back to a freshly generated keystore.
