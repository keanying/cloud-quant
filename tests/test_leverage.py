"""永续逐仓杠杆 10–100 倍（qtw/leverage.py）：选杠杆、止损收紧、强平价、额度预算、回测 / 纸面 / 实盘接线。"""
import copy
import sqlite3

import pytest

from qtw import db, engine, leverage as LV, settings as S
from qtw.backtest import run_backtest
from qtw.live import okx as okx_live
from qtw.paper import PaperBook
from qtw.risk import size
from tests.test_autotrade_realtime import _q, _row, bk  # noqa: F401 — bk 是 fixture
from tests.test_backtest import book

LEV = {"lo": 10.0, "hi": 100.0, "buf": 2.0, "mmr": 0.005}


def _cfg():
    c = copy.deepcopy(S.DEFAULTS)
    c["symbols"] = ["XUSDT"]
    c["strategy"].update(trend_ma=0, short_breaker_bars=0, btc_regime_ma=0, rebalance_band=0)
    return c


def test_defaults_and_validation():
    rk = S.DEFAULTS["risk"]
    assert (rk["leverage_min"], rk["leverage_max"], rk["max_total_risk"]) == (10, 100, 0.20)
    assert rk["max_risk_per_trade"] <= 0.05 and rk["max_gross_exposure"] <= 1.0
    s = S.load()
    s["risk"]["leverage_max"] = 1  # 关闭杠杆 → 下限自动回到 1
    assert S.validate(s)["risk"]["leverage_min"] == 1
    s = S.load()
    s["risk"]["max_total_risk"] = 0.6
    with pytest.raises(ValueError):
        S.validate(s)
    assert LV.params(S.DEFAULTS["risk"], "spot") is None  # 现货永远 1 倍
    assert LV.params(S.DEFAULTS["risk"], "perp", inst_max=50)["hi"] == 50  # 不超过交易所该合约上限


def test_pick_leverage_keeps_liquidation_beyond_stop():
    for sp in (0.001, 0.004, 0.01, 0.02, 0.045, 0.06, 0.12):
        L, sp2 = LV.pick(sp, LEV)
        assert 10 <= L <= 100 and float(L).is_integer()
        liq = 1 / L - LEV["mmr"]
        assert sp2 <= sp and liq >= 1.25 * sp2 - 1e-12
        if 10 < L < 100:
            assert liq >= 2 * sp2 - 1e-12  # 中间段：强平距离 ≥ 2 × 止损距离
    assert LV.pick(0.02, LEV)[0] == 22  # floor(1 / (0.04 + 0.005))
    assert LV.pick(0.0005, LEV)[0] == 100
    L, sp2 = LV.pick(0.12, LEV)  # 止损太宽：10 倍的强平线都放不下 → 收紧止损
    assert L == 10 and sp2 == pytest.approx((0.1 - 0.005) / 1.25)


def test_size_uses_risk_and_margin_caps():
    z = size(side="long", equity=1000, price=100, atr=1.0, max_risk=0.05, max_weight=0.2, atr_mult=2.0, lev=LEV)
    assert z.leverage == 22 and z.stop_pct == pytest.approx(0.02)
    assert z.notional == pytest.approx(1000 * 0.05 / 0.02)  # 单笔风险仍 ≤ 5%
    assert z.risk_usdt == pytest.approx(50)
    assert z.margin == pytest.approx(2500 / 22)
    assert z.liq_price == pytest.approx(100 * (1 - (1 / 22 - 0.005)))
    s = size(side="short", equity=1000, price=100, atr=1.0, max_risk=0.05, max_weight=0.2, atr_mult=2.0, lev=LEV)
    assert s.liq_price > s.stop_price > 100
    z1 = size(side="long", equity=1000, price=100, atr=1.0, max_risk=0.05, max_weight=0.2, atr_mult=2.0)
    assert z1.leverage == 1 and z1.notional == pytest.approx(200) and z1.liq_price == 0  # 不开杠杆：旧规则


def test_allocate_budgets():
    rk = {**S.DEFAULTS["risk"]}
    a = size(side="long", equity=1000, price=100, atr=1.0, max_risk=0.05, max_weight=0.2, atr_mult=2.0, lev=LEV)
    b = size(side="short", equity=1000, price=50, atr=0.5, max_risk=0.05, max_weight=0.2, atr_mult=2.0, lev=LEV)
    full = LV.allocate({"A": a, "B": b}, equity=1000, rk=rk, gross=0, open_margin=0, open_risk=0, fee=0)
    assert full == {"A": pytest.approx(a.notional), "B": pytest.approx(b.notional)}
    # 已有持仓风险 150，总风险上限 200 → 只剩 50，两笔各要 50 → 各缩一半
    half = LV.allocate({"A": a, "B": b}, equity=1000, rk=rk, gross=0, open_margin=0, open_risk=150, fee=0)
    assert half["A"] == pytest.approx(a.notional / 2) and half["B"] == pytest.approx(b.notional / 2)
    # 保证金预算更紧时按保证金缩
    m = LV.allocate({"A": a}, equity=1000, rk=rk, gross=0, open_margin=1000 - a.margin / 4, open_risk=0, fee=0)
    assert m["A"] == pytest.approx(a.notional / 4)
    off = {**rk, "leverage_max": 1}
    assert LV.allocate({"A": a}, equity=1000, rk=off, gross=900, open_margin=0, open_risk=0, fee=0)["A"] == pytest.approx(100)


def test_backtest_leveraged_caps_and_liq_buffer():
    c = S.load()
    c["strategy"]["rebalance_band"] = 0
    r = run_backtest(book(8), c)
    tr, eq = r["trades"], r["equity"]
    assert len(tr) > 0
    peak = eq["equity"].max()
    assert ((tr["leverage"] >= 10) & (tr["leverage"] <= 100)).all()
    margin = tr["notional_usdt"] / tr["leverage"]
    assert (margin <= 0.2 * peak + 1e-6).all()
    sp = (tr["entry_price"] - tr["stop_price"]).abs() / tr["entry_price"]
    lq = (tr["entry_price"] - tr["liq_price"]).abs() / tr["entry_price"]
    assert (lq >= 1.25 * sp - 1e-9).all()  # 止损一定比强平近
    assert (tr["notional_usdt"] * sp <= 0.05 * peak + 1e-6).all()  # 单笔风险 ≤ 5%
    s = r["summary"]
    assert s["leverage_min"] == 10 and s["leverage_max"] == 100 and s["liquidations"] >= 0
    off = copy.deepcopy(c)
    off["risk"]["leverage_max"] = 1
    r1 = run_backtest(book(8), off)
    assert (r1["trades"]["leverage"] == 1).all() and r1["summary"]["liquidations"] == 0


def test_paper_book_stores_leverage_and_migrates(tmp_path):
    p = tmp_path / "old.sqlite"
    con = sqlite3.connect(p)
    con.executescript("""CREATE TABLE paper_positions (
      symbol TEXT PRIMARY KEY, market TEXT NOT NULL, side TEXT NOT NULL, qty REAL NOT NULL,
      entry_price REAL NOT NULL, entry_time TEXT NOT NULL, stop_price REAL NOT NULL,
      mark_price REAL NOT NULL, mark_time TEXT NOT NULL, notional_entry REAL NOT NULL,
      fees_paid REAL NOT NULL, signal_bar TEXT NOT NULL, venue TEXT DEFAULT '', mark_source TEXT DEFAULT '');
      INSERT INTO paper_positions VALUES ('OLDUSDT','perp','long',1,100,'t',90,100,'t',100,0,'b','okx','');""")
    con.close()
    b = PaperBook(1000, 4.0, conn=db.connect(p))
    assert b.positions["OLDUSDT"].leverage == 1.0  # 旧库补列，旧仓按 1 倍
    b.open(symbol="XUSDT", market="perp", side="short", qty=10, price=100, price_kind="mark", stop=102, signal_bar="x",
           reason="t", venue="okx", leverage=20, liq_price=104.5)
    b2 = PaperBook(1000, 4.0, conn=db.connect(p))
    x = b2.positions["XUSDT"]
    assert (x.leverage, x.liq_price) == (20, 104.5)
    assert b2.margin() == pytest.approx(100 + 1000 / 20)
    assert b2.open_risk() == pytest.approx(10 * 2 + 1 * 10)


def test_cycle_opens_leveraged_and_liquidates_at_bankruptcy(bk, monkeypatch):  # noqa: F811
    st = {"row": _row(1, "2026-12-05T00:00:00Z"), "px": 100.0}
    routed = []
    monkeypatch.setattr(engine, "compute_signals", lambda cfg, with_quotes=True: {"rows": [st["row"]], "errors": {}})
    monkeypatch.setattr(engine, "_quote", lambda v, s, m: (st["px"], "mark", _q(s, m, st["px"])))
    monkeypatch.setattr(engine, "_funding_history", lambda v, s: [])
    monkeypatch.setattr(engine, "inst_max_lev", lambda v, s: None)
    monkeypatch.setattr(engine, "_route", lambda cfg, s, m, a, q, p, **kw: routed.append((a, kw.get("lev"))) or "paper_filled")
    c = _cfg()
    sp = 2.0 * c["strategy"]["atr_stop_mult"] / 100  # _row 的 ATR = 2
    L, sp2 = LV.pick(sp, LEV)
    out = engine.run_cycle(c)
    p = bk.positions["XUSDT"]
    assert p.leverage == L and routed == [("open_long", L)]
    assert p.qty * 100 == pytest.approx(1000 * 0.05 / sp2, rel=1e-3)
    assert p.liq_price == pytest.approx(100 * (1 - (1 / L - 0.005)))
    assert any(f"{L:g} 倍逐仓" in e for e in out["events"])
    # 价格跳过强平价 → 按破产价结算，亏掉整笔保证金
    r0, qty = bk.realized, p.qty
    st["px"] = p.liq_price * 0.97
    assert engine.stop_reason(c, bk, p, st["px"]) == "强平"
    engine.run_cycle(c)
    assert "XUSDT" not in bk.positions
    f = bk.fills()[-1]
    assert f["reason"] == "强平" and f["price"] == pytest.approx(100 * (1 - 1 / L))
    assert bk.realized - r0 == pytest.approx(-qty * 100 / L - f["fee_usdt"])


def test_live_set_leverage_uses_chosen_lever():
    assert okx_live.lever_str({"lever": 22.0}) == "22"
    assert okx_live.lever_str(None) == "1"
    assert okx_live.lever_str({"lever": 300}) == "125"


# ---------- 短线 / 长线分组 ----------
def test_horizon_groups_apply_short_risk():
    s = S.load()
    s["risk"].update(max_risk_per_trade=0.05, leverage_min=10, leverage_max=100)
    s["short_risk"] = {"leverage_min": 20, "leverage_max": 50, "max_risk_per_trade": 0.01, "max_total_risk": 0.1}
    assert S.horizon_of(s, "main") == "long" and S.horizon_of(s, "fast") == "short" and S.horizon_of(s, "flow") == "short"
    m, f = S.bot_cfg(s, "main"), S.bot_cfg(s, "fast")
    assert m["_horizon"] == "long" and m["risk"]["max_risk_per_trade"] == 0.05 and m["risk"]["leverage_min"] == 10
    assert f["_horizon"] == "short" and (f["risk"]["max_risk_per_trade"], f["risk"]["leverage_min"], f["risk"]["leverage_max"]) == (0.01, 20, 50)
    s["bots"]["fast"]["risk"] = {"max_risk_per_trade": 0.02}  # 机器人自己的覆盖优先
    assert S.bot_cfg(s, "fast")["risk"]["max_risk_per_trade"] == 0.02
    s["bots"]["fast"]["horizon"] = "long"  # 改归属 → 用长线那组
    assert S.bot_cfg(s, "fast")["risk"]["leverage_min"] == 10
    s["bots"]["fast"].pop("horizon")
    s["bots"]["fast"]["strategy"]["interval"] = "4h"  # 没写归属：按周期，4h = 长线
    assert S.horizon_of(s, "fast") == "long"


def test_short_risk_validation():
    s = S.load()
    s["short_risk"] = {"max_risk_per_trade": 0.08}  # 超过 5%
    with pytest.raises(ValueError, match="短线"):
        S.validate(s)
    s = S.load()
    s["short_risk"] = {"max_weight_per_name": 0.1}  # 只允许四个键
    with pytest.raises(ValueError):
        S.validate(s)
    s = S.load()
    s["bots"]["fast"]["horizon"] = "mid"
    with pytest.raises(ValueError):
        S.validate(s)
    assert set(S.DEFAULTS["short_risk"]) == set(S.HORIZON_KEYS)
    assert S.DEFAULTS["bots"]["fast"]["horizon"] == S.DEFAULTS["bots"]["flow"]["horizon"] == "short"


def test_settings_api_saves_short_risk():
    from fastapi.testclient import TestClient
    from qtw.app import app
    c = TestClient(app)
    r = c.put("/api/settings", json={"short_risk": {"max_risk_per_trade": 0.01, "leverage_max": 50}})
    assert r.status_code == 200, r.text
    s = S.load()
    assert s["short_risk"]["max_risk_per_trade"] == 0.01 and s["short_risk"]["leverage_max"] == 50
    assert S.bot_cfg(s, "fast")["risk"]["leverage_max"] == 50 and S.bot_cfg(s, "main")["risk"]["leverage_max"] == 100
    assert c.put("/api/settings", json={"short_risk": {"max_risk_per_trade": 0.2}}).status_code == 400
    from qtw import app as app_mod
    assert app_mod._bot_summary(s, "main")["horizon"] == "long"  # noqa: SLF001
    f = app_mod._bot_summary(s, "fast")  # noqa: SLF001
    assert f["horizon"] == "short" and f["leverage"] == [10, 50] and f["max_risk_per_trade"] == 0.01
