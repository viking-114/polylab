"""统一 schema。真实采集库和合成库结构完全一致, 回放引擎不区分两者。"""

import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS markets (
    condition_id   TEXT PRIMARY KEY,
    slug           TEXT,
    question       TEXT,
    category       TEXT,
    end_date       TEXT,
    neg_risk       INTEGER,
    token_ids      TEXT,
    outcomes       TEXT,
    resolution_src TEXT,
    first_seen     TEXT,
    last_seen      TEXT,
    raw            TEXT
);

CREATE TABLE IF NOT EXISTS market_stats (
    condition_id TEXT, ts TEXT,
    volume_total REAL, volume_24h REAL, liquidity REAL,
    PRIMARY KEY (condition_id, ts)
);

-- 核心表。回测的一切都建立在这上面, 只存原始档位, 不存衍生指标。
CREATE TABLE IF NOT EXISTS book_snapshots (
    condition_id TEXT, token_id TEXT, ts TEXT,
    bids TEXT, asks TEXT,
    PRIMARY KEY (token_id, ts)
);

CREATE TABLE IF NOT EXISTS resolutions (
    condition_id  TEXT PRIMARY KEY,
    resolved_ts   TEXT,
    winning_index INTEGER
);

CREATE TABLE IF NOT EXISTS watchlist (
    condition_id TEXT PRIMARY KEY, note TEXT, added_at TEXT
);

-- 每次实验的结果。同一个 lab 跑多次要能对比。
CREATE TABLE IF NOT EXISTS runs (
    run_id     TEXT, lab_id TEXT, ts TEXT,
    data_source TEXT,        -- synthetic:null / synthetic:edge / live / replay
    segment    TEXT,         -- train / validate / holdout
    params     TEXT,
    metrics    TEXT,
    PRIMARY KEY (run_id, lab_id, segment)
);

CREATE TABLE IF NOT EXISTS run_trades (
    run_id TEXT, lab_id TEXT, seq INTEGER,
    ts TEXT, condition_id TEXT, token_id TEXT,
    side TEXT, shares REAL, price REAL, fee REAL,
    slippage_bps REAL, reason TEXT,
    PRIMARY KEY (run_id, lab_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_book_ts ON book_snapshots(ts);
CREATE INDEX IF NOT EXISTS idx_book_cid ON book_snapshots(condition_id);
CREATE INDEX IF NOT EXISTS idx_stats_ts ON market_stats(ts);
"""


def connect(path):
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn
