import os
import sqlite3

from flask import g
from werkzeug.security import generate_password_hash

DB_PATH = os.path.join(os.path.dirname(__file__), "growfy.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS managers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY,
    manager_id INTEGER NOT NULL REFERENCES managers(id),
    name TEXT NOT NULL,
    bank TEXT NOT NULL,
    age INTEGER NOT NULL,
    horizon INTEGER NOT NULL,
    tax_band TEXT NOT NULL,
    liquidity TEXT NOT NULL,
    risk TEXT NOT NULL,
    goal TEXT NOT NULL,
    exclusions TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL DEFAULT 0,
    comments TEXT NOT NULL DEFAULT '',
    flags TEXT,
    override_reason TEXT,
    override_by TEXT,
    override_at TEXT
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    type TEXT NOT NULL,
    title TEXT NOT NULL,
    date TEXT NOT NULL,
    status TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    filename TEXT
);
CREATE TABLE IF NOT EXISTS mandate_limits (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    asset_group TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('max', 'min')),
    percent REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    at TEXT NOT NULL,
    manager TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS recommendations (
    id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL REFERENCES clients(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS summaries (
    id INTEGER PRIMARY KEY,
    recommendation_id INTEGER NOT NULL UNIQUE REFERENCES recommendations(id) ON DELETE CASCADE,
    text TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Draft',
    signature TEXT,
    signed_by TEXT,
    signed_at TEXT,
    code TEXT
);
"""

MANAGERS = [
    ("Jordan Lee", "demo", "demo123"),
    ("Priya Shah", "demo2", "demo123"),
]

# (manager username, name, bank, age, horizon, tax band, liquidity, risk, goal, exclusions, amount, comments, documents)
CLIENTS = [
    ("demo", "Sarah Thompson", "Northbridge Bank", 42, 15, "Higher rate", "Low", "Medium",
     "Grow wealth for early retirement at 57", "No tobacco, no gold", 100000,
     "Recently promoted and expects a bonus next year. Wants to use her ISA allowance first.",
     [("Mandate", "Investment mandate", "2025-03-12", "Active",
       "Maximum 70% in equities. Keep at least 5% in cash at all times."),
      ("Signed document", "Client agreement", "2025-03-12", "Signed", "Standard advisory terms."),
      ("Contract", "Advisory services contract", "2025-03-12", "Active", "Annual review included."),
      ("Change request", "Change risk tolerance from Low to Medium", "2026-06-02", "Approved",
       "Client is comfortable with more ups and downs after her promotion."),
      ("Request", "Use ISA allowance before a general account", "2026-09-15", "Open",
       "Client wants the first £20,000 in a Stocks & Shares ISA.")]),
    ("demo", "David Okafor", "Thames Mutual", 75, 30, "Basic rate", "High", "High",
     "Fast growth", "", 50000,
     "Needs to pay for home care from this money over the next two years.",
     [("Mandate", "Investment mandate", "2024-11-01", "Active", "Capital preservation is the priority."),
      ("Signed document", "Client agreement", "2024-11-01", "Signed", "")]),
    ("demo", "Emma Clarke", "Northbridge Bank", 29, 5, "Basic rate", "Medium", "Low",
     "House deposit", "No property funds", 25000,
     "First-time buyer, hoping to buy in about 5 years.",
     [("Signed document", "Client agreement", "2026-01-20", "Signed", ""),
      ("Request", "Open a Lifetime ISA", "2026-01-20", "Open", "Interested in the 25% government bonus.")]),
    ("demo2", "Michael Brown", "Crown & Harbour Bank", 55, 10, "Additional rate", "Low", "Medium",
     "Supplement pension income", "", 250000, "",
     [("Contract", "Discretionary management contract", "2025-07-08", "Active", "")]),
    ("demo2", "Aisha Khan", "Thames Mutual", 35, 20, "Higher rate", "Low", "High",
     "Long-term growth for children's education", "No fossil fuels", 60000, "",
     [("Mandate", "Ethical mandate", "2025-10-10", "Active", "Exclude fossil fuel companies.")]),
]


# Numeric mandate limits for seeded clients: (asset group, max/min, percent)
LIMITS = {
    "Sarah Thompson": [("Equities", "max", 70), ("Cash", "min", 5)],
}


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    had_limits = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'mandate_limits'").fetchone()
    db.executescript(SCHEMA)
    if db.execute("SELECT COUNT(*) FROM managers").fetchone()[0] == 0:
        seed(db)
    if not had_limits:
        # Also runs once on databases created before mandate limits existed
        for name, limits in LIMITS.items():
            for (cid,) in db.execute("SELECT id FROM clients WHERE name = ?", (name,)).fetchall():
                db.executemany("INSERT INTO mandate_limits (client_id, asset_group, kind, percent) VALUES (?, ?, ?, ?)",
                               [(cid, *limit) for limit in limits])
    db.commit()
    db.close()


def seed(db):
    manager_ids = {}
    for name, username, password in MANAGERS:
        cur = db.execute(
            "INSERT INTO managers (name, username, password_hash) VALUES (?, ?, ?)",
            (name, username, generate_password_hash(password)),
        )
        manager_ids[username] = cur.lastrowid

    for username, *fields, documents in CLIENTS:
        cur = db.execute(
            """INSERT INTO clients (manager_id, name, bank, age, horizon, tax_band, liquidity, risk,
               goal, exclusions, amount, comments) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (manager_ids[username], *fields),
        )
        for doc in documents:
            db.execute(
                "INSERT INTO documents (client_id, type, title, date, status, details) VALUES (?, ?, ?, ?, ?, ?)",
                (cur.lastrowid, *doc),
            )
