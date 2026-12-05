"""自动调参（qtw/tune.py）：候选网格、训练 / 检验切分、换参数的判定规则。不访问网络。"""
import numpy as np
import pytest

from qtw import settings as S
from qtw import tune


def test_grid_includes_current_first_and_respects_ma_spacing():
    st = {"fast_ma": 50, "slow_ma": 150, "atr_stop_mult": 2.0}
    g = tune.grid("dual_ma", st)
    assert g[0] == st
    assert all(c["slow_ma"] >= 2 * c["fast_ma"] for c in g[1:])
    assert len({tuple(sorted(c.items())) for c in g}) == len(g)
    f = tune.grid("taker_flow", {"flow_entry": 0.65, "flow_min_agree": 0.75, "flow_smooth": 12})
    assert f[0] == {"flow_entry": 0.65, "flow_min_agree": 0.75, "flow_smooth": 12} and len(f) == 18


def test_split_metrics_train_and_test_segments():
    e = np.concatenate([np.linspace(100, 110, 71), np.linspace(110, 99, 30)])
    m = tune.split_metrics(e, 0.7)
    assert m["train_return"] == pytest.approx(0.10)
    assert m["test_return"] == pytest.approx(99 / 110 - 1)
    assert m["test_dd"] == pytest.approx(1 - 99 / 110)
    assert m["total_return"] == pytest.approx(-0.01)


def _r(p, tr, te):
    return {"params": {"x": p}, "train_score": tr, "train_return": tr, "test_score": te, "test_return": te}


def test_decide_only_switches_when_out_of_sample_confirms():
    cur = _r(1, 0.05, 0.02)
    # 训练段最好，但检验段亏损 → 不换
    pick, best, why = tune.decide([cur, _r(2, 0.30, -0.01)])
    assert pick is None and best["params"] == {"x": 2} and "亏损" in why
    # 检验段赚钱但没明显好于当前 → 不换
    pick, _, _ = tune.decide([cur, _r(2, 0.30, 0.022)])
    assert pick is None
    # 检验段也明显更好 → 换
    pick, _, why = tune.decide([cur, _r(2, 0.30, 0.05)])
    assert pick["params"] == {"x": 2} and "换用" in why
    # 当前就是训练段最好 → 不换
    pick, _, _ = tune.decide([_r(1, 0.4, 0.0), _r(2, 0.3, 0.5)])
    assert pick is None
    # 当前参数回测失败 → 不换
    pick, _, why = tune.decide([{"params": {"x": 1}, "error": "boom"}, _r(2, 0.3, 0.5)])
    assert pick is None and "失败" in why


def test_autotune_settings_default_off_and_clamped():
    s = S.validate(S._merge(S.DEFAULTS, {}))
    assert s["autotune"]["bots"] == {"main": False, "fast": False, "flow": False}
    s = S.validate(S._merge(S.DEFAULTS, {"autotune": {"every_hours": 1, "bots": {"main": 1}}}))
    assert s["autotune"]["every_hours"] == 6 and s["autotune"]["bots"]["main"] is True


def test_due_respects_switch(monkeypatch):
    cfg = S.validate(S._merge(S.DEFAULTS, {}))
    assert tune.due(cfg, "main") is False
    cfg["autotune"]["bots"]["main"] = True
    monkeypatch.setattr(tune, "report", lambda bot: None)
    assert tune.due(cfg, "main") is True


def test_candles_rejects_unknown_interval():
    from fastapi.testclient import TestClient
    from qtw.app import app
    r = TestClient(app).get("/api/candles?symbol=BTCUSDT&interval=7m")
    assert r.status_code == 400
