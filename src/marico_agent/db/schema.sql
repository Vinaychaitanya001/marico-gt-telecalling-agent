-- Marico telecalling agent: Phase 1 schema.
-- Source tables mirror the workbook sheets (column names = Excel names, lower-cased).

PRAGMA foreign_keys = ON;

-- ---------------------------------------------------------------------------
-- Source data (loaded by db/ingest.py; reset by scripts/build_db.py)
-- ---------------------------------------------------------------------------

CREATE TABLE retailers (
    retailer_id                 TEXT PRIMARY KEY CHECK (retailer_id GLOB 'R[0-9][0-9][0-9]'),
    retailer_name               TEXT NOT NULL,
    city                        TEXT NOT NULL,
    state                       TEXT NOT NULL,
    preferred_language          TEXT NOT NULL,
    outlet_type                 TEXT NOT NULL,
    retailer_segment            TEXT NOT NULL,
    distributor_id              TEXT NOT NULL CHECK (distributor_id GLOB 'D[0-9][0-9][0-9]'),
    synthetic_contact_id        TEXT NOT NULL UNIQUE,
    estimated_monthly_sales_inr INTEGER NOT NULL CHECK (estimated_monthly_sales_inr >= 0)
);
CREATE INDEX idx_retailers_distributor ON retailers (distributor_id);

CREATE TABLE products (
    sku_id                        TEXT PRIMARY KEY CHECK (sku_id GLOB 'P[0-9][0-9][0-9]'),
    brand                         TEXT NOT NULL,
    product_name                  TEXT NOT NULL,
    pack_size                     TEXT NOT NULL,
    category                      TEXT NOT NULL,
    mrp_inr                       INTEGER NOT NULL CHECK (mrp_inr > 0),
    distributor_billing_price_inr INTEGER NOT NULL
        CHECK (distributor_billing_price_inr > 0 AND distributor_billing_price_inr <= mrp_inr),
    selling_unit                  TEXT NOT NULL,
    moq_units                     INTEGER NOT NULL CHECK (moq_units >= 1),
    UNIQUE (product_name, pack_size)
);

CREATE TABLE purchase_history (
    transaction_id                 TEXT PRIMARY KEY,
    retailer_id                    TEXT NOT NULL REFERENCES retailers (retailer_id),
    sku_id                         TEXT NOT NULL REFERENCES products (sku_id),
    order_date                     TEXT NOT NULL,
    last_order_quantity_units      INTEGER NOT NULL CHECK (last_order_quantity_units >= 0),
    previous_order_quantity_units  INTEGER NOT NULL CHECK (previous_order_quantity_units >= 0),
    average_monthly_quantity_units INTEGER NOT NULL CHECK (average_monthly_quantity_units >= 0),
    days_since_last_order          INTEGER NOT NULL CHECK (days_since_last_order >= 0),
    UNIQUE (retailer_id, sku_id)
);

-- Status bands are enforced here as well as in Python, so a decrement can never leave
-- a row whose status disagrees with its units. Low stock = 1..15 (config.LOW_STOCK_MAX_UNITS).
CREATE TABLE distributor_inventory (
    distributor_id        TEXT NOT NULL,
    sku_id                TEXT NOT NULL REFERENCES products (sku_id),
    available_stock_units INTEGER NOT NULL CHECK (available_stock_units >= 0),
    stock_status          TEXT NOT NULL,
    last_updated          TEXT NOT NULL,
    PRIMARY KEY (distributor_id, sku_id),
    CHECK (
        (available_stock_units = 0 AND stock_status = 'Out of stock')
        OR (available_stock_units BETWEEN 1 AND 15 AND stock_status = 'Low stock')
        OR (available_stock_units >= 16 AND stock_status = 'Available')
    )
);

CREATE TABLE retailer_preferences (
    retailer_id              TEXT PRIMARY KEY REFERENCES retailers (retailer_id),
    preferred_calling_window TEXT NOT NULL,
    preferred_language       TEXT NOT NULL,
    preferred_brands         TEXT NOT NULL,
    purchase_frequency_days  INTEGER NOT NULL CHECK (purchase_frequency_days > 0),
    typical_order_value_inr  INTEGER NOT NULL CHECK (typical_order_value_inr >= 0),
    cross_sell_opportunity   TEXT NOT NULL,
    do_not_call_flag         TEXT NOT NULL CHECK (do_not_call_flag IN ('Yes', 'No'))
);

CREATE TABLE call_scenarios (
    scenario_id                 TEXT PRIMARY KEY,
    scenario_name               TEXT NOT NULL,
    retailer_statement_or_setup TEXT NOT NULL,
    expected_agent_behaviour    TEXT NOT NULL,
    pass_criteria               TEXT NOT NULL
);

CREATE TABLE dataset_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- Operational data written during calls
-- ---------------------------------------------------------------------------

CREATE TABLE call_sessions (
    call_id              TEXT PRIMARY KEY,
    retailer_id          TEXT NOT NULL REFERENCES retailers (retailer_id),
    distributor_id       TEXT NOT NULL,
    simulated_time       TEXT NOT NULL,
    started_at           TEXT NOT NULL,
    ended_at             TEXT,
    preferred_language   TEXT NOT NULL,
    tts_language         TEXT NOT NULL,
    tts_fallback_applied INTEGER NOT NULL CHECK (tts_fallback_applied IN (0, 1)),
    identity_status      TEXT NOT NULL
        CHECK (identity_status IN ('UNVERIFIED', 'VERIFIED', 'WRONG_PARTY')),
    outcome              TEXT
);

-- place_order is the only code path that writes these two tables.
CREATE TABLE orders (
    order_id               TEXT PRIMARY KEY,
    call_id                TEXT NOT NULL UNIQUE REFERENCES call_sessions (call_id),
    retailer_id            TEXT NOT NULL REFERENCES retailers (retailer_id),
    distributor_id         TEXT NOT NULL,
    status                 TEXT NOT NULL CHECK (status = 'CONFIRMED'),
    total_units            INTEGER NOT NULL CHECK (total_units > 0),
    order_value_inr        INTEGER NOT NULL CHECK (order_value_inr > 0),
    summary_id             TEXT NOT NULL,
    confirmation_utterance TEXT NOT NULL CHECK (length(trim(confirmation_utterance)) > 0),
    confirmed_at           TEXT NOT NULL,
    oms_payload_json       TEXT NOT NULL
);

CREATE TABLE order_lines (
    order_id               TEXT NOT NULL REFERENCES orders (order_id),
    line_no                INTEGER NOT NULL CHECK (line_no >= 1),
    sku_id                 TEXT NOT NULL REFERENCES products (sku_id),
    quantity_units         INTEGER NOT NULL CHECK (quantity_units > 0),
    unit_billing_price_inr INTEGER NOT NULL CHECK (unit_billing_price_inr > 0),
    line_value_inr         INTEGER NOT NULL
        CHECK (line_value_inr = quantity_units * unit_billing_price_inr),
    PRIMARY KEY (order_id, line_no),
    UNIQUE (order_id, sku_id)
);

CREATE TABLE callbacks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id         TEXT NOT NULL REFERENCES call_sessions (call_id),
    retailer_id     TEXT NOT NULL REFERENCES retailers (retailer_id),
    reason          TEXT NOT NULL,
    requested_after TEXT,
    requested_text  TEXT NOT NULL,
    identity_status TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE complaints (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id        TEXT NOT NULL REFERENCES call_sessions (call_id),
    retailer_id    TEXT NOT NULL REFERENCES retailers (retailer_id),
    complaint_type TEXT NOT NULL,
    related_sku_id TEXT REFERENCES products (sku_id),
    description    TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE escalations (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id         TEXT NOT NULL REFERENCES call_sessions (call_id),
    retailer_id     TEXT NOT NULL REFERENCES retailers (retailer_id),
    reason          TEXT NOT NULL,
    notes           TEXT NOT NULL,
    identity_status TEXT NOT NULL,
    created_at      TEXT NOT NULL
);

CREATE TABLE dnc_events (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id          TEXT NOT NULL REFERENCES call_sessions (call_id),
    retailer_id      TEXT NOT NULL REFERENCES retailers (retailer_id),
    caller_statement TEXT NOT NULL,
    identity_status  TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

CREATE TABLE market_insights (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id          TEXT NOT NULL REFERENCES call_sessions (call_id),
    retailer_id      TEXT NOT NULL REFERENCES retailers (retailer_id),
    insight_type     TEXT NOT NULL,
    competitor_brand TEXT,
    description      TEXT NOT NULL,
    created_at       TEXT NOT NULL
);

-- call_id is nullable: refused call attempts (e.g. Do-Not-Call) are audited without a session.
CREATE TABLE audit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    call_id      TEXT,
    created_at   TEXT NOT NULL,
    event_type   TEXT NOT NULL,
    tool_name    TEXT,
    ok           INTEGER,
    error_code   TEXT,
    payload_json TEXT,
    session_json TEXT
);
CREATE INDEX idx_audit_call ON audit_log (call_id);
