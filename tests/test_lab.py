"""风控实验室：逐分钟实时 ATR 与实盘公式一致、单笔回放的成交规则、熔断推迟 / 跳过、总仓位上限。"""
import numpy as np
import pandas as pd
import pytest

from qtw import lab, ratr

MIN = 60_000


def _walk(n=3000, seed=1, start=1_700_000_040_000 // MIN * MIN, vol=0.001):
    rng = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(rng.normal(0, vol, n)))
    o = np.r_[100, c[:-1]]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, vol / 2, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, vol / 2, n)))
    t = start + np.arange(n, dtype=np.int64) * MIN
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "qv": np.full(n, np.nan)}


@pytest.mark.parametrize("size,iv", [(5, "5m"), (15, "15m"), (60, "1h")])
def test_bucket_ratr_matches_live_formula(size, iv):
    d = _walk()
    bk = lab.bucket_ratr(d["t"], d["h"], d["l"], d["c"], size * MIN, ratr.alpha(iv))
    for j in (1500, 1503, 2222, 2999):
        g = bk["gid"][j]
        df = pd.DataFrame({"t": d["t"], "h": d["h"], "l": d["l"], "c": d["c"], "g": bk["gid"]})
        closed = df[df.g < g].groupby("g").agg(high=("h", "max"), low=("l", "min"), close=("c", "last"))
        cur = df[(df.g == g) & (df.index <= j)]
        want = ratr.ratr_from(closed, iv, {"high": cur.h.max(), "low": cur.l.min()})["ratr"]
        assert bk["r"][j] == pytest.approx(want, rel=1e-9)


def _meta(**kw):
    return {"fee": 0.0005, "max_risk": 0.05, "max_weight": 0.2, "tp_r": 0.0, **kw}


def _ctx(E0=10_000.0):
    return {"E0": E0, "slip": 0.0, "events": [], "open": []}


def _flat(n=600, px=100.0, start=1_700_000_040_000 // MIN * MIN):
    t = start + np.arange(n, dtype=np.int64) * MIN
    o = np.full(n, px)
    return {"t": t, "o": o.copy(), "h": o + 0.05, "l": o - 0.05, "c": o.copy(), "qv": np.full(n, np.nan)}


def _trade(d, **kw):
    tr = {"symbol": "XUSDT", "side": "long", "dir": 1, "entry_ms": int(d["t"][100]), "entry_price": 100.0, "stop_dist": 2.0,
          "w": 0.2, "exit_ms": int(d["t"][400]), "exit_limit_ms": int(d["t"][400]), "exit_price": None, "reason": "信号反转",
          "stop_kind": False, "status": "closed", "bar_ret": 0.0, "flip": False}
    tr.update(kw)
    return tr


def test_signal_exit_at_open_and_fees():
    d = _flat()
    d["o"][400] = 103.0
    f = lab.features(d)
    r = lab.simulate(_trade(d), f, np.zeros(len(d["t"]), bool), {}, _meta(), _ctx())
    assert r["exit"] == 103.0 and r["reason"] == "信号反转"
    qty = 2000 / 100
    assert r["pnl"] == pytest.approx(qty * 3 - 0.0005 * qty * (100 + 103))


def test_stop_fill_and_gap():
    d = _flat()
    d["l"][200] = 97.5  # 触及 98 止损
    f = lab.features(d)
    r = lab.simulate(_trade(d), f, np.zeros(len(d["t"]), bool), {}, _meta(), _ctx())
    assert r["exit"] == 98.0 and r["reason"] == "止损"
    d["o"][200], d["l"][200] = 96.0, 95.0  # 跳空：按开盘价
    f = lab.features(d)
    r = lab.simulate(_trade(d), f, np.zeros(len(d["t"]), bool), {}, _meta(), _ctx())
    assert r["exit"] == 96.0


def test_trailing_locks_breakeven():
    d = _flat()
    for k in ("o", "c"):
        d[k][140:400] = 101.0
    d["h"][140:400], d["l"][140:400] = 101.05, 100.95
    d["h"][150] = 101.6  # 0.8R
    d["l"][160] = 100.05  # 回落到保本线下方（开盘 101 在线上方 → 按保本价成交）
    f = lab.features(d)
    r = lab.simulate(_trade(d), f, np.zeros(len(d["t"]), bool), {"trailing": True}, _meta(), _ctx())
    assert r["reason"] == "移动止损" and r["exit"] == pytest.approx(100 * (1 + 0.001 + 0.0002))
    base = lab.simulate(_trade(d), f, np.zeros(len(d["t"]), bool), {}, _meta(), _ctx())
    assert base["reason"] == "信号反转"


def test_breakers_delay_then_skip():
    d = _flat()
    f = lab.features(d)
    pins = np.zeros(len(d["t"]), bool)
    pins[98:105] = True
    r = lab.simulate(_trade(d), f, pins, {"breakers": True}, _meta(), _ctx())
    assert r["delay_min"] == 7 and r["entry_ms"] == int(d["t"][107])
    pins[98:420] = True
    r = lab.simulate(_trade(d), f, pins, {"breakers": True}, _meta(), _ctx())
    assert r["skipped"] and r["why"] == "L2 插针"


def test_gross_cap_scales_new_trade():
    d = _flat()
    f = lab.features(d)
    ctx = _ctx()
    ctx["open"] = [(int(d["t"][500]), 9_500.0, 0.0)]
    pins = np.zeros(len(d["t"]), bool)
    tr = _trade(d, w=0.1, stop_dist=50.0, entry_ms=int(d["t"][300]))  # 原回测按 5% 风险定的仓：w0 = 0.1
    # 基线：原回测开得了的仓位照开（不因回放里的盯市差别漏单）
    assert lab.simulate(tr, f, pins, {}, _meta(), ctx)["notional"] == pytest.approx(1_000)
    # 毫米级止损更近 → 想放大到 0.2，但多出来的部分受 1 倍总仓位约束
    r = lab.simulate(tr, f, pins, {"micro": True}, _meta(), ctx)
    assert r["notional"] == pytest.approx(1_000)
    ctx["open"] = []
    assert lab.simulate(tr, f, pins, {"micro": True}, _meta(), ctx)["notional"] == pytest.approx(2_000)


def test_l3_rules():
    E0, t = 10_000.0, 1_700_000_000_000
    ev = [(t + k * 600_000, f"S{k}", "sell", True, -10.0) for k in range(3)]
    assert lab._l3_blocked(ev, t + 1_300_000, E0) == "cool"
    assert lab._l3_blocked(ev[:2], t + 1_300_000, E0) == ""
    big = [(t, "A", "sell", False, -300.0)]
    assert lab._l3_blocked(big, t + 1000, E0) == "day"


def test_verdict_strict():
    b = {"id": "base", "return": 0.1, "max_drawdown": -0.2, "half1": 0.05, "half2": 0.05, "stress": {"0bp": {"return": 0.1}, "3bp": {"return": 0.08}}}
    good = {"id": "x", "return": 0.12, "max_drawdown": -0.18, "half1": 0.06, "half2": 0.06, "stress": {"0bp": {"return": 0.12}, "3bp": {"return": 0.09}}}
    assert lab.verdict(good, b).startswith("有帮助")
    lucky = {**good, "half1": 0.01, "half2": 0.11}
    assert lab.verdict(lucky, b).startswith("不稳定")
    safer = {**good, "return": 0.098, "max_drawdown": -0.1, "half1": 0.04, "half2": 0.058}
    assert lab.verdict(safer, b).startswith("降回撤")
    noise = {**good, "return": 0.102, "max_drawdown": -0.198, "half1": 0.051, "half2": 0.051}
    assert lab.verdict(noise, b).startswith("差别不大")
    worse = {**good, "return": 0.05, "max_drawdown": -0.21}
    assert lab.verdict(worse, b).startswith("没有帮助")


def test_lab_api_validation():
    from fastapi.testclient import TestClient
    from qtw.app import app
    c = TestClient(app)
    assert c.post("/api/lab?bot=main&days=7").status_code == 400
    assert c.post("/api/lab?bot=main&days=30").status_code == 400
    assert c.get("/api/lab?bot=main").json()["day_options"] == [90, 180, 300]
    assert c.get("/api/lab?bot=nope").status_code == 404
    r = c.get("/api/lab?bot=main")
    assert r.status_code == 200


def test_minutes_merge_dedup_and_gaps():
    from qtw import minutes as MN
    rows = [[str(1_700_000_000_000 + k * MIN), "1", "2", "0.5", "1.5", "0", "0", "100", "1"] for k in (0, 1, 3)]
    d = MN._merge(None, rows)
    d = MN._merge(d, rows[:1])  # 重复的不会重复存
    assert len(d["t"]) == 3 and MN.gaps(d) == {"bars": 3, "missing": 1, "longest_gap_min": 1}


def test_leveraged_gap_through_liquidation_loses_margin():
    d = _flat()
    d["o"][200:] = 85.0  # 第 200 分钟开盘直接跳空 −15%，越过 10 倍逐仓的强平价 90.5
    d["h"][200:], d["l"][200:], d["c"][200:] = 85.05, 84.95, 85.0
    f = lab.features(d)
    meta = _meta(lev={"lo": 10.0, "hi": 100.0, "buf": 2.0, "mmr": 0.005}, max_total_risk=0.2)
    tr = _trade(d, w=0.5, stop_dist=6.0, lev=10.0, exit_ms=int(d["t"][400]), exit_limit_ms=int(d["t"][400]))
    r = lab.simulate(tr, f, np.zeros(len(d["t"]), bool), {}, meta, _ctx())
    assert r["reason"] == "强平" and r["exit"] == pytest.approx(90.0)  # 破产价 100 × (1 − 1/10)
    assert r["pnl"] == pytest.approx(-5_000 / 10 - r["fees"])  # 亏掉整笔保证金 + 手续费
    assert r["margin"] == pytest.approx(500) and r["risk"] == pytest.approx(5_000 * 0.06)
