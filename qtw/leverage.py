"""永续逐仓杠杆（2026-12-12 起：每笔 10–100 倍，按止损距离动态选）。

规则（只作用于永续；现货永远 1 倍）：
    1. 杠杆 L = clip( floor(1 / (buf × 止损距离% + mmr)), 下限, min(上限, 该合约交易所最大杠杆) )
       → 强平距离 1/L − mmr 至少是止损距离的 buf 倍（默认 2 倍），止损一定先于强平触发。
    2. 止损太宽、下限杠杆的强平线都放不下时（止损距离 > (1/下限 − mmr) / 1.25），把止损收紧到强平距离的 1/1.25。
    3. 仓位名义仍按单笔风险定：权益 × 单笔风险% / 止损距离%（亏到止损最多亏 5%）；
       单币上限改为「保证金」口径：名义 / L ≤ 权益 × 单币权重。
    4. 总额度：所有持仓保证金合计 ≤ 权益 × max_gross_exposure，且所有持仓按当前止损算的风险合计 ≤ 权益 × max_total_risk。
    5. 逐仓：价格越过强平价时整笔保证金亏光（按破产价 entry × (1 ∓ 1/L) 结算），回测、纸面、风控测试都这样算。
"""
from __future__ import annotations

import math

MIN_FIT_BUF = 1.25  # 止损收紧后强平距离 / 止损距离的最小倍数


def params(rk: dict, market: str = "perp", inst_max: float | None = None) -> dict | None:
    """该市场是否开杠杆；开则返回 {lo, hi, buf, mmr}。现货、或上限 ≤ 1 → None（1 倍旧规则）。"""
    if market != "perp":
        return None
    hi = float(rk.get("leverage_max", 1) or 1)
    if hi <= 1:
        return None
    lo = float(rk.get("leverage_min", 1) or 1)
    if inst_max and inst_max > 0:
        hi = min(hi, float(inst_max))
        lo = min(lo, hi)
    return {"lo": lo, "hi": hi, "buf": float(rk.get("liq_buffer", 2.0) or 2.0), "mmr": float(rk.get("mmr", 0.005) or 0.005)}


def on(rk: dict) -> bool:
    return float(rk.get("leverage_max", 1) or 1) > 1


def pick(stop_pct: float, lev: dict) -> tuple[float, float]:
    """返回 (杠杆, 止损距离%)。止损距离只会被收紧，不会放宽。"""
    if not lev or not stop_pct or stop_pct <= 0:
        return 1.0, stop_pct
    raw = math.floor(1.0 / (lev["buf"] * stop_pct + lev["mmr"]))
    L = float(min(max(raw, lev["lo"]), lev["hi"]))
    liq = 1.0 / L - lev["mmr"]
    if stop_pct > liq / MIN_FIT_BUF:
        stop_pct = liq / MIN_FIT_BUF
    return L, stop_pct


def liq_price(side: str, entry: float, L: float, mmr: float) -> float:
    """逐仓强平价（近似：不计手续费与阶梯维持保证金）。L ≤ 1 → 0（不会强平）。"""
    if not L or L <= 1 or entry <= 0:
        return 0.0
    d = 1 if side == "long" else -1
    return entry * (1 - d * (1.0 / L - mmr))


def bankrupt_price(side: str, entry: float, L: float) -> float:
    d = 1 if side == "long" else -1
    return entry * (1 - d / L)


def crossed(side: str, px: float, liq: float) -> bool:
    if not liq or liq <= 0:
        return False
    return px <= liq if side == "long" else px >= liq


def pos_risk(side: str, qty: float, mark: float, stop: float) -> float:
    """按当前止损算的剩余风险（USDT）；止损已在盈利一侧 → 0。"""
    d = 1 if side == "long" else -1
    return max(0.0, d * qty * (mark - stop))


def allocate(want: dict, *, equity: float, rk: dict, gross: float, open_margin: float, open_risk: float,
             fee: float) -> dict[str, float]:
    """同一周期多个新仓的额度分配（只缩不放）。want = {symbol: Sized}。

    杠杆关闭：与旧规则相同，按 (权益 × 总敞口 − 现有名义) 等比缩放。
    杠杆开启：保证金余量与总风险余量两个预算取更紧的那个等比缩放（保证金预算里预留手续费）。
    """
    from .risk import scale_to_room
    if not on(rk):
        return scale_to_room({s: z.notional for s, z in want.items()}, equity * float(rk["max_gross_exposure"]) - gross, fee)
    m_room = max(0.0, equity * float(rk["max_gross_exposure"]) - open_margin)
    r_room = max(0.0, equity * float(rk.get("max_total_risk", 0.2)) - open_risk)
    need_m = sum(max(0.0, z.notional) * (1.0 / max(1.0, z.leverage) + fee) for z in want.values())
    need_r = sum(max(0.0, z.notional) * z.stop_pct for z in want.values())
    k = 1.0
    if need_m > 0:
        k = min(k, m_room / need_m)
    if need_r > 0:
        k = min(k, r_room / need_r)
    return {s: max(0.0, z.notional) * k for s, z in want.items()}
