"""自动调参（走步验证）。

行情在变，固定参数不一定一直合适；但"拿最近的数据挑最好的参数"很容易过拟合（挑出来的只是碰巧赚钱的）。
所以这里每次都做一遍走步验证：

1. 在当前参数附近列出一小组候选参数（含当前参数）；
2. 每组候选在同一段官方历史行情上回测（信号只用已收盘 K 线，没有前视）；
3. 把这段时间切成前 70%（训练段）和后 30%（检验段）；
4. 只按 **训练段** 成绩（收益 − 0.5 × 最大回撤）挑出最好的一组；
5. 只有它在 **检验段**（挑选时没看过的数据）也赚钱、并且比当前参数至少好 MARGIN，才换参数；否则保持不变。

风控上限（每笔风险、单币上限、总仓位、1 倍杠杆）不参与调整，永远是固定的硬限制。
实盘开启时，主策略只给出建议，不自动改参数。
"""
from __future__ import annotations

import copy
import itertools
import json
import logging
import threading
import time

import numpy as np

from . import settings as S
from .paths import DATA_DIR
from .timeutil import iso, sh, utcnow

log = logging.getLogger(__name__)

TRAIN_FRAC = 0.7
MARGIN = 0.005  # 检验段得分至少比当前参数高 0.5 个百分点才换
DD_WEIGHT = 0.5
GRID_MA = {"fast_ma": [20, 30, 50], "slow_ma": [100, 150, 200], "atr_stop_mult": [2.0, 3.0]}
GRID_FLOW = {"flow_entry": [0.5, 0.65, 0.8], "flow_min_agree": [0.6, 0.75, 0.9], "flow_smooth": [6, 12]}
LABEL = {"fast_ma": "快均线", "slow_ma": "慢均线", "atr_stop_mult": "止损距离（ATR 倍数）",
         "flow_entry": "开仓线", "flow_min_agree": "周期一致度", "flow_smooth": "平滑"}

_lock = threading.Lock()
_running: dict[str, float] = {}


def _path(bot: str):
    return DATA_DIR / f"tune_{bot}.json"


def report(bot: str) -> dict | None:
    p = _path(bot)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def status(bot: str) -> dict:
    return {"running": bot in _running, "started": _running.get(bot), "report": report(bot)}


def grid(kind: str, st: dict) -> list[dict]:
    g = GRID_FLOW if kind == "taker_flow" else GRID_MA
    keys = list(g)
    cur = {k: st.get(k) for k in keys}
    out = [cur]
    for vals in itertools.product(*(g[k] for k in keys)):
        c = dict(zip(keys, vals))
        if kind != "taker_flow" and c["slow_ma"] < 2 * c["fast_ma"]:
            continue
        if c != cur:
            out.append(c)
    return out


def split_metrics(equity: np.ndarray, frac: float = TRAIN_FRAC) -> dict:
    e = np.asarray(equity, dtype=float)
    e = e[np.isfinite(e)]
    if len(e) < 10:
        raise ValueError("资金曲线太短，无法切分训练 / 检验段")
    c = int(len(e) * frac)

    def seg(a):
        ret = float(a[-1] / a[0] - 1)
        dd = float(np.max(1 - a / np.maximum.accumulate(a)))
        return ret, dd

    tr, trd = seg(e[: c + 1])
    te, ted = seg(e[c:])
    return {"train_return": tr, "train_dd": trd, "train_score": tr - DD_WEIGHT * trd,
            "test_return": te, "test_dd": ted, "test_score": te - DD_WEIGHT * ted, "total_return": float(e[-1] / e[0] - 1)}


def decide(rows: list[dict]) -> tuple[dict | None, dict, str]:
    """rows[0] 是当前参数。返回 (要换成的那组或 None, 训练段最好的那组, 原因)。"""
    ok = [r for r in rows if "error" not in r]
    cur = rows[0]
    if "error" in cur:
        return None, cur, f"当前参数回测失败：{cur['error']}"
    best = max(ok, key=lambda r: r["train_score"])
    if best is cur or best["params"] == cur["params"]:
        return None, best, "当前参数在训练段就是最好的，保持不变"
    if best["test_return"] <= 0:
        return None, best, f"训练段最好的一组在检验段亏损（{best['test_return']:+.2%}），说明只是碰巧，保持不变"
    if best["test_score"] < cur["test_score"] + MARGIN:
        return None, best, f"训练段最好的一组在检验段没有明显好于当前参数（{best['test_score']:+.2%} vs {cur['test_score']:+.2%}），保持不变"
    return best, best, f"训练段最好的一组在检验段也更好（{best['test_score']:+.2%} vs 当前 {cur['test_score']:+.2%}），换用它"


def _bt_cfg(base: dict, bot: str, params: dict) -> dict:
    c = S.bot_cfg(base, bot)
    c = {k: copy.deepcopy(v) for k, v in c.items() if not k.startswith("_")}
    c["bots"] = {}
    c["strategy"].update(params)
    return S.validate(c)


def _evaluate(base: dict, bot: str, cands: list[dict]) -> tuple[list[dict], dict]:
    cfg = S.bot_cfg(base, bot)
    st = cfg["strategy"]
    rows, meta = [], {}
    if st.get("kind") == "taker_flow":
        from . import flow
        meta = {"data": "Gate 永续 5m K 线 + 主动买卖量，最近 30 天"}
        for p in cands:
            try:
                res = flow.backtest(_bt_cfg(base, bot, p), 30)
                rows.append({"params": p, **split_metrics(res["equity"]["equity"].to_numpy()), "trades": int(len(res["trades"]))})
            except Exception as e:  # noqa: BLE001 —— 单组失败照实记录
                rows.append({"params": p, "error": str(e)[:200]})
        return rows, meta
    from .backtest import run_backtest
    from .market import cache as mcache
    bars = 1500
    frames, errs = mcache.many(cfg["venue"], cfg["symbols"], st["interval"], bars)
    if not frames["spot"] or not frames["perp"]:
        raise RuntimeError(f"官方行情获取失败：{errs}")
    meta = {"data": f"{cfg['venue'].upper()} {st['interval']} K 线 {bars} 根 · {len(frames['perp'])} 个币"}
    for p in cands:
        try:
            res = run_backtest(frames, _bt_cfg(base, bot, p))
            rows.append({"params": p, **split_metrics(res["equity"]["equity"].to_numpy()), "trades": int(res["summary"].get("closed_trades") or 0)})
        except Exception as e:  # noqa: BLE001
            rows.append({"params": p, "error": str(e)[:200]})
    return rows, meta


def run(bot: str, apply: bool = True, reason: str = "") -> dict:
    """跑一次走步验证调参。apply=True 且通过检验时写入设置。同一时间只跑一个。"""
    if not _lock.acquire(blocking=False):
        raise RuntimeError("已有自动调参在运行，请稍后再试")
    _running[bot] = time.time()
    t0 = time.time()
    try:
        base = S.load()
        cfg = S.bot_cfg(base, bot)
        kind = cfg["strategy"].get("kind", "dual_ma")
        cands = grid(kind, cfg["strategy"])
        rows, meta = _evaluate(base, bot, cands)
        pick, best, why = decide(rows)
        applied = False
        if pick and apply:
            if bot == "main" and S.live_armed(base):
                why += "；但实盘已开启，主策略只给建议，不自动改参数"
            else:
                patch = {"strategy": pick["params"]} if bot == "main" else {"bots": {bot: {"strategy": pick["params"]}}}
                S.update(patch)
                applied = True
        now = utcnow()
        prev = report(bot) or {}
        hist = ([{"time": iso(now), "time_sh": sh(now), "applied": applied, "params": pick["params"] if applied else None, "reason": why}]
                + (prev.get("history") or []))[:20]
        out = {"bot": bot, "kind": kind, "time": iso(now), "time_sh": sh(now), "seconds": round(time.time() - t0, 1),
               "trigger": reason or "手动", "current": rows[0], "best": best, "applied": applied, "picked": pick,
               "reason": why, "rows": sorted([r for r in rows if "error" not in r], key=lambda r: -r["train_score"]),
               "errors": [r for r in rows if "error" in r], "labels": {k: LABEL[k] for k in rows[0]["params"]},
               "train_frac": TRAIN_FRAC, "margin": MARGIN, **meta, "history": hist}
        _path(bot).write_text(json.dumps(out, ensure_ascii=False, default=float), encoding="utf-8")
        log.info("autotune %s: %s", bot, why)
        return out
    finally:
        _running.pop(bot, None)
        _lock.release()


def start(bot: str, reason: str = "手动") -> bool:
    """后台跑一次；已经在跑就返回 False。"""
    if _lock.locked():
        return False
    threading.Thread(target=lambda: _safe(bot, reason), name=f"qtw-tune-{bot}", daemon=True).start()
    return True


def _safe(bot: str, reason: str) -> None:
    try:
        run(bot, apply=True, reason=reason)
    except Exception as e:  # noqa: BLE001
        log.warning("autotune %s failed: %s", bot, e)
        now = utcnow()
        prev = report(bot) or {}
        prev.update(error=str(e)[:300], error_time_sh=sh(now))
        try:
            _path(bot).write_text(json.dumps(prev, ensure_ascii=False, default=float), encoding="utf-8")
        except OSError:
            pass


def due(cfg: dict, bot: str) -> bool:
    at = cfg.get("autotune") or {}
    if not (at.get("bots") or {}).get(bot):
        return False
    r = report(bot)
    if not r or not r.get("time"):
        return True
    from datetime import datetime
    try:
        last = datetime.fromisoformat(r["time"])
    except ValueError:
        return True
    return (utcnow() - last).total_seconds() >= float(at.get("every_hours", 24)) * 3600
