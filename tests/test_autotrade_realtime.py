"""全天自动多空：多空都走永续、实时止损（推送价触发）、资金费记账、附加短周期机器人（独立纸面账本）。"""
import copy
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from qtw import db, engine, settings as S
from qtw.live import gate as gate_live
from qtw.live import okx as okx_live
from qtw.market.base import Quote
from qtw.paper import PaperBook
from qtw.strategy import combine, exec_signal, market_of
from tests.test_backtest import synth


def _q(sym, market, px, venue="okx"):
    return Quote(venue=venue, symbol=sym, market=market, price=px, kind="mark" if market == "perp" else "last",
                 ts=datetime.now(timezone.utc), data_source=f"{venue}_public_ws", source_host="ws.okx.com")


def _cfg(**st):
    c = copy.deepcopy(S.DEFAULTS)
    c["symbols"] = ["XUSDT"]
    c["strategy"].update(trend_ma=0, short_breaker_bars=0, btc_regime_ma=0, rebalance_band=0, **st)
    c["risk"]["leverage_max"] = 1  # 这些测试验证 1 倍规则；杠杆见 tests/test_leverage.py
    return c


@pytest.fixture
def bk(tmp_path, monkeypatch):
    c = _cfg()
    b = PaperBook(1000, 4.0, conn=db.connect(tmp_path / "rt.sqlite"),
                  fee_by_market={m: S.taker_rate(c, m) for m in ("spot", "perp")})
    monkeypatch.setattr(engine, "_BOOK", b)
    monkeypatch.setattr(engine, "_BOT_BOOKS", {})
    monkeypatch.setattr(engine, "_MARK", {"venue": "okx", "dirty": False, "tp": {}, "tick_stops": True})
    monkeypatch.setattr(engine, "export_paper_csv", lambda cfg: None)
    return b


# ---------- 配置 ----------
def test_defaults_trade_both_sides_on_perp():
    assert S.DEFAULTS["strategy"]["exec_market"] == "perp"
    assert S.DEFAULTS["risk"]["leverage_min"] == 10 and S.DEFAULTS["risk"]["leverage_max"] == 100
    assert market_of(1, "perp") == market_of(-1, "perp") == "perp" and market_of(0, "perp") == "-"
    assert market_of(1) == "spot" and market_of(-1) == "perp"  # 旧调用方默认 split
    s, p = [1, 1, 0, -1, 1], [-1, 1, 1, -1, 0]
    assert list(exec_signal(s, p, "perp")) == p
    assert list(exec_signal(s, p, "split")) == list(combine(s, p))
    with pytest.raises(ValueError):
        S.validate(_cfg(exec_market="spot"))


def test_bot_cfg_merges_and_validates():
    s = S.validate(copy.deepcopy(S.DEFAULTS))
    assert S.bot_ids(s) == ["main"]  # 附加机器人默认关闭
    s["bots"]["fast"]["enabled"] = True
    assert S.bot_ids(s) == ["main", "fast"]
    b = S.bot_cfg(s, "fast")
    assert b["_bot"] == "fast" and b["strategy"]["interval"] == "1h" and b["strategy"]["btc_regime_interval"] == "4h"
    assert b["strategy"]["exec_market"] == "perp" and b["risk"]["max_risk_per_trade"] == s["short_risk"]["max_risk_per_trade"]  # 短线组
    assert "bots" not in b and S.bot_cfg(s, "main")["_bot"] == "main"
    bad = copy.deepcopy(s)
    bad["bots"]["fast"]["risk"]["max_risk_per_trade"] = 0.2  # 超过 5% 规则
    with pytest.raises(ValueError, match="fast"):
        S.validate(bad)
    with pytest.raises(KeyError):
        S.bot_cfg(s, "nope")


# ---------- 信号 / 入场 ----------
def test_compute_signals_perp_mode_uses_perp_signal(bk, monkeypatch):
    spot, perp = synth(600, seed=3), synth(600, seed=7, scale=1.01)
    monkeypatch.setattr(engine.mcache, "many", lambda v, syms, iv, n: ({"spot": {"XUSDT": spot}, "perp": {"XUSDT": perp}}, {}))
    out = {}
    for xm in ("perp", "split"):
        r = engine.compute_signals(_cfg(exec_market=xm), with_quotes=False)["rows"][0]
        out[xm] = r
    rp = out["perp"]
    assert rp["exec_market"] == "perp" and rp["signal"] == rp["perp_signal"]
    assert rp["market"] == ("perp" if rp["signal"] else "-") and rp["signal_market"] == "perp"
    rs = out["split"]
    assert rs["signal"] == int(combine([rs["spot_signal"]], [rs["perp_signal"]])[0])


def _row(sig, bar, px=100.0, mkt="perp"):
    side = {1: "long", -1: "short", 0: "flat"}[sig]
    m = mkt if sig else "-"
    return {"symbol": "XUSDT", "signal": sig, "side": side, "market": m, "signal_market": m if sig else "perp",
            "advice": engine.ADVICE[sig], "atr": 2.0, "as_of": bar, "signal_since": bar, "prev_signal": None,
            "prev_run_close": "", "trend_ok": True, "state": "entry_pending" if sig else "flat", "bar_close": px}


def test_cycle_opens_long_and_short_on_perp(bk, monkeypatch):
    st = {"row": _row(1, "2026-12-05T00:00:00Z"), "px": 100.0}
    routed = []
    monkeypatch.setattr(engine, "compute_signals", lambda cfg, with_quotes=True: {"rows": [st["row"]], "errors": {}})
    monkeypatch.setattr(engine, "_quote", lambda v, s, m: (st["px"], "mark", _q(s, m, st["px"])))
    monkeypatch.setattr(engine, "_funding_history", lambda v, s: [])
    monkeypatch.setattr(engine, "_route", lambda cfg, s, m, a, q, p, **kw: routed.append((m, a)) or "paper_filled")
    c = _cfg()
    out = engine.run_cycle(c)
    p = bk.positions["XUSDT"]
    assert p.side == "long" and p.market == "perp"
    assert bk.fills()[-1]["fee_usdt"] == pytest.approx(bk.fills()[-1]["notional_usdt"] * 0.00051)  # 永续 taker
    assert any("开多·USDT 永续" in e for e in out["events"])
    st.update(row=_row(-1, "2026-12-05T04:00:00Z"), px=97.0)
    engine.run_cycle(c)
    assert bk.positions["XUSDT"].side == "short" and bk.positions["XUSDT"].market == "perp"
    assert routed == [("perp", "open_long"), ("perp", "close_long"), ("perp", "open_short")]


# ---------- 资金费 ----------
def test_funding_accrues_once_per_settlement(bk, monkeypatch):
    bk.open(symbol="XUSDT", market="perp", side="long", qty=2.0, price=100.0, price_kind="mark", stop=90.0,
            signal_bar="x", reason="t", venue="okx")
    entry = pd.Timestamp(bk.positions["XUSDT"].entry_time)
    ms = lambda t: int(t.timestamp() * 1000)  # noqa: E731
    hist = [(ms(entry - timedelta(hours=8)), 0.01),  # 入场前：不记
            (ms(entry + timedelta(seconds=1)), 0.0001),  # 入场后已结算：记
            (ms(entry + timedelta(hours=8)), 0.0002)]  # 未来：不记
    monkeypatch.setattr(engine, "_funding_history", lambda v, s: hist)
    now = ms(entry + timedelta(minutes=5))
    r0 = bk.realized
    ev = engine.accrue_funding(_cfg(), bk, now_ms=now)
    assert len(ev) == 1
    assert bk.realized - r0 == pytest.approx(-2.0 * 100.0 * 0.0001)  # 正费率：多头付
    assert engine.accrue_funding(_cfg(), bk, now_ms=now) == []  # 不重复
    later = ms(entry + timedelta(hours=8, minutes=1))
    bk.positions["XUSDT"].side = "short"  # 空头在正费率时收
    r1 = bk.realized
    assert len(engine.accrue_funding(_cfg(), bk, now_ms=later)) == 1
    assert bk.realized - r1 == pytest.approx(2.0 * 100.0 * 0.0002)
    f = [x for x in bk.fills() if x["action"] == "funding"]
    assert len(f) == 2 and f[0]["fee_usdt"] == 0
    tr = bk.trade_records()[-1]
    assert tr["funding_usdt"] == pytest.approx(-0.02 + 0.04) and tr["resizes"] == 0
    assert bk.funding_total() == pytest.approx(0.02)
    off = _cfg()
    off["realtime"] = {"funding": False}
    assert engine.accrue_funding(off, bk, now_ms=later + 10**8) == []


def test_funding_fetch_error_skips_without_inventing(bk, monkeypatch):
    bk.open(symbol="XUSDT", market="perp", side="short", qty=1.0, price=100.0, price_kind="mark", stop=110.0,
            signal_bar="x", reason="t", venue="okx")

    def boom(v, s):
        raise engine.MarketDataError("down")
    monkeypatch.setattr(engine, "_funding_history", boom)
    r0 = bk.realized
    assert engine.accrue_funding(_cfg(), bk) == [] and bk.realized == r0


# ---------- 实时止损：推送价越线立即唤醒 ----------
def test_stream_tick_crossing_stop_wakes_watcher(bk):
    bk.open(symbol="XUSDT", market="perp", side="long", qty=1.0, price=100.0, price_kind="mark", stop=95.0,
            signal_bar="x", reason="t", venue="okx")
    engine._TICK.clear()
    engine.mark_from_stream(_q("XUSDT", "perp", 96.0))
    assert not engine._TICK.is_set() and bk.positions["XUSDT"].mark_price == 96.0
    engine.mark_from_stream(_q("XUSDT", "spot", 90.0))  # 不同市场的价不计价、不触发
    assert not engine._TICK.is_set() and bk.positions["XUSDT"].mark_price == 96.0
    engine.mark_from_stream(_q("XUSDT", "perp", 94.9))
    assert engine._TICK.is_set()
    engine._TICK.clear()


def test_tick_watcher_closes_on_cross(bk, monkeypatch):
    bk.open(symbol="XUSDT", market="perp", side="short", qty=1.0, price=100.0, price_kind="mark", stop=105.0,
            signal_bar="x", reason="t", venue="okx")
    monkeypatch.setattr(engine.S, "load", lambda: _cfg())
    monkeypatch.setattr(engine, "_quote", lambda v, s, m: (105.5, "mark", _q(s, m, 105.5)))
    monkeypatch.setattr(engine, "_route", lambda *a, **k: "paper_filled")
    engine.start_tick_watcher()
    try:
        engine.mark_from_stream(_q("XUSDT", "perp", 105.5))
        for _ in range(50):
            if "XUSDT" not in bk.positions:
                break
            import time
            time.sleep(0.1)
        assert "XUSDT" not in bk.positions
        assert bk.fills()[-1]["reason"] == "ATR止损"
    finally:
        engine.stop_tick_watcher()


# ---------- 附加机器人 ----------
def test_bot_has_own_book_and_never_routes_live(bk, monkeypatch):
    s = S.validate(_cfg())
    s["bots"]["fast"]["enabled"] = True
    fc = S.bot_cfg(s, "fast")
    fb = engine.book(fc)
    assert fb is not bk and fb.conn is not bk.conn
    assert engine.bot_db_path("fast").name == "bot_fast.sqlite"
    assert dict(engine.all_books())["fast"] is fb
    monkeypatch.setattr(engine.S, "live_armed", lambda cfg: True)
    assert engine._route(fc, "XUSDT", "perp", "open_long", 1.0, 100.0) == "paper_filled"
    assert fb.orders(1)[0]["mode"] == "paper" and bk.orders(1) == []


def test_worker_wakes_at_earliest_bar_close():
    from qtw import worker
    t = pd.Timestamp("2026-12-05T01:30:00Z").timestamp()
    w4 = worker._next_wait(3600, "4h", now=t)
    w1 = worker._next_wait(3600, "1h", now=t)
    assert w1 == pytest.approx(30 * 60 + 5) and w1 < w4


# ---------- 实盘下单参数（永续多头）----------
def test_live_payloads_support_perp_long():
    spec = {"ct_val": 0.01, "lot_sz": 1}
    o = okx_live.order_payload("BTCUSDT", "perp", "open_long", 0.05, 70000, spec)
    assert o["side"] == "buy" and "reduceOnly" not in o and o["sz"] == "5"
    o = okx_live.order_payload("BTCUSDT", "perp", "close_long", 0.05, 70000, spec)
    assert o["side"] == "sell" and o["reduceOnly"] is True
    o = okx_live.order_payload("BTCUSDT", "perp", "close_short", 0.05, 70000, spec)
    assert o["side"] == "buy" and o["reduceOnly"] is True
    _, g = gate_live.order_request("BTCUSDT", "perp", "open_long", 0.05, 70000, {"ct_val": 0.01})
    assert g["size"] == 5 and "reduce_only" not in g
    _, g = gate_live.order_request("BTCUSDT", "perp", "close_long", 0.05, 70000, {"ct_val": 0.01})
    assert g["size"] == -5 and g["reduce_only"] is True


# ---------- API ----------
def test_autotrade_api_lists_bots():
    c = TestClient(app_())
    r = c.get("/api/autotrade")
    assert r.status_code == 200
    j = r.json()
    ids = [b["id"] for b in j["bots"]]
    assert ids[0] == "main" and "fast" in ids
    fast = next(b for b in j["bots"] if b["id"] == "fast")
    assert fast["paper_only"] and fast["interval"] == "1h" and not fast["validated"]
    assert j["mode"] == "paper" and "tick_watcher" in j["realtime"]
    assert c.post("/api/bots/main/enable").status_code == 400
    assert c.post("/api/bots/nope/enable").status_code == 404
    assert c.get("/api/paper?bot=nope").status_code == 404


def app_():
    from qtw.app import app
    return app
