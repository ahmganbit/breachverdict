-- BreachVerdict — optional manual schema for the PostgreSQL license backend.
-- The app also creates this table automatically on startup.
CREATE TABLE IF NOT EXISTS licenses (
    email TEXT PRIMARY KEY,
    license_key TEXT NOT NULL,
    product_key TEXT,
    status TEXT NOT NULL CHECK (status IN ('active', 'cancelled')),
    activated_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    cancelled_at TEXT
);
