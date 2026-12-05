"""多周期主动买卖量策略（qtw/flow.py）：纯函数与配置校验，不访问网络。"""
import numpy as np
import pandas as pd
import pytest

from qtw import flow
from qtw import settings as S


def _df(tf, buys, sells, start=1_700_000_000_000):
    step = flow.TF_MS[tf]
    return pd.DataFrame({"open_ms": [start + i * step for i in range(len(buys))], "close_ms": [start + (i + 1) * step for i in range(len(buys))],
                         "buy": buys, "sell": sells})


def test_frame_drops_unclosed_buckets():
    now = 1_700_000_000_000 + 2 * flow.TF_MS["5m"] + 1
    rows = [(1_700_000_000_000 + i * flow.TF_MS["5m"], 1.0, 1.0) for i in range(3)]
    df = flow._frame(rows, "5m", now_ms=now)
    assert len(df) == 2 and int(df["close_ms"].max()) <= now


def test_combine_10m_needs_both_halves():
    start = 1_700_000_400_000 // 600_000 * 600_000
    five = _df("5m", [1, 2, 3], [4, 5, 6], start=start)
    ten = flow.combine_10m(five)
    assert len(ten) == 1
    assert ten.iloc[0]["buy"] == 3 and ten.iloc[0]["sell"] == 9 and ten.iloc[0]["close_ms"] - ten.iloc[0]["open_ms"] == 600_000


def test_tf_features_is_causal():
    rng = np.random.default_rng(0)
    b, s = rng.uniform(50, 150, 80), rng.uniform(50, 150, 80)
    full = flow.tf_features(_df("5m", b, s), 3, 20)
    cut = flow.tf_features(_df("5m", b[:60], s[:60]), 3, 20)
    # 截断后的特征与完整数据的前 60 行完全一致（不使用未来桶）
    pd.testing.assert_series_equal(full["c"].iloc[:60].reset_index(drop=True), cut["c"].reset_index(drop=True))
    assert full["c"].dropna().between(-1, 1).all()


def test_align_marks_stale_buckets_missing():
    f = pd.DataFrame({"close_ms": [1_000_000, 1_300_000], "c": [0.5, -0.5]})
    t = [1_000_000, 1_300_000 + 1, 1_300_000 + 2 * flow.TF_MS["5m"] + 120_000]
    out = flow.align({"5m": f}, t)["5m"]
    assert out[0] == 0.5 and out[1] == -0.5 and np.isnan(out[2])


def test_composite_and_agree():
    al = {"5m": np.array([1.0, np.nan]), "1h": np.array([0.5, np.nan]), "1d": np.array([-0.3, 0.2])}
    score, agree, n = flow.composite(al, {"5m": 1, "1h": 1, "1d": 1})
    assert score[0] == pytest.approx(0.4) and agree[0] == pytest.approx(2 / 3) and n[0] == 3
    assert score[1] == pytest.approx(0.2) and n[1] == 1


def test_signals_hysteresis_and_reversal():
    p = {"flow_entry": 0.5, "flow_exit": 0.0, "flow_min_agree": 0.6, "flow_min_tfs": 2}
    score = np.array([0.2, 0.6, 0.3, 0.1, -0.1, -0.7, -0.2, 0.6])
    agree = np.full(len(score), 1.0)
    n = np.full(len(score), 4)
    assert flow.signals(score, agree, n, p).tolist() == [0, 1, 1, 1, 0, -1, -1, 1]
    # 一致度不够 / 可用周期不够都不开仓
    assert flow.signals(np.array([0.9]), np.array([0.5]), np.array([4]), p).tolist() == [0]
    assert flow.signals(np.array([0.9]), np.array([1.0]), np.array([1]), p).tolist() == [0]


def test_live_1m_aggregates_trades_and_drops_first_partial_minute():
    flow._LIVE.clear()
    m0 = 1_700_000_040_000 // 60_000 * 60_000
    flow.on_trade("okx", "BTCUSDT", "buy", 2, m0 + 1_000)           # 第一分钟（不完整，丢弃）
    flow.on_trade("okx", "BTCUSDT", "buy", 3, m0 + 61_000)
    flow.on_trade("okx", "BTCUSDT", "sell", 1, m0 + 62_000)
    flow.on_trade("okx", "BTCUSDT", "sell", 5, m0 + 121_000)        # 第三分钟，未收盘
    df = flow.live_1m("okx", "BTCUSDT", now_ms=m0 + 125_000)
    assert len(df) == 1 and df.iloc[0]["buy"] == 3 and df.iloc[0]["sell"] == 1


def test_flow_bot_defaults_validate_and_stay_disabled():
    s = S.validate(S._merge(S.DEFAULTS, {}))
    b = s["bots"]["flow"]
    assert b["enabled"] is False
    c = S.bot_cfg(s, "flow")
    assert c["strategy"]["kind"] == "taker_flow" and c["strategy"]["interval"] == "5m"
    assert s["strategy"]["kind"] == "dual_ma" and "flow_entry" not in s["strategy"]


def test_flow_validation_rejects_bad_params():
    s = S._merge(S.DEFAULTS, {"bots": {"flow": {"strategy": {"flow_entry": 2}}}})
    with pytest.raises(ValueError, match="入场阈值"):
        S.validate(s)
    s = S._merge(S.DEFAULTS, {"bots": {"flow": {"strategy": {"interval": "1h"}}}})
    with pytest.raises(ValueError, match="5m"):
        S.validate(s)
    s = S._merge(S.DEFAULTS, {"strategy": {"interval": "5m"}})
    with pytest.raises(ValueError, match="5m"):
        S.validate(s)


def test_flow_backtest_api_stores_run(monkeypatch):
    """bot=flow 的回测走 flow.backtest，结果按普通回测一样入库，/api/backtest/latest 能读回。"""
    from fastapi.testclient import TestClient
    from qtw.app import app

    def fake(cfg, days):
        t = ["2026-12-01T00:05:00+00:00", "2026-12-01T00:10:00+00:00"]
        ec = pd.DataFrame({"time": t, "equity": [1000.0, 1001.0], "drawdown": [0.0, 0.0], "gross_exposure": [0.0, 100.0],
                           "net_exposure": [0.0, 100.0], "positions": [0, 1]})
        tr = pd.DataFrame([{"symbol": "BTCUSDT", "market": "perp", "side": "long", "entry_time": t[1], "entry_price": 1.0, "qty": 100.0,
                            "notional_usdt": 100.0, "stop_price": 0.9, "exit_time": None, "exit_price": 1.01, "exit_reason": "",
                            "pnl_usdt": 1.0, "fees_usdt": 0.05, "return_pct": 0.01, "bars_held": 1, "status": "open"}])
        assert days == 3 and cfg["strategy"]["kind"] == "taker_flow" and cfg["strategy"]["flow_entry"] == 0.5
        return {"summary": {"kind": "taker_flow", "venue": "gate", "total_return": 0.001, "start_time": t[0], "end_time": t[1]},
                "equity": ec, "trades": tr, "errors": {}, "provenance": {"data_source": "test", "source_host": "", "fetched_at": t[1]}}

    monkeypatch.setattr(flow, "backtest", fake)
    c = TestClient(app)
    r = c.post("/api/backtest", json={"bot": "flow", "days": 3, "flow_entry": 0.5})
    assert r.status_code == 200, r.text
    j = c.get("/api/backtest/latest").json()
    assert j["summary"]["kind"] == "taker_flow" and len(j["equity"]) == 2 and len(j["trades"]) == 1
    assert c.post("/api/backtest", json={"bot": "flow", "flow_entry": 5}).status_code == 400
