"""盘口深度熔断 / 滑点预估 / 深度上限 / 滑点记录；实盘三波限价平仓、交易所端兜底止损（全部离线，模拟交易所返回）。"""
import json

import pytest

from qtw import engine, shield
from qtw.live import gate as LG
from qtw.live import guard
from qtw.live import okx as LO
from qtw.risk import Sized

BK = {"bids": [(100.0, 1.0), (99.9, 2.0), (99.8, 5.0)], "asks": [(100.1, 1.0), (100.2, 2.0), (100.3, 5.0)]}


def test_depth_drop_triggers_l1():
    t = 0.0
    for i in range(70):
        shield.on_book("okx", "BTCUSDT", [["100", "50"]] * 5, [["100.1", "50"]] * 5, now=t + i * 5)
    assert not shield.symbol_levels("okx", "BTCUSDT", now=t + 349)
    shield.on_book("okx", "BTCUSDT", [["100", "5"]] * 5, [["100.1", "50"]] * 5, now=t + 350)
    lv = shield.symbol_levels("okx", "BTCUSDT", now=t + 351)
    assert lv[0]["level"] == "L1" and "前 5 档" in lv[0]["why"]


def test_book_uses_contract_value_and_freshness():
    shield._CTVAL[("okx", "ETHUSDT")] = 0.1
    shield.on_book("okx", "ETHUSDT", [["3000", "10"]], [["3000.5", "20"]], now=100.0)
    b = shield.book("okx", "ETHUSDT", now=101.0)
    assert b["bids"] == [(3000.0, 1.0)] and b["asks"] == [(3000.5, 2.0)]
    assert shield.book("okx", "ETHUSDT", now=110.0) is None  # 超过 5 秒不用


def test_slip_estimates_and_caps():
    assert shield.est_slip(BK, "buy", 100.1) == 0
    assert shield.est_slip(BK, "buy", 300) == pytest.approx((300 / (100.1 / 100.1 * 1 + 199.9 / 100.2) - 100.1) / 100.1)
    assert shield.est_slip(BK, "sell", 1e9) == float("inf")
    m = shield.max_notional_within(BK, "buy", 0.0005)
    assert shield.est_slip(BK, "buy", m) <= 0.0005 + 1e-9 and shield.est_slip(BK, "buy", m * 1.01) > 0.0005
    assert shield.depth_cap(BK, "long") == pytest.approx(0.15 * (100 + 199.8 + 499))


def test_book_limits_cap_and_flip_gate(monkeypatch):
    monkeypatch.setattr(shield, "book", lambda v, s: BK)
    z = Sized(1000.0, 10.0, 0.1, 0.02, 98.0, 20.0, "weight")
    z2, why = engine._book_limits("okx", "SOLUSDT", "long", z, False)
    assert not why and z2.capped_by == "depth" and z2.notional == pytest.approx(min(shield.depth_cap(BK, "long"), shield.max_notional_within(BK, "buy", 0.001)))
    assert z2.qty == pytest.approx(z2.notional / 100.0)
    _, why = engine._book_limits("okx", "SOLUSDT", "long", Sized(300.0, 3.0, 0.03, 0.02, 98.0, 6.0, "weight"), True)
    assert "反手" in why  # 300 USDT 吃到第二档，预估滑点 > 0.06%
    monkeypatch.setattr(shield, "book", lambda v, s: None)
    assert engine._book_limits("okx", "SOLUSDT", "long", z, False) == (z, "")


def test_slip_telemetry_cuts_weight():
    for _ in range(4):
        shield.record_slip("okx", "DOGEUSDT", 0.002, "live")
    assert shield.slip_stats("okx", "DOGEUSDT")["mult"] == 1.0  # 少于 5 笔不动
    shield.record_slip("okx", "DOGEUSDT", 0.002, "live")
    assert shield.slip_stats("okx", "DOGEUSDT")["mult"] == 0.7
    for _ in range(10):
        shield.record_slip("okx", "DOGEUSDT", 0.0001, "live")
    st = shield.slip_stats("okx", "DOGEUSDT")
    assert st["n"] == 10 and st["mult"] == 1.0  # 只看最近 10 笔


# ------------------------------------------------------------------ 实盘（模拟交易所）
SPEC = {"ct_val": 0.01, "lot_sz": 0.01, "min_sz": 0.01, "tick_sz": 0.1}
KEYS = {"api_key": "k", "secret": "s", "passphrase": "p"}


def test_okx_close_tiered_waves(monkeypatch):
    monkeypatch.setattr(guard, "require", lambda cfg, ex: None)
    sent = []
    fills = iter(["20", "15", "5"])

    def fake_send(req):
        body = json.loads(req["body"]) if req["body"] else None
        sent.append((req["method"], req["url"], body))
        if req["method"] == "GET":
            return {"code": "0", "data": [{"accFillSz": next(fills), "avgPx": "99.9"}]}
        return {"code": "0", "data": [{"ordId": str(len(sent))}]}
    monkeypatch.setattr(LO, "_send", fake_send)
    t = LO.OkxTrader(KEYS)
    out = t.close_tiered({}, "BTCUSDT", "close_long", 0.5, 100000.0, SPEC, sleep=lambda s: None)
    posts = [b for m, _, b in sent if m == "POST"]
    assert [p["px"] for p in posts[:3]] == ["99880.0", "99750.0", "99500.0"]
    assert all(p["reduceOnly"] and p["side"] == "sell" for p in posts)
    assert [p["sz"] for p in posts] == ["50", "30", "15", "10"] and posts[3]["ordType"] == "market"
    assert out["waves"][-1]["cap"] == "market"


def test_okx_native_stops_and_cancel(monkeypatch):
    monkeypatch.setattr(guard, "require", lambda cfg, ex: None)
    sent = []
    monkeypatch.setattr(LO, "_send", lambda req: sent.append(req) or {"code": "0", "data": [{"algoId": f"a{len(sent)}"}]})
    ids = LO.OkxTrader(KEYS).place_native_stops({}, "BTCUSDT", "short", 0.5, 100000.0, 200.0, SPEC)
    assert ids == ["a1", "a2"]
    p1, p2 = (json.loads(r["body"]) for r in sent)
    assert p1["slTriggerPx"] == "100250.0" and p1["slOrdPx"] == "100500.6" and p1["slTriggerPxType"] == "mark" and p1["side"] == "buy"
    assert p2["slTriggerPx"] == "100360.0" and p2["slOrdPx"] == "-1" and p2["reduceOnly"] is True and p2["sz"] == "50"
    LO.OkxTrader(KEYS).cancel_native_stops({}, "BTCUSDT", ids)
    assert sent[-1]["url"].endswith("/api/v5/trade/cancel-algos") and json.loads(sent[-1]["body"])[0]["algoId"] == "a1"


def test_gate_close_tiered_uses_left(monkeypatch):
    monkeypatch.setattr(guard, "require", lambda cfg, ex: None)
    lefts = iter([30, 0])
    sent = []
    monkeypatch.setattr(LG, "_send", lambda req: sent.append(json.loads(req["body"])) or {"left": next(lefts, 0), "fill_price": "99.9"})
    out = LG.GateTrader(KEYS).close_tiered({}, "BTCUSDT", "close_short", 0.5, 100000.0, {"ct_val": 0.01, "tick_sz": 0.1}, sleep=lambda s: None)
    assert [p["size"] for p in sent] == [50, 30] and sent[0]["price"] == "100120.0" and sent[0]["reduce_only"]
    assert len(out["waves"]) == 2


class FakeTrader:
    def __init__(self):
        self.calls = []

    def place_order(self, cfg, *a):
        self.calls.append(("order", a))
        return {"data": [{"ordId": "1"}]}

    def fill_price(self, res, sym, market):
        return 100.2

    def close_tiered(self, cfg, *a):
        self.calls.append(("tiered", a))
        return {"waves": []}

    def place_native_stops(self, cfg, sym, side, qty, entry, d, spec):
        self.calls.append(("native", (sym, side, round(d, 6))))
        return ["x1", "x2"]

    def cancel_native_stops(self, cfg, sym, ids):
        self.calls.append(("cancel", (sym, tuple(ids))))


def test_route_live_extras(monkeypatch):
    import copy
    from qtw import settings as S
    from qtw.market import base as MB
    cfg = copy.deepcopy(S.DEFAULTS)
    cfg["_bot"] = "main"
    cfg["live"].update(ioc_close=True, native_stops=True)
    ft = FakeTrader()
    monkeypatch.setattr(S, "live_armed", lambda c: True)
    monkeypatch.setattr(guard, "check", lambda c, v: (True, []))
    monkeypatch.setattr(engine, "_trader", lambda c: ft)
    monkeypatch.setattr(engine, "_log_order", lambda c, **kw: None)

    class C:
        def perp_spec(self, s):
            return dict(SPEC)
    monkeypatch.setattr(engine, "get_client", lambda v: C())
    engine._route(cfg, "SOLUSDT", "perp", "open_long", 1.0, 100.0, stop=98.0)
    assert ("native", ("SOLUSDT", "long", 2.0)) in ft.calls
    assert shield.slip_stats(cfg["venue"], "SOLUSDT")["n"] >= 1  # 成交均价 100.2 vs 参考 100 → 记录真实滑点
    engine._route(cfg, "SOLUSDT", "perp", "close_long", 0.5, 101.0, partial=True)
    assert not any(c[0] == "cancel" for c in ft.calls)  # 调仓减仓不撤兜底止损
    engine._route(cfg, "SOLUSDT", "perp", "close_long", 0.5, 101.0)
    assert ("cancel", ("SOLUSDT", ("x1", "x2"))) in ft.calls and ft.calls[-1][0] == "tiered"
