CREATE TABLE ai_usage_days (
	day VARCHAR(10) NOT NULL, 
	calls INTEGER NOT NULL, 
	searches INTEGER NOT NULL, 
	input_tokens INTEGER NOT NULL, 
	output_tokens INTEGER NOT NULL, 
	cost_usd FLOAT NOT NULL, 
	blocked INTEGER NOT NULL, 
	PRIMARY KEY (day)
);

CREATE TABLE app_settings (
	id INTEGER NOT NULL, 
	user_id INTEGER, 
	min_roi_pct FLOAT NOT NULL, 
	min_net_profit_gbp FLOAT NOT NULL, 
	platform_fee_pct FLOAT NOT NULL, 
	default_shipping_gbp FLOAT NOT NULL, 
	ignored_channels TEXT NOT NULL, 
	notify_high_roi BOOLEAN NOT NULL, 
	notify_categories TEXT NOT NULL, 
	ntfy_topic VARCHAR(160) NOT NULL, 
	ebay_business_fee_pct FLOAT NOT NULL, 
	ebay_business_order_fee_gbp FLOAT NOT NULL, 
	ebay_regulatory_fee_pct FLOAT NOT NULL, 
	stockx_fee_pct FLOAT NOT NULL, 
	stockx_processing_pct FLOAT NOT NULL, 
	stockx_shipping_gbp FLOAT NOT NULL, 
	default_cashback_pct FLOAT NOT NULL, 
	notify_min_tier VARCHAR(16) NOT NULL, 
	packaging_gbp FLOAT NOT NULL, 
	min_roi_box_pct FLOAT NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	UNIQUE (user_id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE backlog_leads (
	id INTEGER NOT NULL, 
	dedup_hash VARCHAR(64) NOT NULL, 
	guild_name VARCHAR(160) NOT NULL, 
	channel_name VARCHAR(160) NOT NULL, 
	channel_id VARCHAR(64) NOT NULL, 
	raw_text TEXT NOT NULL, 
	buy_url TEXT NOT NULL, 
	image_url TEXT NOT NULL, 
	search_query VARCHAR(200) NOT NULL, 
	buy_price_gbp FLOAT, 
	est_profit_gbp FLOAT, 
	status VARCHAR(16) NOT NULL, 
	deal_id VARCHAR(64) NOT NULL, 
	note TEXT NOT NULL, 
	posted_at DATETIME, 
	created_at DATETIME NOT NULL, 
	resolved_at DATETIME, 
	PRIMARY KEY (id)
);

CREATE TABLE blocked_posts (
	id INTEGER NOT NULL, 
	day VARCHAR(10) NOT NULL, 
	fingerprint VARCHAR(40) NOT NULL, 
	channel VARCHAR(120) NOT NULL, 
	reason VARCHAR(40) NOT NULL, 
	why VARCHAR(120) NOT NULL, 
	title VARCHAR(200) NOT NULL, 
	text TEXT NOT NULL, 
	times INTEGER NOT NULL, 
	last_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_blocked_day_fingerprint UNIQUE (day, fingerprint)
);

CREATE TABLE channel_days (
	day VARCHAR(10) NOT NULL, 
	channel_key VARCHAR(32) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	counts_json TEXT NOT NULL, 
	PRIMARY KEY (day, channel_key)
);

CREATE TABLE deals (
	id VARCHAR(32) NOT NULL, 
	owner_user_id INTEGER, 
	guild_name VARCHAR(160) NOT NULL, 
	channel_name VARCHAR(160) NOT NULL, 
	channel_id VARCHAR(64) NOT NULL, 
	raw_text TEXT NOT NULL, 
	ingested_at DATETIME NOT NULL, 
	posted_at DATETIME, 
	category VARCHAR(64) NOT NULL, 
	source_platform VARCHAR(32) NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	brand VARCHAR(120) NOT NULL, 
	sku VARCHAR(120) NOT NULL, 
	retailer VARCHAR(160) NOT NULL, 
	buy_url TEXT NOT NULL, 
	buy_price_gbp FLOAT NOT NULL, 
	stock_urgency VARCHAR(64) NOT NULL, 
	avg_sold_price_gbp FLOAT NOT NULL, 
	fee_pct_used FLOAT NOT NULL, 
	fee_amount_gbp FLOAT NOT NULL, 
	shipping_gbp FLOAT NOT NULL, 
	net_profit_gbp FLOAT NOT NULL, 
	net_roi_pct FLOAT NOT NULL, 
	qualified BOOLEAN NOT NULL, 
	disqualification_reason TEXT NOT NULL, 
	value_driver TEXT NOT NULL, 
	sell_through_velocity TEXT NOT NULL, 
	risk_liquidity_notes TEXT NOT NULL, 
	retail_availability TEXT NOT NULL, 
	model_used VARCHAR(120) NOT NULL, 
	sources_json TEXT NOT NULL, 
	payout_matrix_json TEXT NOT NULL, 
	best_exit_platform VARCHAR(64) NOT NULL, 
	best_exit_net_gbp FLOAT, 
	best_exit_roi_pct FLOAT, 
	active_listings_count INTEGER, 
	sold_90d_count INTEGER, 
	saturation_label VARCHAR(64) NOT NULL, 
	saturation_source VARCHAR(32) NOT NULL, 
	image_url TEXT NOT NULL, 
	identified_from_image BOOLEAN NOT NULL, 
	bundle_items_json TEXT NOT NULL, 
	price_basis VARCHAR(16) NOT NULL, 
	price_basis_note TEXT NOT NULL, 
	search_query VARCHAR(200) NOT NULL, 
	comps_rejected INTEGER NOT NULL, 
	link_status VARCHAR(16) NOT NULL, 
	link_status_detail VARCHAR(160) NOT NULL, 
	link_checked_at DATETIME, 
	link_dead_since DATETIME, 
	is_gem BOOLEAN NOT NULL, 
	link_dead_strikes INTEGER NOT NULL, 
	link_unknown_streak INTEGER NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	actual_buy_gbp FLOAT, 
	actual_sell_gbp FLOAT, 
	realized_profit_gbp FLOAT, 
	notified_at DATETIME, 
	cashback_gbp FLOAT NOT NULL, 
	also_at_json TEXT NOT NULL, 
	price_signal VARCHAR(160) NOT NULL, 
	seen_in VARCHAR(300) NOT NULL, 
	vinted_price_gbp FLOAT, 
	live_market_json TEXT NOT NULL, 
	sold_30d_count INTEGER, 
	PRIMARY KEY (id), 
	FOREIGN KEY(owner_user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE device_tokens (
	id INTEGER NOT NULL, 
	token VARCHAR(512) NOT NULL, 
	user_id INTEGER, 
	platform VARCHAR(32) NOT NULL, 
	created_at DATETIME NOT NULL, 
	last_seen_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE discord_channels (
	id VARCHAR(32) NOT NULL, 
	name VARCHAR(120) NOT NULL, 
	category VARCHAR(120) NOT NULL, 
	guild VARCHAR(120) NOT NULL, 
	position INTEGER NOT NULL, 
	override VARCHAR(8) NOT NULL, 
	last_seen DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE integration_secrets (
	"key" VARCHAR(64) NOT NULL, 
	value_encrypted TEXT NOT NULL, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY ("key")
);

CREATE TABLE ledger_entries (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	deal_id VARCHAR(32), 
	title VARCHAR(300) NOT NULL, 
	retailer VARCHAR(160) NOT NULL, 
	sku VARCHAR(120) NOT NULL, 
	quantity_bought INTEGER NOT NULL, 
	actual_buy_gbp FLOAT NOT NULL, 
	cashback_earned_gbp FLOAT NOT NULL, 
	target_exit_platform VARCHAR(64) NOT NULL, 
	order_number VARCHAR(120) NOT NULL, 
	bought_at DATETIME NOT NULL, 
	actual_sell_gbp FLOAT, 
	sold_at DATETIME, 
	realized_profit_gbp FLOAT, 
	source VARCHAR(16) NOT NULL, 
	internet_message_id VARCHAR(512), 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_ledger_user_message UNIQUE (user_id, internet_message_id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
	FOREIGN KEY(deal_id) REFERENCES deals (id) ON DELETE SET NULL
);

CREATE TABLE oauth_mail_accounts (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	provider VARCHAR(32) NOT NULL, 
	email VARCHAR(320) NOT NULL, 
	encrypted_access_token TEXT NOT NULL, 
	encrypted_refresh_token TEXT NOT NULL, 
	expires_at DATETIME, 
	last_synced_at DATETIME, 
	last_error TEXT NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_mail_user_provider UNIQUE (user_id, provider), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE price_drops (
	"key" VARCHAR(40) NOT NULL, 
	product_key VARCHAR(120) NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	shop VARCHAR(160) NOT NULL, 
	url TEXT NOT NULL, 
	price_gbp FLOAT NOT NULL, 
	usual_gbp FLOAT NOT NULL, 
	why VARCHAR(200) NOT NULL, 
	seen_at DATETIME NOT NULL, 
	PRIMARY KEY ("key")
);

CREATE TABLE price_points (
	id INTEGER NOT NULL, 
	"key" VARCHAR(40) NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	shop VARCHAR(160) NOT NULL, 
	price_gbp FLOAT NOT NULL, 
	was_price_gbp FLOAT, 
	seen_at DATETIME NOT NULL, 
	product_key VARCHAR(120), 
	PRIMARY KEY (id)
);

CREATE TABLE processed_emails (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	internet_message_id VARCHAR(512) NOT NULL, 
	is_purchase BOOLEAN NOT NULL, 
	subject VARCHAR(300) NOT NULL, 
	processed_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_processed_email UNIQUE (user_id, internet_message_id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE radar_runs (
	id INTEGER NOT NULL, 
	ran_at DATETIME NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	items INTEGER NOT NULL, 
	cost_usd FLOAT NOT NULL, 
	note TEXT NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE raffles (
	id VARCHAR(16) NOT NULL, 
	dedup_hash VARCHAR(64) NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	retailer VARCHAR(160) NOT NULL, 
	entry_url TEXT NOT NULL, 
	image_url TEXT NOT NULL, 
	channel_name VARCHAR(160) NOT NULL, 
	raw_text TEXT NOT NULL, 
	closes_at DATETIME, 
	release_date VARCHAR(40) NOT NULL, 
	retail_price_gbp FLOAT, 
	est_resale_low_gbp FLOAT, 
	est_resale_high_gbp FLOAT, 
	est_profit_gbp FLOAT, 
	est_profit_high_gbp FLOAT, 
	hype VARCHAR(16) NOT NULL, 
	verdict_note TEXT NOT NULL, 
	sources_json TEXT NOT NULL, 
	ask_count INTEGER, 
	ask_median_gbp FLOAT, 
	valuation_state VARCHAR(16) NOT NULL, 
	source VARCHAR(16) NOT NULL, 
	recommendation VARCHAR(8) NOT NULL, 
	status VARCHAR(16) NOT NULL, 
	notified_at DATETIME, 
	preorder_state VARCHAR(16) NOT NULL, 
	preorder_alert_at DATETIME, 
	closing_alert_at DATETIME, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE search_misses (
	"key" VARCHAR(40) NOT NULL, 
	title VARCHAR(200) NOT NULL, 
	until DATETIME NOT NULL, 
	best_gbp FLOAT, 
	PRIMARY KEY ("key")
);

CREATE TABLE seen_leads (
	id INTEGER NOT NULL, 
	dedup_hash VARCHAR(64) NOT NULL, 
	canonical_url TEXT, 
	item_fingerprint VARCHAR(255) NOT NULL, 
	channel_name VARCHAR(120) NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id)
);

CREATE TABLE sneaker_mentions (
	product_key VARCHAR(160) NOT NULL, 
	channel_name VARCHAR(80) NOT NULL, 
	title VARCHAR(160) NOT NULL, 
	shop_host VARCHAR(80) NOT NULL, 
	price_gbp FLOAT, 
	count INTEGER NOT NULL, 
	first_seen DATETIME NOT NULL, 
	last_seen DATETIME NOT NULL, 
	PRIMARY KEY (product_key, channel_name)
);

CREATE TABLE sold_comps (
	id INTEGER NOT NULL, 
	deal_id VARCHAR(32) NOT NULL, 
	marketplace VARCHAR(64) NOT NULL, 
	sold_date VARCHAR(96) NOT NULL, 
	condition VARCHAR(64) NOT NULL, 
	price_gbp FLOAT NOT NULL, 
	title VARCHAR(300) NOT NULL, 
	url TEXT NOT NULL, 
	image_url TEXT NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(deal_id) REFERENCES deals (id) ON DELETE CASCADE
);

CREATE TABLE source_switches (
	"key" VARCHAR(64) NOT NULL, 
	enabled BOOLEAN NOT NULL, 
	PRIMARY KEY ("key")
);

CREATE TABLE user_deal_states (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	deal_id VARCHAR(32) NOT NULL, 
	status VARCHAR(32) NOT NULL, 
	cashback_pct FLOAT, 
	updated_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	CONSTRAINT uq_user_deal_state UNIQUE (user_id, deal_id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
	FOREIGN KEY(deal_id) REFERENCES deals (id) ON DELETE CASCADE
);

CREATE TABLE users (
	id INTEGER NOT NULL, 
	email VARCHAR(320) NOT NULL, 
	password_hash VARCHAR(255) NOT NULL, 
	display_name VARCHAR(120) NOT NULL, 
	forwarding_token VARCHAR(64) NOT NULL, 
	is_admin BOOLEAN NOT NULL, 
	ms_oid VARCHAR(64), 
	created_at DATETIME NOT NULL, 
	forwarding_verification TEXT NOT NULL, 
	forwarding_verification_at DATETIME, 
	last_inbound_at DATETIME, 
	PRIMARY KEY (id), 
	UNIQUE (ms_oid)
);

CREATE TABLE watch_items (
	id INTEGER NOT NULL, 
	user_id INTEGER NOT NULL, 
	kind VARCHAR(8) NOT NULL, 
	term VARCHAR(300) NOT NULL, 
	target_price_gbp FLOAT, 
	note VARCHAR(200) NOT NULL, 
	active BOOLEAN NOT NULL, 
	hits INTEGER NOT NULL, 
	last_hit_at DATETIME, 
	last_hit_title VARCHAR(300) NOT NULL, 
	last_hit_price_gbp FLOAT, 
	last_hit_url TEXT NOT NULL, 
	last_hit_shop VARCHAR(160) NOT NULL, 
	source VARCHAR(8) NOT NULL, 
	product_key VARCHAR(120) NOT NULL, 
	value_gbp FLOAT, 
	payout_gbp FLOAT, 
	sold_30d INTEGER, 
	last_win_at DATETIME, 
	expires_at DATETIME, 
	dismissed BOOLEAN NOT NULL, 
	created_at DATETIME NOT NULL, 
	PRIMARY KEY (id), 
	FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE INDEX ix_backlog_leads_created_at ON backlog_leads (created_at);

CREATE INDEX ix_backlog_leads_dedup_hash ON backlog_leads (dedup_hash);

CREATE INDEX ix_backlog_leads_status ON backlog_leads (status);

CREATE INDEX ix_blocked_posts_day ON blocked_posts (day);

CREATE INDEX ix_deals_category ON deals (category);

CREATE INDEX ix_deals_ingested_at ON deals (ingested_at);

CREATE INDEX ix_deals_is_gem ON deals (is_gem);

CREATE INDEX ix_deals_link_status ON deals (link_status);

CREATE INDEX ix_deals_net_profit_gbp ON deals (net_profit_gbp);

CREATE INDEX ix_deals_net_roi_pct ON deals (net_roi_pct);

CREATE INDEX ix_deals_owner_user_id ON deals (owner_user_id);

CREATE INDEX ix_deals_qualified ON deals (qualified);

CREATE INDEX ix_deals_source_platform ON deals (source_platform);

CREATE INDEX ix_deals_status ON deals (status);

CREATE UNIQUE INDEX ix_device_tokens_token ON device_tokens (token);

CREATE INDEX ix_device_tokens_user_id ON device_tokens (user_id);

CREATE INDEX ix_ledger_entries_deal_id ON ledger_entries (deal_id);

CREATE INDEX ix_ledger_entries_user_id ON ledger_entries (user_id);

CREATE INDEX ix_oauth_mail_accounts_user_id ON oauth_mail_accounts (user_id);

CREATE INDEX ix_price_drops_seen_at ON price_drops (seen_at);

CREATE INDEX ix_price_points_key ON price_points ("key");

CREATE INDEX ix_price_points_product_key ON price_points (product_key);

CREATE INDEX ix_price_points_seen_at ON price_points (seen_at);

CREATE INDEX ix_processed_emails_user_id ON processed_emails (user_id);

CREATE INDEX ix_radar_runs_ran_at ON radar_runs (ran_at);

CREATE INDEX ix_raffles_created_at ON raffles (created_at);

CREATE INDEX ix_raffles_dedup_hash ON raffles (dedup_hash);

CREATE INDEX ix_raffles_source ON raffles (source);

CREATE INDEX ix_raffles_status ON raffles (status);

CREATE INDEX ix_search_misses_until ON search_misses (until);

CREATE INDEX ix_seen_leads_created_at ON seen_leads (created_at);

CREATE INDEX ix_seen_leads_dedup_hash ON seen_leads (dedup_hash);

CREATE INDEX ix_sold_comps_deal_id ON sold_comps (deal_id);

CREATE INDEX ix_user_deal_states_deal_id ON user_deal_states (deal_id);

CREATE INDEX ix_user_deal_states_user_id ON user_deal_states (user_id);

CREATE UNIQUE INDEX ix_users_email ON users (email);

CREATE UNIQUE INDEX ix_users_forwarding_token ON users (forwarding_token);

CREATE INDEX ix_watch_items_expires_at ON watch_items (expires_at);

CREATE INDEX ix_watch_items_user_id ON watch_items (user_id);

CREATE UNIQUE INDEX uq_app_settings_user_id ON app_settings(user_id);

