"""极端行情风控：实时 ATR、毫米级止损、四阶梯移动止损、四级熔断、动态仓位、实盘限价 IOC 开仓。"""
import copy
import math
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from qtw import engine, ratr, settings as S, shield
from qtw.live.gate import order_request
from qtw.live.okx import order_payload
from tests.test_signal_cycle import _cfg, _drive, _row, bk  # noqa: F401 — bk 是 fixture


def _df(rows):
    return pd.DataFrame(rows, columns=["high", "low", "close"])


# ------------------------------------------------------------------ R-ATR
def test_true_range_uses_prev_close():
    assert ratr.true_range(105, 100, 98) == 7
    assert ratr.true_range(105, 100, 110) == 10
    assert ratr.true_range(105, 100, None) == 5


def test_ratr_takes_max_of_ewma_and_live_tr():
    df = _df([(101, 99, 100)] * 30)  # 每根 TR = 2
    calm = ratr.ratr_from(df, "1m")
    assert calm["ratr"] == pytest.approx(2.0)
    spike = ratr.ratr_from(df, "1m", {"high": 110, "low": 100, "close": 109})  # TR_live = 10
    a = 1 / 7
    assert spike["ewma"] == pytest.approx((1 - a) * 2 + a * 10)
    assert spike["ratr"] == pytest.approx(6.5)  # 0.65 × 10 > EWMA
    assert ratr.alpha("1h") == pytest.approx(1 / 14)


def test_rho_ratios():
    assert ratr.rho_micro(70, 260) == pytest.approx(70 / (260 / math.sqrt(15)))
    assert ratr.rho_macro(None, 5) is None


@pytest.mark.parametrize("r1,r5,r15,rev,want", [
    (70, 150, 260, False, 175.5),   # 方案表格：正常趋势全共振
    (85, 180, 310, True, 165.6),    # 逆宏观吸收反转
    (160, 340, 580, True, 312.4),   # 高波动原子反手
    (45, 95, 170, False, 140.0),    # 低波压缩：被手续费下界 2 × 0.07% × 价格 托住
])
def test_mm_stop_matches_spec_table(r1, r5, r15, rev, want):
    ms = ratr.mm_stop(100_000, r1, r5, r15, 0.0007, reversal=rev)
    assert ms["d_stop"] == pytest.approx(want, abs=0.1)


def test_spec_leverage_example_and_caps():
    lev = ratr.spec_leverage(100_000, 175.5, 1.2, major=True)
    assert lev["l_eff"] == pytest.approx(3.42, abs=0.01)
    tight = ratr.spec_leverage(100_000, 20, 1.25, major=False)
    assert tight["l_eff"] == 4.0  # 山寨 4 倍硬上限


def test_trailing_stages_only_tighten():
    kw = dict(side="long", entry=100.0, R=4.0, r5=1.0, r1=0.4, c_rt=0.001)
    s0, st0 = ratr.trail_stop(peak=102.0, cur_stop=96.0, **kw)
    assert (s0, st0) == (96.0, 0)
    s1, st1 = ratr.trail_stop(peak=103.0, cur_stop=96.0, **kw)
    assert st1 == 1 and s1 == pytest.approx(100 * 1.0012)
    s2, st2 = ratr.trail_stop(peak=106.0, cur_stop=s1, **kw)
    assert st2 == 2 and s2 == pytest.approx(106 - 1.1)
    s3, st3 = ratr.trail_stop(peak=111.0, cur_stop=s2, **kw)
    assert st3 == 3 and s3 == pytest.approx(111 - 0.34)
    back, _ = ratr.trail_stop(peak=103.0, cur_stop=s3, **kw)  # 峰值回落不会把止损放松
    assert back == s3
    sh, _ = ratr.trail_stop(side="short", entry=100.0, R=4.0, peak=94.0, cur_stop=104.0, r5=1.0, r1=0.4, c_rt=0.001)
    assert sh == pytest.approx(94 + 1.1)


# ------------------------------------------------------------------ 熔断
def test_l2_pin_guard_from_10s_move_and_release():
    t = 1_000_000.0
    shield.on_ticker("okx", "BTCUSDT", 100_000, None, None, None, now=t)
    shield.on_ticker("okx", "BTCUSDT", 101_000, None, None, None, now=t + 5)  # 1% < 1.5%
    assert not shield.symbol_levels("okx", "BTCUSDT", now=t + 5)
    shield.on_ticker("okx", "BTCUSDT", 101_700, None, None, None, now=t + 8)  # 1.7%
    lv = shield.symbol_levels("okx", "BTCUSDT", now=t + 9)
    assert [x["level"] for x in lv] == ["L2"]
    assert not shield.symbol_levels("okx", "BTCUSDT", now=t + 8 + 121)
    shield.on_ticker("okx", "DOGEUSDT", 1.0, None, None, None, now=t)
    shield.on_ticker("okx", "DOGEUSDT", 1.02, None, None, None, now=t + 3)  # 山寨阈值 3%
    assert not shield.symbol_levels("okx", "DOGEUSDT", now=t + 3)


def test_l2_from_rho_micro_snapshot():
    snap = {"rho_micro": 3.1, "r": {"15m": 100}, "tf": {"1m": {"range_live": 50}}}
    assert shield.symbol_levels("okx", "ETHUSDT", snap, now=10.0)[0]["level"] == "L2"
    snap = {"rho_micro": 1.0, "r": {"15m": 100}, "tf": {"1m": {"range_live": 350}}}
    assert shield.symbol_levels("okx", "SOLUSDT", snap, now=10.0)[0]["level"] == "L2"


def test_l1_spread_blowout_needs_history():
    t = 0.0
    for i in range(70):
        shield.on_ticker("okx", "BTCUSDT", 100.0, 99.99, 100.01, None, now=t + i * 5)
    assert not shield.symbol_levels("okx", "BTCUSDT", now=t + 350)
    shield.on_ticker("okx", "BTCUSDT", 100.0, 99.9, 100.1, None, now=t + 351)  # 价差 10 倍
    assert [x["level"] for x in shield.symbol_levels("okx", "BTCUSDT", now=t + 352)] == ["L1"]


def test_l4_basis_and_latency():
    from qtw.market.base import Quote
    t = 5_000.0
    q = Quote(venue="OKX", symbol="BTCUSDT", market="perp", price=100.0, kind="mark",
              ts=datetime.now(timezone.utc), data_source="okx_public_ws", source_host="x")
    shield.on_quote(q, now=t)
    shield.on_ticker("okx", "BTCUSDT", 100.6, None, None, None, now=t + 1)  # 基差 0.6% > 0.5%
    assert [x["level"] for x in shield.symbol_levels("okx", "BTCUSDT", now=t + 1)] == ["L4"]
    for i in range(3):
        shield.on_ticker("okx", "ETHUSDT", 3000, None, None, int((t + 10 + i - 2.5) * 1000), now=t + 10 + i)
    assert "延迟" in shield.symbol_levels("okx", "ETHUSDT", now=t + 13)[0]["why"]


def _close_fill(bk, sym, side, reason, pnl, when):
    bk.conn.execute("INSERT INTO paper_fills(time,symbol,market,side,action,qty,price,price_kind,notional_usdt,fee_usdt,"
                    "realized_pnl_usdt,reason,mode,venue,data_source,price_time) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (when, sym, "perp", side, "close", 1, 100, "mark", 100, 0, pnl, reason, "paper", "okx", "", when))
    bk.conn.commit()


def _iso(dt):
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def test_l3_three_losing_stops_cooldown(bk):  # noqa: F811
    now = datetime.now(timezone.utc)
    for i, m in enumerate((20, 12, 5)):
        _close_fill(bk, f"S{i}USDT", "sell", "ATR止损", -5, _iso(now - timedelta(minutes=m)))
    lv = shield.bot_levels(bk, now.timestamp())
    assert lv and lv[0]["name"] == "连亏冷却" and 0 < lv[0]["left"] <= 1800


def test_l3_back_and_forth_stops(bk):  # noqa: F811
    now = datetime.now(timezone.utc)
    _close_fill(bk, "XUSDT", "sell", "ATR止损", -5, _iso(now - timedelta(minutes=10)))
    _close_fill(bk, "XUSDT", "buy", "ATR止损", -5, _iso(now - timedelta(minutes=2)))
    assert "来回" in shield.bot_levels(bk, now.timestamp())[0]["why"]
    # 盈利的移动止损不算
    _close_fill(bk, "YUSDT", "sell", "移动止损", 5, _iso(now - timedelta(minutes=1)))


def test_l3_daily_drawdown_lock(bk):  # noqa: F811
    now = datetime.now(timezone.utc)
    y = _iso(now.replace(hour=0, minute=0, second=0) - timedelta(minutes=5))
    bk.conn.execute("INSERT INTO paper_ledger(time,equity_usdt,realized_usdt,unrealized_usdt,cash_free_usdt,gross_exposure_usdt,"
                    "net_exposure_usdt,positions,note) VALUES(?,?,?,?,?,?,?,?,?)", (y, 1040, 0, 0, 0, 0, 0, 0, ""))
    bk.conn.commit()
    dd = shield.daily_drawdown(bk, now.timestamp())
    assert dd["now"] == pytest.approx(40 / 1040)
    assert any(x["name"] == "当日回撤锁" for x in shield.bot_levels(bk, now.timestamp()))


def test_size_mult_tables():
    up = {"macro_dir": {"1d": 1, "1h": 1}, "rho_macro": 1.0}
    assert shield.size_mult(side="long", snap=up, dd=0, flip=False)["mult"] == pytest.approx(1.2)
    assert shield.size_mult(side="short", snap=up, dd=0, flip=False)["mult"] == pytest.approx(0.5)
    hot = {"macro_dir": {"1d": 1, "1h": -1}, "rho_macro": 2.0}
    assert shield.size_mult(side="long", snap=hot, dd=0.015, flip=True)["mult"] == pytest.approx(0.9 * 0.65 * 0.5 * 0.7)
    assert shield.size_mult(side="long", snap=None, dd=0.03, flip=False)["mult"] == 0


# ------------------------------------------------------------------ 接进引擎
def test_breaker_blocks_entry_but_not_stop(bk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ratr, "snapshot", lambda *a, **k: {"r": {}, "tf": {}})
    c = _cfg(band=0)
    c["venue"] = "okx"
    st = {"row": _row(-1, "2026-11-10T12:00:00Z"), "px": 100.0}
    _drive(monkeypatch, st)
    t = __import__("time").time()
    shield.on_ticker("okx", "XUSDT", 100.0, None, None, None, now=t - 4)
    shield.on_ticker("okx", "XUSDT", 104.0, None, None, None, now=t - 2)
    out = engine.run_cycle(c)
    assert "XUSDT" not in bk.positions and out["shield"]["XUSDT"] == ["L2 插针保护"]
    c["strategy"]["breakers"] = False
    engine.run_cycle(c)
    assert bk.positions["XUSDT"].side == "short"
    c["strategy"]["breakers"] = True
    st["px"] = 200.0  # 熔断中止损照常
    engine.poll_stops(c)
    assert "XUSDT" not in bk.positions and bk.fills()[-1]["reason"] == "ATR止损"


def test_trailing_moves_stop_to_breakeven_then_exits(bk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ratr, "snapshot", lambda *a, **k: {"r": {}, "tf": {}})
    c = _cfg(band=0)
    c["strategy"]["trailing"] = True
    st = {"row": _row(-1, "2026-11-10T12:00:00Z", atr=2.0), "px": 100.0}
    _drive(monkeypatch, st)
    engine.run_cycle(c)
    p = bk.positions["XUSDT"]
    R = p.stop_price - p.entry_price
    st["px"] = 100.0 - 0.8 * R  # 浮盈 0.8R → 保本
    engine.poll_stops(c)
    be = 100.0 * (1 - (2 * bk.fee_for("perp") + 0.0002))
    assert bk.positions["XUSDT"].stop_price == pytest.approx(be)
    st["px"] = be + 0.01
    engine.poll_stops(c)
    assert "XUSDT" not in bk.positions and bk.fills()[-1]["reason"] == "移动止损"


def test_micro_stop_mode_uses_realtime_atr(bk, monkeypatch):  # noqa: F811
    monkeypatch.setattr(ratr, "snapshot", lambda *a, **k: {"r": {"1m": 0.1, "5m": 0.2, "15m": 0.5}, "tf": {}})
    c = _cfg(band=0)
    c["strategy"]["stop_mode"] = "micro"
    _drive(monkeypatch, {"row": _row(-1, "2026-11-10T12:00:00Z"), "px": 100.0})
    engine.run_cycle(c)
    p = bk.positions["XUSDT"]
    ms = ratr.mm_stop(100.0, 0.1, 0.2, 0.5, 2 * bk.fee_for("perp"))
    assert p.stop_price == pytest.approx(100.0 + ms["d_stop"])
    assert p.qty * 100.0 <= 1000 * 0.2 + 1e-6  # 止损很近也不会突破单币 20%


def test_settings_validate_shield_switches():
    s = copy.deepcopy(S.DEFAULTS)
    s["strategy"]["stop_mode"] = "x"
    with pytest.raises(ValueError):
        S.validate(s)
    s["strategy"]["stop_mode"] = "micro"
    s["strategy"]["trailing"] = 1
    v = S.validate(s)
    assert v["strategy"]["trailing"] is True and v["strategy"]["breakers"] is True and v["live"]["ioc_open"] is False


# ------------------------------------------------------------------ 实盘限价 IOC 开仓
def test_ioc_open_caps_price_and_rounds_conservatively():
    spec = {"ct_val": 0.01, "lot_sz": 0.01, "tick_sz": 0.1, "ioc_cap": 0.0005}
    p = order_payload("BTCUSDT", "perp", "open_long", 0.5, 100_000.0, spec)
    assert p["ordType"] == "ioc" and p["px"] == "100050.0"
    p = order_payload("ETHUSDT", "perp", "open_short", 1, 3000.07, {"ct_val": 0.1, "lot_sz": 1, "tick_sz": 0.01, "ioc_cap": 0.001})
    assert p["px"] == "2997.07" and float(p["px"]) >= 3000.07 * 0.999
    close = order_payload("ETHUSDT", "perp", "close_short", 1, 3000.0, {"ct_val": 0.1, "lot_sz": 1, "tick_sz": 0.01, "ioc_cap": 0.001})
    assert close["ordType"] == "market" and close["reduceOnly"] is True  # 平仓保持市价，保证出场
    _, g = order_request("BTCUSDT", "perp", "open_short", 0.5, 100_000.0, {"ct_val": 0.0001, "tick_sz": 0.1, "ioc_cap": 0.0005})
    assert g["price"] == "99950.0" and g["tif"] == "ioc"
    _, g = order_request("BTCUSDT", "perp", "open_long", 0.5, 100_000.0, {"ct_val": 0.0001})
    assert g["price"] == "0"  # 没开限价开仓：和以前一样市价


def test_shield_api(monkeypatch):
    from fastapi.testclient import TestClient
    from qtw.app import app
    c = TestClient(app)
    r = c.get("/api/shield?bot=main")
    assert r.status_code == 200
    d = r.json()["data"] if "data" in r.json() else r.json()
    assert "account" in d and "switches" in d and d["switches"]["breakers"] is True
    assert c.get("/api/shield?bot=nope").status_code == 404


def test_daily_drawdown_ignores_days_old_start(bk):  # noqa: F811
    now = datetime.now(timezone.utc)
    old = _iso(now - timedelta(days=3))
    bk.conn.execute("INSERT INTO paper_ledger(time,equity_usdt,realized_usdt,unrealized_usdt,cash_free_usdt,gross_exposure_usdt,"
                    "net_exposure_usdt,positions,note) VALUES(?,?,?,?,?,?,?,?,?)", (old, 1200, 0, 0, 0, 0, 0, 0, ""))
    bk.conn.commit()
    assert shield.daily_drawdown(bk, now.timestamp())["now"] == 0  # 3 天前的净值不算今天的回撤
