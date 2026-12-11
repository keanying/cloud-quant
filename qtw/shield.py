"""极端行情风控：四级熔断 + 动态仓位系数 + 移动止损状态。

只拦“开新仓 / 反手的开仓腿 / 加仓”，从不拦平仓和止损（熔断时宁可不做，也不在烂价上硬成交）。

L1 盘口：永续最优价差 > 4 × 最近 1 小时中位数且 > 0.05%（OKX 永续 tickers 推送的 bid/ask；没有盘口推送的交易所不判断）
L2 插针：10 秒内涨跌 > 1.5%（BTC/ETH）/ 3%（其他）、或 ρ_micro > 2.8、或 1m 实时振幅 > 3 × R-ATR_15m；120 秒后解除
L3 账户：30 分钟内 3 笔亏损止损、或同一币连续两笔方向相反的亏损止损 → 冷却 30 分钟；
         当日（UTC）净值回撤超过 2.5% → 锁到次日 UTC 00:00
L4 数据：WS 推送延迟 > 1 秒、永续报价 12 秒没更新、或 |最新价 − 标记价| > 0.5%（BTC/ETH）/ 1%（其他）；恢复正常 30 秒后解除

方案原文的 L4 延迟阈值是 500 ms；本系统在云端经代理连交易所，正常延迟就有几百毫秒，所以用 1 秒。
深度（Top-5 / Top-10）相关的条件需要盘口深度推送，当前没有订阅，不做。
"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone

from . import ratr
from .paths import DATA_DIR

MAJORS = {"BTCUSDT", "ETHUSDT"}
PIN_HOLD = 120.0
L1_HOLD = 15.0
L4_HOLD = 30.0
STOP_REASONS = ("ATR止损", "移动止损", "时间止损")

_lock = threading.Lock()
_ticks: dict = {}   # (venue, sym) -> deque[(t, price)]  最近 15 秒永续价格
_book: dict = {}    # (venue, sym) -> {bid, ask, last, mark, t_last, t_mark, lat: deque, spreads: deque[(t, rel)]}
_state: dict = {}   # (venue, sym) -> {l1_until, l1_why, pin_until, pin_why, l4_until, l4_why}
_peaks: dict = {}   # (bot, sym) -> 推送价里见过的最有利价格（多=最高，空=最低）


def is_major(sym: str) -> bool:
    return sym in MAJORS


def _st(k):
    return _state.setdefault(k, {"l1_until": 0.0, "l1_why": "", "pin_until": 0.0, "pin_why": "", "l4_until": 0.0, "l4_why": ""})


def reset() -> None:
    with _lock:
        _ticks.clear(), _book.clear(), _state.clear(), _peaks.clear(), _depth.clear(), _CTVAL.clear()


# ------------------------------------------------------------------ 推送入口
def _lat(ts, fetched_at) -> float | None:
    try:
        t0 = ts.timestamp() if hasattr(ts, "timestamp") else float(ts)
        t1 = datetime.fromisoformat(str(fetched_at).replace("Z", "+00:00")).timestamp() if fetched_at else None
        return None if t1 is None else max(0.0, t1 - t0)
    except (TypeError, ValueError):
        return None


def on_quote(q, now: float | None = None) -> None:
    """engine.mark_from_stream 调用：永续标记价 → 10 秒涨跌、基差、数据新鲜度。"""
    if q.market != "perp":
        return
    now = time.time() if now is None else now
    k = (q.venue.lower(), q.symbol)
    with _lock:
        b = _book.setdefault(k, {"lat": deque(maxlen=5), "spreads": deque()})
        b["mark"], b["t_mark"] = float(q.price), now
        _push_tick(k, now, float(q.price))
        _check_ticks(k, q.symbol, now)
        _check_l4(k, q.symbol, now)


def on_ticker(venue: str, sym: str, last: float, bid: float | None, ask: float | None, ts_ms: int | None,
              now: float | None = None) -> None:
    """永续 tickers 推送：最新价、买一卖一、推送延迟。"""
    now = time.time() if now is None else now
    k = (venue.lower(), sym)
    with _lock:
        b = _book.setdefault(k, {"lat": deque(maxlen=5), "spreads": deque()})
        b["last"], b["t_last"] = float(last), now
        if ts_ms:
            b["lat"].append(max(0.0, now - ts_ms / 1000))
        if bid and ask and ask >= bid > 0:
            mid = (bid + ask) / 2
            b["bid"], b["ask"] = float(bid), float(ask)
            rel = (ask - bid) / mid
            sp = b["spreads"]
            if not sp or now - sp[-1][0] >= 5:  # 5 秒采样一次，保留 1 小时
                sp.append((now, rel))
                while sp and now - sp[0][0] > 3600:
                    sp.popleft()
            b["spread"] = rel
            _check_l1(k, now)
        _push_tick(k, now, float(last))
        _check_ticks(k, sym, now)
        _check_l4(k, sym, now)


def _push_tick(k, now, px):
    d = _ticks.setdefault(k, deque())
    d.append((now, px))
    while d and now - d[0][0] > 15:
        d.popleft()


def move_10s(k, now: float) -> float | None:
    d = [p for t, p in _ticks.get(k, ()) if now - t <= 10]
    if len(d) < 2:
        return None
    lo, hi = min(d), max(d)
    return (hi - lo) / lo if lo > 0 else None


def _check_ticks(k, sym, now):
    mv = move_10s(k, now)
    lim = 0.015 if is_major(sym) else 0.03
    if mv is not None and mv > lim:
        s = _st(k)
        s["pin_until"], s["pin_why"] = now + PIN_HOLD, f"10 秒内波动 {mv:.2%}（> {lim:.1%}）"


def _median(xs):
    xs = sorted(xs)
    n = len(xs)
    return None if not n else (xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2)


def _check_l1(k, now):
    b = _book[k]
    sp = b["spreads"]
    if len(sp) < 60:  # 至少 5 分钟样本才判断
        return
    med = _median([r for _, r in sp])
    if med and b.get("spread", 0) > max(4 * med, 0.0005):  # 价差本来就只有一两个价位时（< 5bp）不算盘口变差
        s = _st(k)
        s["l1_until"], s["l1_why"] = now + L1_HOLD, f"价差 {b['spread']:.3%}，是 1 小时中位数的 {b['spread'] / med:.1f} 倍"


def _check_l4(k, sym, now):
    b = _book.get(k) or {}
    why = ""
    lat = list(b.get("lat") or [])
    if len(lat) >= 3 and _median(lat) > 1.0:
        why = f"推送延迟 {_median(lat):.1f} 秒"
    last, mark = b.get("last"), b.get("mark")
    if not why and last and mark and now - b.get("t_last", 0) < 5 and now - b.get("t_mark", 0) < 5:
        lim = 0.005 if is_major(sym) else 0.01
        basis = abs(last - mark) / mark
        if basis > lim:
            why = f"最新价偏离标记价 {basis:.2%}（> {lim:.1%}）"
    if why:
        s = _st(k)
        s["l4_until"], s["l4_why"] = now + L4_HOLD, why


def note_peak(bot: str, sym: str, side: str, px: float) -> None:
    k = (bot, sym)
    with _lock:
        cur = _peaks.get(k)
        if cur is None or cur[0] != side:
            _peaks[k] = (side, px)
        elif (side == "long" and px > cur[1]) or (side == "short" and px < cur[1]):
            _peaks[k] = (side, px)


def take_peak(bot: str, sym: str, side: str) -> float | None:
    with _lock:
        cur = _peaks.get((bot, sym))
    return cur[1] if cur and cur[0] == side else None


# ------------------------------------------------------------------ 状态评估
def symbol_levels(venue: str, sym: str, snap: dict | None = None, now: float | None = None) -> list[dict]:
    """该币当前生效的熔断（L1 / L2 / L4）。snap = ratr.snapshot()，给了就同时检查 ρ_micro 和 1m 振幅。"""
    now = time.time() if now is None else now
    k = (venue.lower(), sym)
    with _lock:
        s = _st(k)
        stale = ""
        b = _book.get(k)
        if b and b.get("t_mark") and now - b["t_mark"] > 12 and _ws_alive(venue):
            stale = f"永续报价 {now - b['t_mark']:.0f} 秒没有更新"
        if snap:
            rm = snap.get("rho_micro")
            r15 = (snap.get("r") or {}).get("15m")
            rng = ((snap.get("tf") or {}).get("1m") or {}).get("range_live")
            why = ""
            if rm is not None and rm > 2.8:
                why = f"ρ_micro = {rm:.2f}（> 2.8，1 分钟波动脱离常态）"
            elif r15 and rng is not None and rng > 3 * r15:
                why = f"1 分钟振幅是 15 分钟 R-ATR 的 {rng / r15:.1f} 倍（> 3）"
            if why:
                s["pin_until"], s["pin_why"] = now + PIN_HOLD, why
            elif s["pin_until"] > now and r15 and rng is not None and rng >= 1.2 * r15:
                s["pin_until"] = now + PIN_HOLD  # 振幅还没回落到 1.2 × R-ATR_15m 以内：继续保护
        out = []
        if s["l1_until"] > now:
            out.append({"level": "L1", "name": "盘口变差", "why": s["l1_why"], "left": int(s["l1_until"] - now)})
        if s["pin_until"] > now:
            out.append({"level": "L2", "name": "插针保护", "why": s["pin_why"], "left": int(s["pin_until"] - now)})
        if stale:
            s["l4_until"], s["l4_why"] = now + L4_HOLD, stale
        if s["l4_until"] > now:
            out.append({"level": "L4", "name": "行情数据异常", "why": s["l4_why"], "left": int(s["l4_until"] - now)})
        return out


def _ws_alive(venue: str) -> bool:
    try:
        from . import stream
        t = stream._last_ws_at.get(venue.lower())  # noqa: SLF001
        return bool(t and time.time() - t < 60)
    except Exception:  # noqa: BLE001
        return False


def _ts(x: str) -> float:
    try:
        return datetime.fromisoformat(str(x).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return 0.0


def day_start(now: float) -> float:
    d = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    return d.timestamp()


def daily_drawdown(bk, now: float | None = None) -> dict:
    """当日（UTC）净值回撤：以今天 00:00 前（两小时内）最后一次净值为起点；没有就用今天第一次。"""
    now = time.time() if now is None else now
    t0 = datetime.fromtimestamp(day_start(now), timezone.utc).isoformat().replace("+00:00", "Z")
    before = bk._q("SELECT time, equity_usdt FROM paper_ledger WHERE time < ? ORDER BY id DESC LIMIT 1", (t0,))  # noqa: SLF001
    if before and day_start(now) - _ts(before[0]["time"]) > 7200:
        before = []  # 停机跨天：00:00 前两小时内没有净值记录，前几天的亏损不算进今天，从今天第一条记录算起
    today = bk._q("SELECT equity_usdt FROM paper_ledger WHERE time >= ? ORDER BY id", (t0,))  # noqa: SLF001
    cur = float(bk.equity())
    start = float(before[0]["equity_usdt"]) if before else (float(today[0]["equity_usdt"]) if today else cur)
    low = min([cur] + [float(r["equity_usdt"]) for r in today])
    if start <= 0:
        return {"start": start, "now": 0.0, "worst": 0.0}
    return {"start": start, "now": max(0.0, (start - cur) / start), "worst": max(0.0, (start - low) / start)}


def bot_levels(bk, now: float | None = None) -> list[dict]:
    """账户级 L3：连续止损冷却 + 当日回撤锁。只看本地账本，重启后结果不变。"""
    now = time.time() if now is None else now
    out = []
    dd = daily_drawdown(bk, now)
    if dd["worst"] > 0.025:
        until = day_start(now) + 86400
        out.append({"level": "L3", "name": "当日回撤锁", "why": f"今天净值最多回撤 {dd['worst']:.2%}（> 2.5%），锁到 UTC 00:00",
                    "left": int(until - now)})
    rows = bk._q("SELECT time, symbol, side, reason, realized_pnl_usdt FROM paper_fills WHERE action='close' "  # noqa: SLF001
                 "ORDER BY fill_id DESC LIMIT 40")
    rows = [r for r in reversed(rows) if now - _ts(r["time"]) <= 3600]
    loss = [r for r in rows if r["reason"] in STOP_REASONS and float(r["realized_pnl_usdt"] or 0) < 0]
    until, why = 0.0, ""
    for i, r in enumerate(loss):
        t = _ts(r["time"])
        n = sum(1 for x in loss[: i + 1] if t - _ts(x["time"]) <= 1800)
        if n >= 3 and t + 1800 > until:
            until, why = t + 1800, "30 分钟内 3 笔亏损止损"
    by_sym: dict = {}
    for r in rows:
        prev = by_sym.get(r["symbol"])
        is_loss = r["reason"] in STOP_REASONS and float(r["realized_pnl_usdt"] or 0) < 0
        if prev and is_loss and prev[0] and prev[1] != r["side"] and _ts(r["time"]) - prev[2] <= 1800:
            t = _ts(r["time"])
            if t + 1800 > until:
                until, why = t + 1800, f"{r['symbol']} 来回两次被止损"
        by_sym[r["symbol"]] = (is_loss, r["side"], _ts(r["time"]))
    if until > now:
        out.append({"level": "L3", "name": "连亏冷却", "why": why, "left": int(until - now)})
    return out


def enabled(cfg: dict, key: str) -> bool:
    return bool((cfg.get("strategy") or {}).get(key, DEFAULTS[key]))


DEFAULTS = {"breakers": True, "dyn_size": False, "trailing": False, "stop_mode": "bar"}


def gate(cfg: dict, bk, sym: str, snap: dict | None = None, now: float | None = None) -> list[dict]:
    """开仓前检查。返回生效的熔断列表（空 = 放行）。熔断开关关闭时永远放行。"""
    if not enabled(cfg, "breakers"):
        return []
    return symbol_levels(cfg["venue"], sym, snap, now) + bot_levels(bk, now)


def size_mult(*, side: str, snap: dict | None, dd: float, flip: bool) -> dict:
    """动态仓位系数 M_align × M_vol × M_dd × M_flip（只作用在单笔风险上；单币 20% 等硬上限另算，只缩不放）。"""
    d = 1 if side == "long" else -1
    md = (snap or {}).get("macro_dir") or {}
    agree = [md.get("1d", 0) * d, md.get("1h", 0) * d]
    if all(a > 0 for a in agree):
        m_align, a_why = 1.20, "日线和小时线都同向"
    elif all(a < 0 for a in agree):
        m_align, a_why = 0.50, "逆着日线和小时线"
    else:
        m_align, a_why = 0.90, "大周期方向不一致"
    rm = (snap or {}).get("rho_macro")
    if rm is None:
        m_vol, v_why = 1.0, "ρ_macro 无数据"
    elif rm > 2.5:
        m_vol, v_why = 0.35, f"ρ_macro {rm:.2f} > 2.5"
    elif rm > 1.5:
        m_vol, v_why = 0.65, f"ρ_macro {rm:.2f} > 1.5"
    else:
        m_vol, v_why = 1.0, f"ρ_macro {rm:.2f}"
    m_dd = 1.0 if dd <= 0.01 else (0.5 if dd <= 0.025 else 0.0)
    m_flip = 0.7 if flip else 1.0
    m = m_align * m_vol * m_dd * m_flip
    return {"mult": float(m), "align": m_align, "align_why": a_why, "vol": m_vol, "vol_why": v_why,
            "dd": m_dd, "dd_pct": dd, "flip": m_flip}


# ------------------------------------------------------------------ 移动止损状态（每个机器人一个小文件）
_TLOCK = threading.Lock()


def _tpath(bot: str):
    return DATA_DIR / f"trail_{bot}.json"


def load_trail(bot: str) -> dict:
    try:
        return json.loads(_tpath(bot).read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save_trail(bot: str, d: dict) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = _tpath(bot).with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), "utf-8")
        tmp.replace(_tpath(bot))
    except OSError:
        pass


def trail_update(cfg: dict, bot: str, p, px: float, c_rt: float, now: float | None = None) -> dict:
    """更新一个持仓的移动止损。返回 {"stop": 新止损, "stage": 阶段, "time_stop": bool, "changed": bool}。

    R = 开仓时的止损距离（第一次看到该持仓时记下）。峰值 = 推送价和轮询价里最有利的价格。
    时间止损（180 秒没到 +0.4R）只在“微观止损”模式下生效：4 小时级策略不应 3 分钟就离场。
    """
    now = time.time() if now is None else now
    with _TLOCK:
        st = load_trail(bot)
        rec = st.get(p.symbol)
        if not rec or rec.get("entry_time") != p.entry_time or rec.get("side") != p.side:
            R0 = abs(p.entry_price - p.stop_price)
            rec = {"entry_time": p.entry_time, "side": p.side, "R": R0, "peak": p.entry_price, "stage": 0,
                   "t0": _ts(p.entry_time) or now, "best_r": 0.0}
        d = p.direction
        pk = take_peak(bot, p.symbol, p.side)
        for x in (px, pk):
            if x is not None and math.isfinite(x) and d * (x - rec["peak"]) > 0:
                rec["peak"] = float(x)
        R = float(rec["R"] or 0)
        rec["best_r"] = float(max(rec.get("best_r", 0.0), d * (rec["peak"] - p.entry_price) / R)) if R > 0 else 0.0
        snap = None
        try:
            snap = ratr.snapshot(cfg["venue"], p.symbol, p.market)
        except Exception:  # noqa: BLE001 — 没有 R-ATR 时只做保本档
            snap = None
        r = (snap or {}).get("r") or {}
        pin = any(x["level"] == "L2" for x in symbol_levels(cfg["venue"], p.symbol, None, now))
        new, stage = ratr.trail_stop(side=p.side, entry=p.entry_price, R=R, peak=rec["peak"], cur_stop=p.stop_price,
                                     r5=r.get("5m"), r1=r.get("1m"), c_rt=c_rt, force_stage3=pin)
        rec["stage"] = max(int(rec.get("stage", 0)), stage)
        ts = (enabled(cfg, "trailing") and (cfg.get("strategy") or {}).get("stop_mode") == "micro"
              and now - rec["t0"] >= 180 and rec["best_r"] < 0.4)
        st[p.symbol] = rec
        st = {k: v for k, v in st.items() if k == p.symbol or k in _open_syms(bot)}
        save_trail(bot, st)
    return {"stop": new, "stage": rec["stage"], "time_stop": bool(ts), "changed": new != p.stop_price,
            "peak": rec["peak"], "R": R}


_OPEN: dict = {}


def _open_syms(bot: str) -> set:
    return _OPEN.get(bot, set())


def set_open(bot: str, syms) -> None:
    _OPEN[bot] = set(syms)


def trail_info(bot: str) -> dict:
    return load_trail(bot)


def next_utc_midnight(now: float) -> str:
    return (datetime.fromtimestamp(day_start(now), timezone.utc) + timedelta(days=1)).isoformat()


def feed(venue: str, sym: str, now: float | None = None) -> dict:
    """熔断用到的实时数据（给页面和排查用）：价差、推送延迟、基差、10 秒波动、报价多久没更新。"""
    now = time.time() if now is None else now
    k = (venue.lower(), sym)
    with _lock:
        b = dict(_book.get(k) or {})
        sp = [r for _, r in b.get("spreads") or []]
        lat = list(b.get("lat") or [])
        mv = move_10s(k, now)
    last, mark = b.get("last"), b.get("mark")
    return {"spread": b.get("spread"), "spread_median_1h": _median(sp), "spread_samples": len(sp),
            "latency": _median(lat), "basis": abs(last - mark) / mark if last and mark else None,
            "move_10s": mv, "mark_age": now - b["t_mark"] if b.get("t_mark") else None}


# ------------------------------------------------------------------ 盘口深度（OKX 永续 books5）
# 价格档位 [(价格, 张数)]；张数换算成币要乘合约面值 ct_val（只在引擎线程里查询，推送线程不访问网络）
_depth: dict = {}  # (venue, sym) -> {"bids", "asks", "t", "hist": deque[(t, top5 张数较小一侧)], "bad_until", "why"}
DEPTH_HOLD = 15.0
_CTVAL: dict = {}


def on_book(venue: str, sym: str, bids, asks, now: float | None = None) -> None:
    now = time.time() if now is None else now
    k = (venue.lower(), sym)
    try:
        b = [(float(x[0]), float(x[1])) for x in bids[:5]]
        a = [(float(x[0]), float(x[1])) for x in asks[:5]]
    except (TypeError, ValueError, IndexError):
        return
    if not b or not a:
        return
    with _lock:
        d = _depth.setdefault(k, {"hist": deque(), "bad_until": 0.0, "why": ""})
        d["bids"], d["asks"], d["t"] = b, a, now
        top = min(sum(q for _, q in b), sum(q for _, q in a))
        h = d["hist"]
        if not h or now - h[-1][0] >= 5:
            h.append((now, top))
            while h and now - h[0][0] > 3600:
                h.popleft()
        if len(h) >= 60:
            mean = sum(x for _, x in h) / len(h)
            if mean > 0 and top < 0.3 * mean:
                d["bad_until"], d["why"] = now + DEPTH_HOLD, f"前 5 档挂单只有 1 小时均值的 {top / mean:.0%}"
                s = _st(k)
                s["l1_until"], s["l1_why"] = d["bad_until"], d["why"]


def ct_val(venue: str, sym: str) -> float:
    k = (venue.lower(), sym)
    if k not in _CTVAL:
        try:
            from .market import get_client
            _CTVAL[k] = float(get_client(venue).perp_spec(sym)["ct_val"])
        except Exception:  # noqa: BLE001
            return float("nan")
    return _CTVAL[k]


def book(venue: str, sym: str, max_age: float = 5.0, now: float | None = None) -> dict | None:
    """最近的前 5 档盘口（价格, 币数量）。超过 max_age 秒没更新返回 None。"""
    now = time.time() if now is None else now
    with _lock:
        d = _depth.get((venue.lower(), sym))
        if not d or now - d.get("t", 0) > max_age:
            return None
        bids, asks = list(d["bids"]), list(d["asks"])
    cv = ct_val(venue, sym)
    if not (cv > 0):
        return None
    return {"bids": [(p, q * cv) for p, q in bids], "asks": [(p, q * cv) for p, q in asks]}


def est_slip(bk_: dict | None, side: str, notional: float) -> float | None:
    """按前 5 档模拟吃单：成交均价相对最优价的不利偏离（小数）。side = buy / sell。挂单不够吃完返回 inf。"""
    if not bk_ or notional <= 0:
        return None
    lv = bk_["asks"] if side == "buy" else bk_["bids"]
    if not lv:
        return None
    best, left, cost, qty = lv[0][0], notional, 0.0, 0.0
    for p, q in lv:
        take = min(left, p * q)
        cost += take
        qty += take / p
        left -= take
        if left <= 1e-9:
            break
    if left > 1e-9:
        return float("inf")
    vwap = cost / qty
    return abs(vwap - best) / best


def max_notional_within(bk_: dict | None, side: str, cap: float) -> float | None:
    """滑点不超过 cap 时最多能吃多少名义（只看前 5 档）。"""
    if not bk_:
        return None
    lv = bk_["asks"] if side == "buy" else bk_["bids"]
    if not lv:
        return None
    lo, hi = 0.0, sum(p * q for p, q in lv)
    if (est_slip(bk_, side, hi) or 0) <= cap:
        return hi
    for _ in range(40):
        mid = (lo + hi) / 2
        if (est_slip(bk_, side, mid) or 0) <= cap:
            lo = mid
        else:
            hi = mid
    return lo


def depth_cap(bk_: dict | None, side: str) -> float | None:
    """开仓名义上限 = 平仓那一侧前 5 档挂单总额的 15%（做多看买盘，做空看卖盘）。"""
    if not bk_:
        return None
    lv = bk_["bids"] if side == "long" else bk_["asks"]
    return 0.15 * sum(p * q for p, q in lv)


def open_slip_cap(sym: str) -> float:
    return 0.0005 if is_major(sym) else 0.001


# ------------------------------------------------------------------ 滑点记录与自适应降仓
_SLIP_LOCK = threading.Lock()


def _slip_path():
    return DATA_DIR / "slippage.json"


def record_slip(venue: str, sym: str, slip: float, kind: str) -> None:
    """记录一笔成交的不利滑点（实盘 = 成交均价 vs 参考价；纸面 = 按盘口模拟的预估）。每个币保留最近 10 笔。"""
    if slip is None or not math.isfinite(slip):
        return
    with _SLIP_LOCK:
        try:
            d = json.loads(_slip_path().read_text("utf-8"))
        except (OSError, ValueError):
            d = {}
        k = f"{venue.lower()}:{sym}"
        d[k] = (d.get(k, []) + [{"slip": float(slip), "kind": kind, "t": time.time()}])[-10:]
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            _slip_path().write_text(json.dumps(d), "utf-8")
        except OSError:
            pass


def slip_stats(venue: str, sym: str) -> dict:
    try:
        d = json.loads(_slip_path().read_text("utf-8")).get(f"{venue.lower()}:{sym}", [])
    except (OSError, ValueError):
        d = []
    if not d:
        return {"n": 0, "avg": None, "mult": 1.0}
    avg = sum(x["slip"] for x in d) / len(d)
    lim = 0.0006 if is_major(sym) else 0.0015
    return {"n": len(d), "avg": avg, "limit": lim, "mult": 0.7 if len(d) >= 5 and avg > lim else 1.0}
