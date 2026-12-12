"""风控实验室：在 OKX 永续 1 分钟官方 K 线上逐分钟回放，检验熔断 / 移动止损 / 毫米级止损 / 动态仓位。

做法（"同一组交易，换不同的风控"）：
1. 用现有回测引擎（qtw/backtest.run_backtest；主动量用 qtw/flow.backtest）在策略周期 K 线上跑出交易清单。
   为了让每笔仓位在持仓期间固定，回放源回测关闭调仓（rebalance_band = 0）。
2. 每笔交易按"开仓时占权益的比例 w"换算到固定本金 E0（不复利），在 1m K 线上从开仓那一分钟逐分钟走到
   原回测的离场时刻：
   * 基线：只用原止损（1m 内最低 / 最高价触及即按止损价成交，跳空按开盘价），信号离场在原离场时刻按该分钟开盘价成交；
   * 各风控只会让仓位更早离场、更晚 / 不开仓、或改变仓位大小，不会让仓位比原回测持有更久，
     所以"止损 / 止盈后锁定同方向、等信号改变"的规则下，交易顺序和原回测一致。
3. 实时 ATR 按 qtw/ratr.py 同一公式逐分钟计算（1m/5m/15m/1h/1d 都由 1m K 线聚合，
   每分钟结束时：已收盘部分做 EWMA，正在走的那根并入一次并与 0.65 × 当前波幅取大）。决策只用到上一分钟结束时已知的数据。
4. 组合约束：开仓时已开仓位的名义合计 + 新仓 ≤ 1 × E0（超出按比例缩小），单笔风险 ≤ 5%、单币 ≤ 20% 同实盘。

近似（如实写在报告里）：
* 10 秒涨跌只能用 1m 振幅代替（更容易触发，偏保守）；L1 盘口、L4 延迟 / 基差没有历史数据，不回放。
* L3 当日回撤只用已实现盈亏；L3、M_dd 只看比当前这笔更早开仓的交易。
* 原回测因总敞口已满而没开的仓，在风控让别的仓更早离场后实盘可能会开；回放不补这些交易。
* 移动止损的峰值用 1m 最高 / 最低价，新止损从下一分钟起生效（实盘每次推送都更新，回放略慢）。
"""
from __future__ import annotations

import json
import math
import threading
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd

from . import leverage as LV
from . import minutes as MN
from . import ratr
from . import settings as S
from .paths import DATA_DIR

MIN = 60_000
H = 3_600_000
D = 86_400_000
WARM_DAYS = 60  # 1d R-ATR / 20 日 EMA 需要的预热

VARIANTS = [
    ("base", "基线（只用原止损）", {}),
    ("breakers", "熔断", {"breakers": True}),
    ("trailing", "移动止损", {"trailing": True}),
    ("micro", "毫米级止损", {"micro": True}),
    ("micro_trail", "毫米级止损 + 移动止损（含 180 秒时间止损）", {"micro": True, "trailing": True}),
    ("dyn", "动态仓位", {"dyn": True}),
    ("all", "全部打开", {"breakers": True, "trailing": True, "micro": True, "dyn": True}),
]


# ------------------------------------------------------------------ 逐分钟实时 ATR
def _ewma_seeded(x: np.ndarray, a: float) -> np.ndarray:
    """与 ratr.ewma_atr 同口径：种子 = 前 n=1/α 个值的均值，之后指数平滑。前 n-1 个为 NaN。"""
    n = max(1, int(round(1 / a)))
    out = np.full(len(x), np.nan)
    if len(x) < n:
        return out
    v = float(np.mean(x[:n]))
    out[n - 1] = v
    b = 1 - a
    for k in range(n, len(x)):
        v = b * v + a * x[k]
        out[k] = v
    return out


def bucket_ratr(t: np.ndarray, h: np.ndarray, l: np.ndarray, c: np.ndarray, size_ms: int, a: float) -> dict:
    """每分钟结束时该周期的 R-ATR、该周期最近一根已收盘 K 线的收盘价序列等。"""
    b = t // size_ms
    start = np.r_[True, b[1:] != b[:-1]]
    gid = np.cumsum(start) - 1
    st = np.flatnonzero(start)
    en = np.r_[st[1:] - 1, len(t) - 1]
    bh, bl, bc = np.maximum.reduceat(h, st), np.minimum.reduceat(l, st), c[en]
    pc = np.r_[np.nan, bc[:-1]]
    tr = np.where(np.isnan(pc), bh - bl, np.maximum(bh - bl, np.maximum(np.abs(bh - pc), np.abs(bl - pc))))
    E = _ewma_seeded(tr, a)
    fh = pd.Series(h).groupby(gid).cummax().to_numpy()
    fl = pd.Series(l).groupby(gid).cummin().to_numpy()
    pcm = pc[gid]
    trl = np.where(np.isnan(pcm), fh - fl, np.maximum(fh - fl, np.maximum(np.abs(fh - pcm), np.abs(fl - pcm))))
    Ep = np.r_[np.nan, E[:-1]][gid]  # 上一根已收盘为止的 EWMA
    ew = (1 - a) * Ep + a * trl
    return {"r": np.maximum(ew, 0.65 * trl), "gid": gid, "bc": bc, "range": fh - fl}


def _macro_sign(closes: np.ndarray, n: int) -> np.ndarray:
    """每根收盘后：收盘价相对 EMA(n) 的方向（不足 n 根为 0）。"""
    e = pd.Series(closes).ewm(span=n, adjust=False).mean().to_numpy()
    s = np.sign(closes - e)
    s[: n - 1] = 0
    return s


def features(d: dict) -> dict:
    t, h, l, c = d["t"], d["h"], d["l"], d["c"]
    f = {"t": t, "o": d["o"], "h": h, "l": l, "c": c}
    for name, size, a in (("1m", MIN, 1 / 7), ("5m", 5 * MIN, 1 / 7), ("15m", 15 * MIN, 1 / 14), ("1h", H, 1 / 14), ("1d", D, 1 / 14)):
        bk = bucket_ratr(t, h, l, c, size, a)
        f["r" + name] = bk["r"]
        if name in ("1h", "1d"):
            sg = _macro_sign(bk["bc"], 24 if name == "1h" else 20)
            f["dir" + name] = np.r_[0.0, sg][bk["gid"]]  # 上一根已收盘的方向（当前这根还没收盘）
    f["rho_micro"] = f["r1m"] / (f["r15m"] / math.sqrt(15))
    f["rho_macro"] = f["r1h"] / (f["r1d"] / math.sqrt(24))
    rng = h - l
    return f | {"rng1m": rng, "move1m": rng / np.where(l > 0, l, np.nan)}


def pin_triggers(f: dict, major: bool) -> np.ndarray:
    """L2 插针触发（以分钟为单位，10 秒涨跌用 1m 振幅代替）。"""
    thr = 0.015 if major else 0.03
    with np.errstate(invalid="ignore"):
        trig = (f["rng1m"] > 3 * f["r15m"]) | (f["rho_micro"] > 2.8) | (f["move1m"] > thr)
    return np.nan_to_num(trig, nan=False).astype(bool)


# ------------------------------------------------------------------ 交易清单
def _ms(x) -> int | None:
    if x is None or (isinstance(x, float) and math.isnan(x)) or x == "":
        return None
    return int(pd.Timestamp(x).value // 1_000_000)


def source_trades(bot: str, days: int, base: dict | None = None, lev_off: bool = False) -> tuple[list[dict], dict]:
    """在策略周期 K 线上跑原回测，返回交易清单（含开仓时占权益比例 w）与回测摘要。"""
    from .market.base import INTERVAL_MS
    base = base or S.load()
    cfg = S.bot_cfg(base, bot)
    st = cfg["strategy"]
    cfg = {**cfg, "strategy": {**st, "rebalance_band": 0}}
    if lev_off:  # 对照组：同一策略按旧的 1 倍规则
        cfg = {**cfg, "risk": {**cfg["risk"], "leverage_min": 1, "leverage_max": 1}}
    st = cfg["strategy"]
    if st.get("kind") == "taker_flow":
        from . import flow
        res = flow.backtest(cfg, min(34, days))
        bar_ms = 5 * MIN
        venue = "gate"
    else:
        from .backtest import run_backtest
        from .market import cache as mcache
        bar_ms = INTERVAL_MS[st["interval"]]
        warm = max(int(st.get("btc_regime_ma", 0) or 0), int(st.get("port_vol_lookback", 0) or 0), int(st["slow_ma"])) + 300
        bars = int(days * D / bar_ms) + warm
        frames, errs = mcache.many(cfg["venue"], cfg["symbols"], st["interval"], bars)
        if not frames["spot"] or not frames["perp"]:
            raise RuntimeError(f"官方行情获取失败：{errs}")
        res = run_backtest(frames, cfg)
        venue = cfg["venue"]
    ec = res["equity"].copy()
    ec["ms"] = [_ms(x) for x in ec["time"]]
    eq_ms, eq_v = ec["ms"].to_numpy(), ec["equity"].to_numpy()
    out = []
    tr = res["trades"]
    for r in tr.to_dict("records"):
        e_ms = _ms(r["entry_time"])
        if e_ms is None:
            continue
        k = int(np.searchsorted(eq_ms, e_ms, side="right")) - 1
        eq = float(eq_v[k]) if k >= 0 else float(cfg["risk"]["starting_equity_usdt"])
        reason = str(r.get("exit_reason") or "")
        status = r.get("status", "closed")
        x_ms = _ms(r.get("exit_time")) if status == "closed" else None
        stop_kind = "止损" in reason or reason in ("止盈", "强平")
        out.append({"symbol": r["symbol"], "side": r["side"], "dir": 1 if r["side"] == "long" else -1, "entry_ms": e_ms,
                    "entry_price": float(r["entry_price"]), "stop_dist": abs(float(r["entry_price"]) - float(r["stop_price"])),
                    "w": float(r["notional_usdt"]) / eq if eq > 0 else 0.0, "exit_ms": x_ms,
                    "exit_limit_ms": (x_ms + bar_ms) if (x_ms is not None and stop_kind) else x_ms,
                    "exit_price": float(r["exit_price"]) if r.get("exit_price") is not None and np.isfinite(r["exit_price"]) else None,
                    "reason": reason, "stop_kind": stop_kind, "status": status,
                    "bar_ret": float(r.get("return_pct") or 0.0),
                    "lev": float(r.get("leverage") or 1.0) if np.isfinite(float(r.get("leverage") or 1.0)) else 1.0})
    out.sort(key=lambda x: (x["entry_ms"], x["symbol"]))
    # 反手：同一币上一笔在本笔开仓时因信号离场、方向相反
    last: dict = {}
    for x in out:
        p = last.get(x["symbol"])
        x["flip"] = bool(p and p["exit_ms"] == x["entry_ms"] and p["dir"] != x["dir"] and not p["stop_kind"])
        last[x["symbol"]] = x
    return out, {"summary": {k: res["summary"].get(k) for k in ("total_return", "max_drawdown", "sharpe", "closed_trades", "start_time", "end_time")},
                 "venue": venue, "interval": st.get("interval", "5m"), "bar_ms": bar_ms, "fee": S.taker_rate(cfg, "perp"),
                 "max_risk": float(cfg["risk"]["max_risk_per_trade"]), "max_weight": float(cfg["risk"]["max_weight_per_name"]),
                 "tp_r": float(st.get("tp_r", 0) or 0), "lev": LV.params(cfg["risk"], "perp"),
                 "max_total_risk": float(cfg["risk"].get("max_total_risk", 0.2))}


# ------------------------------------------------------------------ 单笔回放
def _l3_blocked(events: list, now_ms: int, E0: float) -> str:
    """events = [(exit_ms, symbol, side, is_loss_stop, pnl)]（只含 now 之前已离场的）。"""
    ev = [e for e in events if e[0] <= now_ms]
    day0 = now_ms // D * D
    cum = low = 0.0
    for e in ev:
        if e[0] >= day0:
            cum += e[4]
            low = min(low, cum)
    if -low / E0 > 0.025:
        return "day"
    recent = [e for e in ev if now_ms - e[0] <= 3600_000]
    until = 0
    loss = [e for e in recent if e[3]]
    for i, e in enumerate(loss):
        if sum(1 for x in loss[: i + 1] if e[0] - x[0] <= 1800_000) >= 3:
            until = max(until, e[0] + 1800_000)
    by: dict = {}
    for e in recent:
        p = by.get(e[1])
        if p and e[3] and p[3] and p[2] != e[2] and e[0] - p[0] <= 1800_000:
            until = max(until, e[0] + 1800_000)
        by[e[1]] = e
    return "cool" if until > now_ms else ""


def simulate(tr: dict, f: dict, pins: np.ndarray, var: dict, meta: dict, ctx: dict) -> dict | None:
    t = f["t"]
    i0 = int(np.searchsorted(t, tr["entry_ms"]))
    if i0 >= len(t) or t[i0] - tr["entry_ms"] > 30 * MIN:
        return None  # 1m 数据缺这一段
    lim_ms = tr["exit_limit_ms"] if tr["exit_limit_ms"] is not None else int(t[-1]) + MIN
    iE = int(np.searchsorted(t, lim_ms))  # 第一根 ≥ 离场时刻的分钟
    iE = min(iE, len(t) - 1)
    d, E0, fee = tr["dir"], ctx["E0"], meta["fee"] + ctx["slip"]
    # 1) 熔断：开仓推迟到 L2 / L3 都解除；信号结束前都没解除就不开
    i, delay, why = i0, 0, ""
    if var.get("breakers"):
        while i < iE:
            pin = pins[max(0, i - 2): i].any()
            l3 = _l3_blocked(ctx["events"], int(t[i]), E0)
            if not pin and not l3:
                break
            why = why or ("L2 插针" if pin else ("L3 当日回撤" if l3 == "day" else "L3 连亏冷却"))
            i += 1
        delay = i - i0
        if i >= iE or (tr["stop_kind"] is False and tr["exit_ms"] is not None and t[i] >= tr["exit_ms"]):
            return {"skipped": True, "why": why, "symbol": tr["symbol"], "entry_ms": tr["entry_ms"]}
    px = float(f["o"][i])
    j0 = max(0, i - 1)
    # 2) 止损距离
    stop_pct_base = tr["stop_dist"] / tr["entry_price"] if tr["entry_price"] else 0.0
    dist = stop_pct_base * px
    if var.get("micro"):
        r1, r5, r15 = f["r1m"][j0], f["r5m"][j0], f["r15m"][j0]
        if not (np.isfinite(r1) and np.isfinite(r5) and np.isfinite(r15)):
            return None
        dist = ratr.mm_stop(px, r1, r5, r15, 2 * meta["fee"], None, reversal=tr["flip"])["d_stop"]
    sp = dist / px
    lev = meta.get("lev")
    L0 = float(tr.get("lev", 1.0) or 1.0)
    L = L0
    if lev and var.get("micro"):  # 止损变了 → 按新止损重新选杠杆（必要时收紧止损）
        L, sp = LV.pick(sp, lev)
        dist = sp * px
    # 3) 仓位：k 还原原回测里的缩放（组合 / 单币波动率），再按新止损重算（开杠杆时单币上限按保证金：× L）
    w0, mr, mw = tr["w"], meta["max_risk"], meta["max_weight"]
    k = max(w0 * stop_pct_base / mr if stop_pct_base > 0 else 0.0, w0 / (mw * L0))
    M = 1.0
    if var.get("dyn"):
        day0 = int(t[i]) // D * D
        cum = low = 0.0
        for e in ctx["events"]:
            if day0 <= e[0] <= t[i]:
                cum += e[4]
                low = min(low, cum)
        snap = {"macro_dir": {"1d": f["dir1d"][j0], "1h": f["dir1h"][j0]},
                "rho_macro": f["rho_macro"][j0] if np.isfinite(f["rho_macro"][j0]) else None}
        from .shield import size_mult
        M = size_mult(side=tr["side"], snap=snap, dd=max(0.0, -cum / E0), flip=tr["flip"])["mult"]
        if M <= 0:
            return {"skipped": True, "why": "动态仓位 = 0（当日回撤）", "symbol": tr["symbol"], "entry_ms": tr["entry_ms"]}
    if var.get("micro") or var.get("dyn"):
        w = k * min(min(0.05, mr * M) / sp, mw * L * min(1.0, M)) if sp > 0 else 0.0
    else:
        w = w0
    gross_open = sum(n for (x_ms, n, _r) in ctx["open"] if x_ms > t[i])  # 1 倍：名义；开杠杆：保证金
    room = E0 - gross_open
    # 原回测本来就开得了的仓位照开（它按盯市总敞口判断）；风控让仓位变大时，多出来的部分受 1 倍总仓位约束
    if lev:
        risk_room = E0 * meta["max_total_risk"] - sum(r_ for (x_ms, _n, r_) in ctx["open"] if x_ms > t[i])
        cap = min(max(0.0, room) * L / (1 + fee * L), max(0.0, risk_room) / sp if sp > 0 else 0.0)
        notional = min(w * E0, max(w0 * E0, cap))
    else:
        notional = min(w * E0, max(w0 * E0, max(0.0, room) / (1 + fee)))
    if notional < 1.0:
        return {"skipped": True, "why": "总仓位已满", "symbol": tr["symbol"], "entry_ms": tr["entry_ms"]}
    qty = notional / px
    stop = px - d * dist
    liq = LV.liq_price(tr["side"], px, L, lev["mmr"]) if lev and L > 1 else 0.0
    R = dist
    tp = px + d * meta["tp_r"] * R if meta["tp_r"] > 0 else None
    peak, stage, best_r = px, 0, 0.0
    exit_px, reason, jx = None, "", None
    path_end = iE
    j_end = iE if tr["stop_kind"] else iE + 1  # 原回测止损离场：只在那根策略 K 线结束前检查
    for j in range(i, j_end):
        o, hi, lo, cl = f["o"][j], f["h"][j], f["l"][j], f["c"][j]
        sig_exit = (not tr["stop_kind"]) and tr["exit_ms"] is not None and t[j] >= tr["exit_ms"]
        if sig_exit:
            exit_px, reason, jx = float(o), tr["reason"] or "信号离场", j
            break
        if liq and LV.crossed(tr["side"], o, liq):  # 逐仓：开盘直接跳过强平价 → 保证金亏光
            exit_px, reason, jx = float(LV.bankrupt_price(tr["side"], px, L)), "强平", j
            break
        if (d > 0 and lo <= stop) or (d < 0 and hi >= stop):
            exit_px = float(min(o, stop) if d > 0 else max(o, stop))
            reason, jx = ("移动止损" if stage > 0 else "止损"), j
            break
        if tp is not None and ((d > 0 and hi >= tp) or (d < 0 and lo <= tp)):
            exit_px, reason, jx = float(max(o, tp) if d > 0 else min(o, tp)), "止盈", j
            break
        peak = max(peak, hi) if d > 0 else min(peak, lo)
        best_r = max(best_r, d * (peak - px) / R) if R > 0 else 0.0
        if var.get("trailing"):
            new, sg = ratr.trail_stop(side=tr["side"], entry=px, R=R, peak=peak, cur_stop=stop,
                                      r5=f["r5m"][j] if np.isfinite(f["r5m"][j]) else None,
                                      r1=f["r1m"][j] if np.isfinite(f["r1m"][j]) else None,
                                      c_rt=2 * meta["fee"], force_stage3=bool(pins[j]))
            stop, stage = new, max(stage, sg)
            if var.get("micro") and j - i + 1 >= 3 and best_r < 0.4:
                exit_px, reason, jx = float(cl), "时间止损", j
                break
    if exit_px is None:
        jx = iE
        if tr["status"] != "closed":
            exit_px, reason = float(f["c"][iE]), "持仓中"
        elif tr["stop_kind"] and tr["exit_price"]:
            exit_px, reason = float(tr["exit_price"]), "原回测离场价"  # 1m 路径没碰到原止损（两套数据细微差异）
        else:
            exit_px, reason = float(f["o"][iE]), tr["reason"] or "信号离场"
    gross = d * qty * (exit_px - px)
    fees = fee * qty * (px + exit_px)
    pnl = gross - fees
    # 逐分钟盯市（离场前）
    seg = d * qty * (f["c"][i:jx] - px) - fee * qty * px
    return {"symbol": tr["symbol"], "side": tr["side"], "entry_ms": int(t[i]), "exit_ms": int(t[jx]), "entry": px, "exit": exit_px,
            "reason": reason, "pnl": pnl, "fees": fees, "notional": notional, "w": notional / E0, "M": M, "R_mult": (d * (exit_px - px) / R) if R else 0.0,
            "lev": L, "margin": notional / L if lev else notional, "risk": notional * sp,
            "stop_pct": sp, "delay_min": delay, "held_min": int(jx - i), "i": i, "jx": jx, "seg": seg, "bar_ret": tr["bar_ret"], "w0": w0,
            "is_loss_stop": reason in ("止损", "移动止损", "时间止损") and pnl < 0}


def run_variant(trades: list, F: dict, PINS: dict, var: dict, meta: dict, E0: float, slip: float, T0: int, T1: int) -> dict:
    N = int((T1 - T0) // MIN) + 1
    mtm = np.zeros(N)
    real = np.zeros(N)
    ctx = {"E0": E0, "slip": slip, "events": [], "open": []}
    res, skipped = [], []
    for tr in trades:
        f = F.get(tr["symbol"])
        if f is None:
            continue
        r = simulate(tr, f, PINS[tr["symbol"]], var, meta, ctx)
        if r is None:
            continue
        if r.get("skipped"):
            skipped.append(r)
            continue
        ctx["open"].append((r["exit_ms"], r["margin"], r["risk"]))
        ctx["events"].append((r["exit_ms"], r["symbol"], r["side"], r["is_loss_stop"], r["pnl"]))
        ctx["events"].sort(key=lambda e: e[0])
        tt = f["t"][r["i"]: r["jx"]]
        ix = ((tt - T0) // MIN).astype(int)
        ok = (ix >= 0) & (ix < N)
        mtm[ix[ok]] += r["seg"][ok]
        b = int((r["exit_ms"] - T0) // MIN)
        if 0 <= b < N:
            real[b] += r["pnl"]
        r.pop("seg"), r.pop("i"), r.pop("jx")
        res.append(r)
    eq = E0 + np.cumsum(real) + mtm
    return {"trades": res, "skipped": skipped, "equity": eq}


def metrics(eq: np.ndarray, trades: list, E0: float, T0: int) -> dict:
    if not len(eq):
        return {}
    peak = np.maximum.accumulate(eq)
    dd = float((eq / peak - 1).min())
    day = eq[:: 1440]
    r = np.diff(day) / E0 if len(day) > 2 else np.array([])  # 固定本金（不复利）口径的日收益，权益跌破 0 也不会算乱
    sharpe = float(r.mean() / r.std() * math.sqrt(365)) if len(r) > 5 and r.std() > 0 else float("nan")
    pn = np.array([t["pnl"] for t in trades]) if trades else np.array([])
    reasons: dict = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    gp, gl = pn[pn > 0].sum() if len(pn) else 0.0, -pn[pn <= 0].sum() if len(pn) else 0.0
    return {"return": float(eq[-1] / E0 - 1), "max_drawdown": dd, "sharpe": sharpe, "trades": int(len(trades)),
            "win_rate": float((pn > 0).mean()) if len(pn) else float("nan"),
            "profit_factor": float(gp / gl) if gl > 0 else float("nan"),
            "avg_R": float(np.mean([t["R_mult"] for t in trades])) if trades else float("nan"),
            "fees": float(sum(t["fees"] for t in trades)), "avg_held_min": float(np.mean([t["held_min"] for t in trades])) if trades else float("nan"),
            "avg_weight": float(np.mean([t["w"] for t in trades])) if trades else float("nan"), "reasons": reasons,
            "blown": bool(eq.min() <= 0)}  # 固定本金回放里权益跌到 0 以下 = 真实账户会爆仓


def _half_returns(trades: list, E0: float, mid: int) -> tuple[float, float]:
    a = sum(t["pnl"] for t in trades if t["entry_ms"] < mid) / E0
    b = sum(t["pnl"] for t in trades if t["entry_ms"] >= mid) / E0
    return float(a), float(b)


# ------------------------------------------------------------------ 主流程
_lock = threading.Lock()
_state: dict = {}


def report_path(bot: str):
    return DATA_DIR / f"lab_{bot}.json"


FLOW_DAYS = 30  # 主动量策略的 5 分钟主动买卖量只有约 34 天历史


def day_options(bot: str, base: dict | None = None) -> list[int]:
    """可选的测试天数：主动量策略受 5 分钟主动买卖量历史所限，只能测最近 30 天。"""
    cfg = S.bot_cfg(base or S.load(), bot)
    return [FLOW_DAYS] if (cfg.get("strategy") or {}).get("kind") == "taker_flow" else [90, 180, 300]


def status(bot: str) -> dict:
    st = dict(_state.get(bot) or {})
    try:
        st["day_options"] = day_options(bot)
    except KeyError:
        st["day_options"] = []
    try:
        st["report"] = json.loads(report_path(bot).read_text("utf-8"))
    except (OSError, ValueError):
        st["report"] = None
    return st


def run(bot: str, days: int = 180, E0: float = 10_000.0, slips=(0.0, 0.0003), progress=None) -> dict:
    t_start = time.time()
    base = S.load()
    cfg = S.bot_cfg(base, bot)
    if (cfg.get("strategy") or {}).get("kind") == "taker_flow":
        days = min(days, FLOW_DAYS)
    log = progress or (lambda msg: None)
    log("在策略周期 K 线上跑原回测…")
    trades, meta = source_trades(bot, days, base)
    syms = sorted({x["symbol"] for x in trades} | set(cfg["symbols"]))
    now = int(time.time() * 1000) // MIN * MIN
    replay_start = now - days * D
    dl_start = replay_start - WARM_DAYS * D
    got = [0]

    def prog(k):
        got[0] += k
        log(f"下载 OKX 1m K 线：{got[0]:,} 根")
    log("下载 / 读取 OKX 1m K 线…")
    data, errs = MN.ensure_many(syms, dl_start, now, prog)
    log("计算逐分钟实时 ATR…")
    F, PINS, quality = {}, {}, {}
    for s, d in data.items():
        if len(d["t"]) < 1000:
            errs[s] = "1m K 线不足"
            continue
        F[s] = features(d)
        PINS[s] = pin_triggers(F[s], s in ("BTCUSDT", "ETHUSDT"))
        quality[s] = MN.gaps(d) | {"pin_minutes_pct": float(PINS[s].mean())}
    trades = [x for x in trades if x["entry_ms"] >= replay_start and x["symbol"] in F]
    if not trades:
        raise RuntimeError(f"回放区间内没有交易（{days} 天）。1m 数据错误：{errs}")
    T0, T1 = replay_start, now
    mid = T0 + (T1 - T0) // 2
    out = {"bot": bot, "bot_name": cfg.get("_bot_name") or ("主策略" if bot == "main" else bot), "days": days, "E0": E0,
           "replay_start": datetime.fromtimestamp(T0 / 1000, timezone.utc).isoformat(),
           "replay_end": datetime.fromtimestamp(T1 / 1000, timezone.utc).isoformat(),
           "source": {"venue": meta["venue"], "interval": meta["interval"], "trades": len(trades), "backtest": meta["summary"]},
           "data": {"minutes": "OKX USDT 永续 1m 官方 K 线（history-candles）", "quality": quality, "errors": errs},
           "fee_bps": round(meta["fee"] * 1e4, 2), "variants": [], "notes": __doc__.split("近似（如实写在报告里）：")[1].strip().splitlines()}
    for vid, name, var in VARIANTS:
        log(f"回放：{name}…")
        row = {"id": vid, "name": name, "stress": {}}
        for sl in slips:
            r = run_variant(trades, F, PINS, var, meta, E0, sl, T0, T1)
            m = metrics(r["equity"], r["trades"], E0, T0)
            if sl == slips[0]:
                h1, h2 = _half_returns(r["trades"], E0, mid)
                skipped: dict = {}
                for x in r["skipped"]:
                    skipped[x["why"]] = skipped.get(x["why"], 0) + 1
                row.update(m, half1=h1, half2=h2, skipped=skipped,
                           curve=[[int(T0 + k * MIN * 360), round(float(v), 2)] for k, v in enumerate(r["equity"][::360])],
                           by_symbol={s: round(sum(t["pnl"] for t in r["trades"] if t["symbol"] == s) / E0, 5) for s in F},
                           sample=[{k: t[k] for k in ("symbol", "side", "entry_ms", "exit_ms", "entry", "exit", "reason", "pnl", "R_mult", "w", "lev", "delay_min", "held_min")}
                                   for t in r["trades"][:400]])
                if vid == "base":
                    # 一致性：1m 路径基线 vs 原回测（同一组交易，按 w 换算到 E0）
                    bar = sum(t["w0"] * t["bar_ret"] for t in r["trades"])
                    rep = sum(t["pnl"] for t in r["trades"]) / E0
                    pairs = [(t["w0"] * t["bar_ret"], t["pnl"] / E0) for t in r["trades"]]
                    cor = float(np.corrcoef(np.array(pairs).T)[0, 1]) if len(pairs) > 2 else float("nan")
                    out["parity"] = {"bar_sum": float(bar), "minute_sum": float(rep), "per_trade_corr": cor, "trades": len(pairs),
                                     "fallback_exits": int(sum(1 for t in r["trades"] if t["reason"] == "原回测离场价"))}
            row["stress"][f"{sl * 1e4:g}bp"] = {"return": m.get("return"), "max_drawdown": m.get("max_drawdown")}
        out["variants"].append(row)
    if meta.get("lev"):
        # 对照：同一策略按旧的 1 倍规则（原回测重跑一遍，只回放基线）
        log("对照：1 倍规则…")
        tr1, meta1 = source_trades(bot, days, base, lev_off=True)
        tr1 = [x for x in tr1 if x["entry_ms"] >= replay_start and x["symbol"] in F]
        r1 = run_variant(tr1, F, PINS, {}, meta1, E0, slips[0], T0, T1)
        m1 = metrics(r1["equity"], r1["trades"], E0, T0)
        h1, h2 = _half_returns(r1["trades"], E0, mid)
        out["unlevered"] = {**{k: m1.get(k) for k in ("return", "max_drawdown", "sharpe", "trades", "win_rate", "avg_weight")},
                            "half1": h1, "half2": h2,
                            "curve": [[int(T0 + k * MIN * 360), round(float(v), 2)] for k, v in enumerate(r1["equity"][::360])]}
        out["leverage"] = {"min": meta["lev"]["lo"], "max": meta["lev"]["hi"], "max_total_risk": meta["max_total_risk"],
                           "avg": float(np.mean([x["lev"] for x in trades])) if trades else None,
                           "liquidations": int((out["variants"][0].get("reasons") or {}).get("强平", 0))}
    b = out["variants"][0]
    for v in out["variants"]:
        v["vs_base"] = {"return": v["return"] - b["return"], "max_drawdown": v["max_drawdown"] - b["max_drawdown"],
                        "half1": v["half1"] - b["half1"], "half2": v["half2"] - b["half2"]}
        v["verdict"] = verdict(v, b)
    out["elapsed_sec"] = round(time.time() - t_start, 1)
    out["time"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    report_path(bot).write_text(json.dumps(out, ensure_ascii=False, default=float), "utf-8")
    return out


MATERIAL_RET, MATERIAL_DD = 0.005, 0.01


def verdict(v: dict, b: dict) -> str:
    """严格判定：前后两半都不差于基线、且压力成本下也不差，才算"有帮助"。"""
    if v["id"] == "base":
        return "基线"
    ret, dd = v["return"] - b["return"], v["max_drawdown"] - b["max_drawdown"]  # dd 为负数，差值 > 0 = 回撤更小
    halves = (v["half1"] >= b["half1"] - 1e-9, v["half2"] >= b["half2"] - 1e-9)
    s_keys = list(v["stress"])
    stress_ok = all((v["stress"][k]["return"] or 0) >= (b["stress"][k]["return"] or 0) - 1e-9 for k in s_keys)
    # 收益差不到本金的 0.5%、回撤差不到 1 个百分点，都当作噪声
    if ret >= MATERIAL_RET and all(halves) and stress_ok:
        return "有帮助：收益更高，前后两半和加成本后都不差于基线"
    if ret >= MATERIAL_RET:
        return "不稳定：总收益更高，但前后两半或加成本后不一致"
    if ret > -MATERIAL_RET and dd > MATERIAL_DD:
        return "降回撤：收益基本不变，回撤明显更小"
    if dd > MATERIAL_DD:
        return "取舍：回撤更小，但收益更低"
    if ret > -MATERIAL_RET:
        return "差别不大：收益和回撤都和基线差不多"
    return "没有帮助：收益更低、回撤没有明显改善"


def start(bot: str, days: int) -> bool:
    if not _lock.acquire(blocking=False):
        return False
    _state[bot] = {"running": True, "started": time.time(), "msg": "准备中…", "error": ""}

    def go():
        try:
            run(bot, days, progress=lambda m: _state[bot].update(msg=m))
            _state[bot].update(running=False, msg="完成")
        except Exception as e:  # noqa: BLE001
            _state[bot].update(running=False, error=str(e)[:300], msg="失败")
        finally:
            _lock.release()
    threading.Thread(target=go, name=f"qtw-lab-{bot}", daemon=True).start()
    return True


def running() -> bool:
    return _lock.locked()


if __name__ == "__main__":  # 命令行：python -m qtw.lab main 365
    import sys
    b = sys.argv[1] if len(sys.argv) > 1 else "main"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 180
    rep = run(b, n, progress=lambda m: print(m, flush=True))
    print(json.dumps({"parity": rep.get("parity"), "variants": [{k: v[k] for k in ("name", "return", "max_drawdown", "sharpe", "trades", "half1", "half2", "stress", "verdict")} for v in rep["variants"]]},
                     ensure_ascii=False, indent=1, default=float))
