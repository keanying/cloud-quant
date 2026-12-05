"""K 线成交额（quote_volume）：WS 解析、旧库补列、缓存读写。不访问网络。"""
import sqlite3

import pandas as pd

from qtw import db, stream
from qtw.market import base


def test_okx_ws_candle_parses_quote_volume():
    row = ["1700000000000", "1", "2", "0.5", "1.5", "10", "10", "917000.5", "0"]
    p = stream.parse_okx_ws_candle("candle1m", row)
    assert p["quote_volume"] == 917000.5 and p["closed"] is False
    m = stream.parse_okx_ws_candle("mark-price-candle1m", ["1700000000000", "1", "2", "0.5", "1.5", "1"])
    assert m["quote_volume"] is None


def test_old_db_gets_quote_volume_column(tmp_path):
    path = tmp_path / "old.sqlite"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE candles (venue TEXT NOT NULL, market TEXT NOT NULL, symbol TEXT NOT NULL, interval TEXT NOT NULL, "
              "open_time INTEGER NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL, "
              "data_source TEXT NOT NULL, source_host TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (venue, market, symbol, interval, open_time))")
    c.commit()
    c.close()
    conn = db.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(candles)")}
    assert "quote_volume" in cols


def test_finalize_keeps_quote_volume_when_present():
    t = pd.to_datetime([1_700_000_000_000, 1_700_000_060_000], unit="ms", utc=True)
    df = pd.DataFrame({"open_time": t, "open": [1, 2], "high": [2, 3], "low": [0.5, 1], "close": [1.5, 2.5], "volume": [1, 1], "quote_volume": ["100.5", None]})
    out = base.finalize(df, "1m")
    assert list(out.columns) == base.CANDLE_COLS + ["quote_volume"]
    assert out["quote_volume"].iloc[0] == 100.5 and pd.isna(out["quote_volume"].iloc[1])
    plain = base.finalize(df.drop(columns=["quote_volume"]), "1m")
    assert list(plain.columns) == base.CANDLE_COLS
