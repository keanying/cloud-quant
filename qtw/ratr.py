"""实时滚动 ATR（R-ATR）与波动率比率、毫米级止损宽度、四阶梯移动止损。

公式来自《高敏合约动态杠杆、实时 ATR 毫米级止损止盈与极端行情风控方案》：

    TR_live = max(H − L, |H − C_prev|, |L − C_prev|)            （正在走的 K 线）
    R-ATR   = max(EWMA_α(TR), 0.65 · TR_live)                   （1m/5m α=1/7，其余 α=1/14）
    ρ_micro = R-ATR_1m / (R-ATR_15m / √15)                      （> 2.8 视为插针）
    ρ_macro = R-ATR_1h / (R-ATR_1d / √24)                       （> 1.5 波动放大，> 2.5 宏观冲击）
    σ_stop  = 0.6 · R-ATR_5m + 0.4 · √5 · R-ATR_1m
    d_stop  = clip(k · σ_stop, max(5·spread, 2·c_rt·p, 1.4·R-ATR_1m), 1.6·R-ATR_15m)

方案原文要求 100 ms 刷新；这里是 Python + 交易所 WS，实际刷新随推送（秒级），快照缓存 15 秒。
纯函数部分（true_range / ewma_atr / ratr_from / mm_stop / trail_stop）没有网络依赖，测试直接调用。
"""
from __future__ import annotations

import math
import threading
import time

import pandas as pd

from .market import MarketDataError

ALPHA = {"1m": 1 / 7, "5m": 1 / 7}  # 其余周期 1/14
TFS = ("1m", "5m", "15m", "1h", "1d")
HIST = 60  # 每个周期取最近 60 根已收盘 K 线
SNAP_TTL = 15.0


def alpha(interval: str) -> float:
    return ALPHA.get(interval, 1 / 14)


def true_range(h: float, l: float, c_prev: float | None) -> float:
    if c_prev is None or not math.isfinite(c_prev):
        return float(h - l)
    return float(max(h - l, abs(h - c_prev), abs(l - c_prev)))


def ewma_atr(df: pd.DataFrame, a: float) -> float | None:
    """已收盘 K 线的 TR 指数平滑（种子 = 前 1/α 根 TR 的均值）。df 需含 high/low/close。"""
    if df is None or len(df) < 3:
        return None
    h, l, c = df["high"].to_numpy(float), df["low"].to_numpy(float), df["close"].to_numpy(float)
    tr = [true_range(h[i], l[i], c[i - 1] if i else None) for i in range(len(df))]
    n = max(1, min(len(tr), int(round(1 / a))))
    v = sum(tr[:n]) / n
    for x in tr[n:]:
        v = (1 - a) * v + a * x
    return float(v)


def ratr_from(closed: pd.DataFrame, interval: str, forming: dict | None = None) -> dict | None:
    """一个周期的 R-ATR。forming = 正在走的 K 线 {high, low, close}（拿不到就只用已收盘部分）。"""
    a = alpha(interval)
    base = ewma_atr(closed, a)
    if base is None:
        return None
    c_prev = float(closed["close"].iloc[-1])
    tr_live = None
    if forming and all(forming.get(k) is not None for k in ("high", "low")):
        tr_live = true_range(float(forming["high"]), float(forming["low"]), c_prev)
    ew = base if tr_live is None else (1 - a) * base + a * tr_live
    val = ew if tr_live is None else max(ew, 0.65 * tr_live)
    rng = None if not forming or forming.get("high") is None else float(forming["high"]) - float(forming["low"])
    return {"ratr": float(val), "ewma": float(ew), "tr_live": tr_live, "range_live": rng, "prev_close": c_prev}


def rho_micro(r1: float | None, r15: float | None) -> float | None:
    if not r1 or not r15:
        return None
    return float(r1 / (r15 / math.sqrt(15)))


def rho_macro(r1h: float | None, r1d: float | None) -> float | None:
    if not r1h or not r1d:
        return None
    return float(r1h / (r1d / math.sqrt(24)))


def mm_stop(price: float, r1: float, r5: float, r15: float, c_rt: float, spread: float | None = None,
            reversal: bool = False) -> dict:
    """毫米级初始止损宽度（价格单位）。reversal=True（反手 / 吸收反转）用 k=0.90，否则 1.15。"""
    sigma = 0.6 * r5 + 0.4 * math.sqrt(5) * r1
    k = 0.90 if reversal else 1.15
    floor = max(5 * (spread or 0.0), 2.0 * c_rt * price, 1.4 * r1)
    ceil = 1.6 * r15
    raw = k * sigma
    d = min(max(raw, floor), ceil) if ceil >= floor else floor  # 下界优先：止损不能小于点差+手续费噪音
    return {"d_stop": float(d), "sigma": float(sigma), "k": k, "floor": float(floor), "ceil": float(ceil),
            "pct": float(d / price) if price else None}


def spec_leverage(price: float, d_stop: float, mult: float, major: bool, r_base: float = 0.005,
                  mmr: float = 0.004) -> dict:
    """方案里的有效杠杆（只做展示：本系统总敞口与永续保证金都锁 1 倍，不按这个下单）。"""
    if not price or not d_stop:
        return {"l_base": None, "l_eff": None}
    dp = d_stop / price
    l_base = r_base / dp
    l_cap = 8.0 if major else 4.0
    l_liq = (1 - mmr) / (4 * dp)
    return {"l_base": float(l_base), "l_raw": float(l_base * mult), "l_cap": l_cap, "l_liq": float(l_liq),
            "l_eff": float(max(0.0, min(l_base * mult, l_cap, l_liq)))}


# ------------------------------------------------------------------ 四阶梯移动止损
def trail_stop(*, side: str, entry: float, R: float, peak: float, cur_stop: float, r5: float | None,
               r1: float | None, c_rt: float, force_stage3: bool = False) -> tuple[float, int]:
    """返回 (新止损, 阶段)。止损只朝有利方向移动（多单只升不降、空单只降不升）。

    Stage 0  浮盈峰值 < 0.7R        不动
    Stage 1  ≥ 0.7R                 保本 + 双边手续费 + 2bp
    Stage 2  1.2R – 2.5R            峰值 − 1.1 × R-ATR_5m
    Stage 3  ≥ 2.5R（或插针保护）   峰值 − 0.85 × R-ATR_1m
    """
    d = 1 if side == "long" else -1
    if R <= 0 or entry <= 0:
        return cur_stop, 0
    gain = d * (peak - entry) / R
    stage = 0
    cand = None
    if gain >= 0.7:
        stage = 1
        cand = entry * (1 + d * (c_rt + 0.0002))
    if gain >= 1.2 and r5:
        stage = 2
        c2 = peak - d * 1.1 * r5
        cand = c2 if cand is None else (max(cand, c2) if d > 0 else min(cand, c2))
    if (gain >= 2.5 or (force_stage3 and gain >= 0.7)) and r1:
        stage = 3
        c3 = peak - d * 0.85 * r1
        cand = c3 if cand is None else (max(cand, c3) if d > 0 else min(cand, c3))
    if cand is None:
        return cur_stop, stage
    new = max(cur_stop, cand) if d > 0 else min(cur_stop, cand)
    return float(new), stage


# ------------------------------------------------------------------ 取数快照（网络，带缓存）
_SNAP: dict = {}
_SNAP_LOCK = threading.Lock()


def _forming_bar(venue: str, sym: str, iv: str, market: str) -> dict | None:
    from . import stream
    with stream._lock:  # noqa: SLF001 — 读 WS 正在走的 K 线（只在订阅的周期有）
        f = stream._forming.get((venue, iv, sym, market))  # noqa: SLF001
    if f and not f.get("closed"):
        return f
    try:
        from .market import get_client
        cl = get_client(venue)
        if hasattr(cl, "forming"):
            return cl.forming(sym, iv, market)
    except Exception:  # noqa: BLE001 — 正在走的 K 线拿不到时只用已收盘部分
        return None
    return None


def snapshot(venue: str, sym: str, market: str = "perp", *, fresh: bool = False) -> dict:
    """一个币的多周期 R-ATR 快照：{tf: {...}, rho_micro, rho_macro, price, ...}。拿不到的周期为 None。"""
    venue = venue.lower()
    k = (venue, sym, market)
    now = time.time()
    with _SNAP_LOCK:
        hit = _SNAP.get(k)
        if hit and not fresh and now - hit["_at"] < SNAP_TTL:
            return hit
    from .market import cache
    out: dict = {"symbol": sym, "venue": venue, "market": market, "tf": {}, "errors": {}}
    closes: dict = {}
    for iv in TFS:
        try:
            df = cache.candles(venue, sym, iv, HIST, market=market)  # 只含已收盘 K 线
            f = _forming_bar(venue, sym, iv, market)
            r = ratr_from(df, iv, f)
            out["tf"][iv] = r
            closes[iv] = df["close"].to_numpy(float)
            if f and f.get("close") is not None:
                out.setdefault("price", float(f["close"]))
        except (MarketDataError, ValueError, KeyError) as e:
            out["tf"][iv], out["errors"][iv] = None, str(e)[:120]
        except Exception as e:  # noqa: BLE001 — 网络等异常：该周期缺失，不编造
            out["tf"][iv], out["errors"][iv] = None, str(e)[:120]
    g = lambda iv: (out["tf"].get(iv) or {}).get("ratr")  # noqa: E731
    out["r"] = {iv: g(iv) for iv in TFS}
    out["rho_micro"] = rho_micro(g("1m"), g("15m"))
    out["rho_macro"] = rho_macro(g("1h"), g("1d"))
    out["macro_dir"] = macro_direction(closes.get("1h"), closes.get("1d"))
    out["_at"] = now
    with _SNAP_LOCK:
        _SNAP[k] = out
    return out


def _ema_last(x, n: int) -> float | None:
    if x is None or len(x) < n:
        return None
    return float(pd.Series(x).ewm(span=n, adjust=False).mean().iloc[-1])


def macro_direction(c1h, c1d) -> dict:
    """宏观方向：1d 收盘相对 20 日 EMA、1h 收盘相对 24 小时 EMA。+1 多 / −1 空 / 0 无法判断。"""
    def sgn(x, n):
        e = _ema_last(x, n)
        if e is None:
            return 0
        return 1 if x[-1] > e else (-1 if x[-1] < e else 0)
    return {"1d": sgn(c1d, 20), "1h": sgn(c1h, 24)}


def clear_cache() -> None:
    with _SNAP_LOCK:
        _SNAP.clear()
