"""系统化信号 → 进出场时机 → 纸面执行（默认）/ 实盘（三重闸门）。"""
from __future__ import annotations

import csv
import logging
import math
import threading

import pandas as pd

from . import settings as S
from .live import guard
from .market import MarketDataError, get_client
from .market import cache as mcache
from .market.base import INTERVAL_MS
from . import db
from . import signal_log
from . import ratr, shield
from . import leverage as LV
from .paper import ORDER_COLS, PaperBook
from .paths import OUTPUT_DIR
from .backtest import short_breaker
from .risk import cap_at_entry, size
from .strategy import bar_close_equity, btc_regime_blocks_long, combine, exec_market, exec_signal, indicators, last_cross, market_of, name_vol_mult, port_vol_factor, side_of, trend_ok, chop_ok
from .timeutil import iso, la, sh, utcnow

log = logging.getLogger(__name__)
ADVICE = {1: "做多", -1: "做空", 0: "空仓"}
MARKET_CN = {"spot": "现货", "perp": "USDT 永续", "-": "—"}
_BOOK: PaperBook | None = None  # 主策略账本（data/qtw.sqlite）
_BOT_BOOKS: dict[str, PaperBook] = {}  # 附加机器人账本（data/bot_<id>.sqlite），各自独立资金
_BOOK_LOCK = threading.Lock()
CYCLE_LOCK = threading.Lock()


def bot_of(cfg: dict | None) -> str:
    return (cfg or {}).get("_bot") or "main"


def bot_db_path(bot: str):
    return db.db_path().with_name(f"bot_{bot}.sqlite")


def _fee_map(cfg: dict) -> dict:
    return {m: S.taker_rate(cfg, m) for m in ("spot", "perp")}


def book(cfg: dict | None = None) -> PaperBook:
    """该配置所属机器人的纸面账本（cfg 无 _bot 标记 = 主策略）。"""
    global _BOOK
    bid = bot_of(cfg)
    with _BOOK_LOCK:
        bk = _BOOK if bid == "main" else _BOT_BOOKS.get(bid)
        if bk is None:
            cfg = cfg or S.load()
            conn = None if bid == "main" else db.connect(bot_db_path(bid))
            bk = PaperBook(cfg["risk"]["starting_equity_usdt"], cfg["fees"].get("taker_bps", 4.0), conn=conn,
                           fee_by_market=_fee_map(cfg))
            if bid == "main":
                _BOOK = bk
            else:
                _BOT_BOOKS[bid] = bk
        elif cfg:
            bk.set_fees(float(cfg["fees"].get("taker_bps", 4.0)) / 10_000, _fee_map(cfg))
        if cfg:
            _MARK["venue"] = cfg["venue"]
            _MARK.setdefault("tp", {})[bid] = float((cfg.get("strategy") or {}).get("tp_r", 0) or 0)
            _MARK["tick_stops"] = bool((cfg.get("realtime") or {}).get("tick_stops", True))
        return bk


def all_books() -> list[tuple[str, PaperBook]]:
    out = [("main", _BOOK)] if _BOOK is not None else []
    return out + list(_BOT_BOOKS.items())


def drop_books() -> None:
    """进程退出 / 测试隔离：丢弃缓存的账本对象（数据仍在 SQLite）。"""
    global _BOOK
    with _BOOK_LOCK:
        _BOOK = None
        _BOT_BOOKS.clear()


_MARK = {"venue": None, "dirty": False, "tp": {}, "tick_stops": True}
_TICK = threading.Event()  # 推送价越过止损 / 止盈线 → 立即跑 poll_stops
TICK_STATS = {"triggers": 0, "last_trigger": "", "last_events": [], "running": False}


def _crossed(p, px: float, tp_r: float) -> bool:
    if (p.side == "long" and px <= p.stop_price) or (p.side == "short" and px >= p.stop_price):
        return True
    return take_profit_hit(p, px, {"tp_r": tp_r})


def mark_from_stream(q) -> None:
    """WS/REST 实时报价回调：只给“同交易所 + 同市场”的纸面持仓计价（现货持仓用现货价，永续持仓用永续标记价）。
    价格越过某个持仓的止损 / 止盈线时唤醒止损线程，立即离场（不等 15 秒轮询）。"""
    if q.venue.lower() != _MARK.get("venue"):
        return
    shield.on_quote(q)
    hit = False
    for bid, bk in all_books():
        p = bk.positions.get(q.symbol)
        if p and p.market == q.market:
            bk.mark(q.symbol, q.price, iso(q.ts), q.data_source)
            shield.note_peak(bid, q.symbol, p.side, float(q.price))
            _MARK["dirty"] = True
            if _crossed(p, float(q.price), _MARK.get("tp", {}).get(bid, 0.0)):
                hit = True
    if hit and _MARK.get("tick_stops", True):
        _TICK.set()


def persist_marks() -> bool:
    if _MARK.get("dirty"):
        _MARK["dirty"] = False
        for _, bk in all_books():
            bk.save()
        return True
    return False


def poll_stops_all(cfg: dict | None = None) -> list[str]:
    """所有已启用机器人（主策略 + 附加）各检查一次实时止损 / 止盈。"""
    cfg = cfg or S.load()
    out = []
    ids = S.bot_ids(cfg)
    # 已停用但账本里还有持仓的机器人：止损 / 止盈保护继续生效，直到手动平仓
    ids += [b for b in (cfg.get("bots") or {}) if b not in ids and (b in _BOT_BOOKS or bot_db_path(b).exists())]
    for bid in ids:
        try:
            ev = poll_stops(S.bot_cfg(cfg, bid))
        except KeyError:
            continue
        out += [f"[{bid}] {e}" if bid != "main" else e for e in ev]
    return out


_tick_stop = threading.Event()
_tick_thread: threading.Thread | None = None


def _tick_loop():
    import time
    TICK_STATS["running"] = True
    try:
        while not _tick_stop.is_set():
            if not _TICK.wait(1.0):
                continue
            _TICK.clear()
            if CYCLE_LOCK.locked():  # 完整周期正在跑：稍后重试，不丢这次触发
                time.sleep(0.5)
                _TICK.set()
                continue
            try:
                ev = poll_stops_all()
            except Exception as e:  # noqa: BLE001 — 止损线程不能死
                log.warning("实时止损检查失败：%s", e)
                ev = []
            TICK_STATS["triggers"] += 1
            TICK_STATS["last_trigger"] = iso(utcnow())
            if ev:
                TICK_STATS["last_events"] = ev[-10:]
            time.sleep(1.0)  # 节流：报价失败时不会每个 tick 都打 REST
    finally:
        TICK_STATS["running"] = False


def start_tick_watcher() -> None:
    global _tick_thread
    if _tick_thread and _tick_thread.is_alive():
        return
    _tick_stop.clear()
    _tick_thread = threading.Thread(target=_tick_loop, name="qtw-tick-stops", daemon=True)
    _tick_thread.start()


def stop_tick_watcher(timeout: float = 3.0) -> None:
    _tick_stop.set()
    t = _tick_thread
    if t and t.is_alive():
        t.join(timeout=timeout)


def take_profit_hit(p, px: float, st: dict) -> bool:
    """固定止盈（与回测同一公式）：目标价 = 入场价 ± tp_r × |入场价 − 止损价|；tp_r = 0 关闭。"""
    k = float(st.get("tp_r", 0) or 0)
    R = abs(p.entry_price - p.stop_price)
    if k <= 0 or R <= 0:
        return False
    return p.direction * (px - (p.entry_price + p.direction * k * R)) >= 0


def _native_path():
    from .paths import DATA_DIR
    return DATA_DIR / "native_stops.json"


def _native_store(venue: str, sym: str, ids: list) -> None:
    import json
    try:
        d = json.loads(_native_path().read_text("utf-8"))
    except (OSError, ValueError):
        d = {}
    d[f"{venue}:{sym}"] = list(ids)
    _native_path().write_text(json.dumps(d), "utf-8")


def _native_cancel(cfg, tr, sym: str) -> None:
    """平仓前撤掉该币在交易所端挂着的兜底止损单（撤不掉只记录：reduceOnly 单在仓位平掉后不会反向开仓）。"""
    import json
    try:
        d = json.loads(_native_path().read_text("utf-8"))
    except (OSError, ValueError):
        return
    ids = d.pop(f"{cfg['venue']}:{sym}", None)
    if not ids or not hasattr(tr, "cancel_native_stops"):
        return
    try:
        tr.cancel_native_stops(cfg, sym, ids)
        _native_path().write_text(json.dumps(d), "utf-8")
    except Exception as e:  # noqa: BLE001
        log.warning("撤销兜底止损失败 %s：%s", sym, e)


def _book_limits(venue: str, sym: str, side: str, z, flip: bool):
    """盘口防滑点（OKX 永续前 5 档）：开仓名义 ≤ 平仓侧前 5 档 15%、≤ 滑点帽内能吃到的量；
    反手的开仓腿预估滑点 ≥ 0.06% 时这次不开（旧仓已平，留在空仓，下次检查再试）。没有盘口推送时不限制。"""
    import dataclasses
    bk_ = shield.book(venue, sym)
    if bk_ is None:
        return z, ""
    o_side = "buy" if side == "long" else "sell"
    if flip:
        es = shield.est_slip(bk_, o_side, z.notional)
        if es is not None and es >= 0.0006:
            return z, f"反手开仓腿预估滑点 {es:.3%}"
    caps = [c for c in (shield.depth_cap(bk_, side), shield.max_notional_within(bk_, o_side, shield.open_slip_cap(sym))) if c is not None]
    lim = min(caps) if caps else None
    if lim is not None and z.notional > lim:
        n = max(0.0, lim)
        z = dataclasses.replace(z, notional=n, qty=n / (z.notional / z.qty) if z.qty else 0.0, capped_by="depth")
    return z, ""


def exit_price(p, px: float, reason: str) -> float:
    """强平按破产价结算（亏掉整笔逐仓保证金），其余按当前价。"""
    if reason == "强平" and float(getattr(p, "leverage", 1) or 1) > 1:
        return LV.bankrupt_price(p.side, p.entry_price, p.leverage)
    return px


_INST_MAX: dict = {}


def inst_max_lev(venue: str, sym: str) -> float | None:
    """交易所该合约允许的最大杠杆（公共接口，缓存 1 天）；拿不到返回 None（只按设置的上限）。"""
    import time as _t
    k = (venue, sym)
    hit = _INST_MAX.get(k)
    if hit and _t.time() - hit[1] < 86400:
        return hit[0]
    try:
        v = get_client(venue).perp_spec(sym).get("max_lev")
    except Exception:  # noqa: BLE001
        v = None
    _INST_MAX[k] = (v, _t.time())
    return v


def stop_reason(cfg, bk, p, px: float) -> str | None:
    """持仓离场检查（run_cycle 与实时止损共用）。先用现有止损线判断（不等网络），
    没触发再按移动止损更新止损线（只朝有利方向）后再判断一次。"""
    st = cfg.get("strategy") or {}
    trailing = shield.enabled(cfg, "trailing")

    def crossed():
        return (p.side == "long" and px <= p.stop_price) or (p.side == "short" and px >= p.stop_price)

    def label():
        rec = shield.trail_info(bot_of(cfg)).get(p.symbol) or {}
        moved = trailing and rec.get("entry_time") == p.entry_time and int(rec.get("stage", 0)) > 0
        return "移动止损" if moved else "ATR止损"

    if getattr(p, "liq_price", 0) and LV.crossed(p.side, px, p.liq_price):
        return "强平"  # 逐仓：价格越过强平价，整笔保证金亏光（按破产价结算，见 exit_price）
    if crossed():
        return label()
    if trailing:
        try:
            tu = shield.trail_update(cfg, bot_of(cfg), p, px, 2 * bk.fee_for(p.market))
            if tu["changed"]:
                p.stop_price = tu["stop"]
            if tu["time_stop"]:
                return "时间止损"
            if crossed():
                return label()
        except Exception as e:  # noqa: BLE001 — 移动止损失败时保留原止损
            log.warning("移动止损更新失败 %s：%s", p.symbol, e)
    if take_profit_hit(p, px, st):
        return "止盈"
    return None


def poll_stops(cfg: dict | None = None) -> list[str]:
    """Worker 周期之间用最新公共价检查 ATR 止损，避免最多等 interval_sec 才离场。

    只平仓已触及止损的纸面持仓；信号反转仍由 run_cycle 处理。拿不到报价就跳过该币。
    """
    events: list[str] = []
    if not CYCLE_LOCK.acquire(blocking=False):
        return events  # 正在跑完整周期，让 run_cycle 自己处理
    try:
        cfg = cfg or S.load()
        bk = book(cfg)
        venue = cfg["venue"]
        if not bk.positions:
            return events
        touched = False
        for s, p in list(bk.positions.items()):
            try:
                px, kind, q = _quote(venue, s, p.market)
            except MarketDataError:
                continue
            bk.mark(s, px, iso(q.ts), q.data_source)
            touched = True
            why = stop_reason(cfg, bk, p, px)
            if not why:
                continue
            side = p.side
            qty = p.qty
            mkt = p.market
            if why != "止盈" or not (cfg.get("strategy") or {}).get("tp_reentry", False):
                bk.blocks[s] = p.direction
            px = exit_price(p, px, why)
            pnl = bk.close(s, px, kind, why, venue, data_source=q.data_source, price_time=iso(q.ts))
            _route(cfg, s, mkt, "close_long" if side == "long" else "close_short", qty, px)
            events.append(f"{s} 平{('多' if side == 'long' else '空')} @ {px:g}（{why}·实时，盈亏 {pnl:+.2f}）")
        shield.set_open(bot_of(cfg), bk.positions)
        if events:
            bk.snapshot("；".join(events)[:240])
            export_paper_csv(cfg)
        elif touched:
            bk.save()
        return events
    finally:
        CYCLE_LOCK.release()



def _quote(venue: str, sym: str, market: str):
    """真实公共报价：现货最新价 / 永续标记价。

    优先用官方公共 WebSocket 推送的最新值（≤ 30 秒内），否则走官方公共 REST。
    失败抛 MarketDataError，绝不回退到虚构价格。
    """
    from . import stream
    q = stream.latest(venue, sym, market, max_age_sec=30)
    if q is None:
        q = get_client(venue).quote(sym, market)
    return q.price, q.kind, q




_SB_CACHE: dict = {}


def _short_breaker_state(frames: dict, cfg: dict) -> dict:
    """空头熔断当前状态（影子只做空账本，按最新已收盘 K 线缓存）。失败时不熔断并给出原因。"""
    st = cfg["strategy"]
    if not st.get("short_breaker_bars") or not cfg["risk"].get("allow_perp_short"):
        return {"blocked_now": False, "trailing_pnl": 0.0, "bars": 0, "error": ""}
    try:
        last = max(str(df["open_time"].iloc[-1]) for m in frames.values() for df in m.values())
        key = (cfg["venue"], last, repr(sorted(st.items())), repr(sorted(cfg["risk"].items())), tuple(cfg["symbols"]), repr(sorted(cfg["fees"].items())))
        if key not in _SB_CACHE:
            _SB_CACHE.clear()
            r = short_breaker({"spot": frames.get("spot", {}), "perp": frames.get("perp", {})}, cfg)
            _SB_CACHE[key] = {"blocked_now": r["blocked_now"], "trailing_pnl": r["trailing_pnl"], "bars": r["bars"], "error": ""}
        return _SB_CACHE[key]
    except Exception as e:  # noqa: BLE001 — 熔断只是附加过滤，数据不足时不阻断主流程
        log.warning("空头熔断计算失败：%s", e)
        return {"blocked_now": False, "trailing_pnl": 0.0, "bars": int(st.get("short_breaker_bars") or 0), "error": str(e)}




def _held_row_without_signal(pos, eq: float, error: str, *, in_universe: bool, halted: bool) -> dict:
    """K 线不可用时仍展示持仓的真实止损与状态，避免持仓从信号列表消失。"""
    notional = abs(pos.qty * pos.mark_price)
    if halted:
        state = "halted"
    elif not in_universe:
        state = "held_outside"
    else:
        state = "holding"
    return {
        "symbol": pos.symbol, "market": pos.market, "market_cn": MARKET_CN.get(pos.market, pos.market),
        "side": pos.side, "signal": 0, "advice": ADVICE[pos.direction], "signal_market": pos.market,
        "ref_price": pos.mark_price, "ref_price_kind": "mark" if pos.market == "perp" else "last",
        "ref_price_time": pos.mark_time, "ref_price_source": pos.mark_source,
        "stop_price": pos.stop_price, "stop_source": "position", "stop_side": pos.side,
        "position_entry": pos.entry_price, "position_side": pos.side,
        "target_notional_usdt": notional, "target_qty": pos.qty,
        "target_weight": (notional / eq) if eq else 0,
        "risk_usdt": abs(pos.qty * (pos.stop_price - pos.mark_price)) if pos.direction * (pos.mark_price - pos.stop_price) > 0 else 0.0,
        "state": state, "in_universe": in_universe, "halted": halted,
        "error": "", "warning": error, "entry_timing": f"持有中：{pos.entry_time} 以 {pos.entry_price:g} 入场",
        "exit_timing": f"价格触及持仓止损 {pos.stop_price:g}（按入场价）时离场；信号因 K 线不可用暂无法判断",
    }


def _btc_regime_state(cfg: dict) -> dict:
    """BTC 熊市体制过滤（与回测同口径）：最新已收盘 BTC 现货收盘 < SMA_N 时不新开多单。
    BTC K 线取不到时不拦（并返回错误文本），历史不足 N 根时同样不拦。"""
    st = cfg["strategy"]
    n = int(st.get("btc_regime_ma", 0) or 0)
    if not n:
        return {"n": 0, "blocked": False, "error": ""}
    try:
        df = mcache.candles(cfg["venue"], "BTCUSDT", st.get("btc_regime_interval") or st["interval"], n + 5, "spot")
        b = btc_regime_blocks_long(df["close"], n)
        return {"n": n, "blocked": bool(b.iloc[-1]) if len(b) else False, "error": ""}
    except Exception as e:  # noqa: BLE001 —— 真实错误原样上报
        return {"n": n, "blocked": False, "error": str(e)}


BARS_PER_YEAR_MS = 365 * 24 * 3600 * 1000


def vol_scaled_cfg(cfg: dict, bk) -> dict:
    """可选组合波动率目标（strategy.port_vol_target > 0 才生效，默认关闭）：
    用账本按 K 线周期分桶后的收盘权益，取最近 port_vol_lookback 根算 k = min(1, 目标/年化σ)，
    返回单笔风险上限、单币权重上限都 × k 的配置副本（总敞口上限不变；只缩不放）；
    历史不足 lookback+1 根时 k = 1，与回测一致。已缩放过的配置原样返回。"""
    if "_pv_k" in cfg:
        return cfg
    st, rk = cfg["strategy"], cfg["risk"]
    t = float(st.get("port_vol_target", 0) or 0)
    k = 1.0
    if t > 0:
        ms = INTERVAL_MS[st["interval"]]
        k = port_vol_factor(bar_close_equity(bk.ledger(), ms), t, int(st.get("port_vol_lookback", 180) or 180), BARS_PER_YEAR_MS / ms)
    out = {**cfg, "_pv_k": k, "_pv_base_risk": rk}
    if k < 1.0:
        out["risk"] = {**rk, "max_risk_per_trade": float(rk["max_risk_per_trade"]) * k,
                       "max_weight_per_name": float(rk["max_weight_per_name"]) * k}
    return out


def listed_symbols(cfg: dict, bk=None) -> list[str]:
    """标的池 ∪ 当前持仓：已移出池但仍持有的标的也要出现在信号列表里，并继续接受止损 / 信号离场。"""
    out = []
    for s in list(cfg.get("symbols") or []) + list((bk or book(cfg)).positions):
        if s and s not in out:
            out.append(s)
    return out


def compute_signals(cfg: dict, with_quotes: bool = True) -> dict:
    cfg = vol_scaled_cfg(cfg, book(cfg))
    st, rk = cfg["strategy"], cfg["risk"]
    venue = cfg["venue"]
    is_flow = st.get("kind") == "taker_flow"
    xm = "perp" if is_flow else exec_market(st)
    need = max(st["lookback_bars"], st["slow_ma"] + st["atr_period"] + 5, int(st.get("trend_ma", 0) or 0) + 5,
               int(st.get("chop_n", 0) or 0) + 5)
    cn, cmax = int(st.get("chop_n", 0) or 0), float(st.get("chop_max", 50) or 50)
    nv_t, nv_l = float(st.get("name_vol_target", 0) or 0), int(st.get("name_vol_lookback", 120) or 120)
    if nv_t > 0:
        need = max(need, nv_l + 5)  # 单币波动率封顶需要 lookback+1 根收盘
    if st.get("short_breaker_bars"):
        need = max(need, 400)  # 影子账本需要足够历史
    bk = book(cfg)
    syms = listed_symbols(cfg, bk)
    if is_flow:  # 主动量机器人只用永续 K 线（ATR 止损 / 价格），不拉现货
        frames, errs = mcache.many(venue, syms, st["interval"], need, markets=("perp",))
    else:
        frames, errs = mcache.many(venue, syms, st["interval"], need)
    if is_flow:
        frames.setdefault("spot", {})
    sb = _short_breaker_state(frames, cfg)
    rg = _btc_regime_state(cfg)
    eq = bk.equity()
    step = pd.Timedelta(milliseconds=INTERVAL_MS[st["interval"]])
    rows = []
    universe = set(cfg.get("symbols") or [])
    for sym in syms:
        ind = {}
        for m in ("spot", "perp"):
            df = frames.get(m, {}).get(sym)
            if df is not None and len(df) >= st["slow_ma"] + 1:
                ind[m] = indicators(df, st["fast_ma"], st["slow_ma"], st["atr_period"], st.get("confirm_bars", 1), st.get("trend_ma", 0), cn)
                ind[m].attrs.update(df.attrs)
        if not ind:
            pos = bk.positions.get(sym)
            err = "；".join(v for k, v in errs.items() if k.startswith(sym + ":")) or "K 线不足"
            if pos:
                rows.append(_held_row_without_signal(pos, eq, err, in_universe=sym in universe, halted=sym in bk.halts))
            else:
                rows.append({"symbol": sym, "error": err, "in_universe": sym in universe})
            continue
        flow_detail = None
        if is_flow and "perp" in ind:
            # 主动买卖量机器人：用多周期主动量信号替换双均线信号（K 线只用于 ATR 止损和价格）
            from . import flow as _flow
            fs, flow_detail = _flow.signal_series(venue, sym, st, ind["perp"]["close_time"])
            ind["perp"]["signal"] = fs.to_numpy()
        ssig = int(ind["spot"]["signal"].iloc[-1]) if "spot" in ind else 0
        psig = int(ind["perp"]["signal"].iloc[-1]) if "perp" in ind else 0
        sig = int(exec_signal([ssig], [psig], xm)[0])
        side, mkt = side_of(sig), market_of(sig, xm)
        if xm == "perp":
            use = "perp" if "perp" in ind else "spot"  # 永续 K 线缺失时只展示现货，不会据此入场
        else:
            use = mkt if mkt in ind else ("spot" if "spot" in ind else "perp")
        src = ind[use]
        last = src.iloc[-1]
        # 合成信号序列（两市场按开盘时间对齐）→ 信号起始时间
        if xm == "perp":
            j = src[["open_time", "close_time", "signal"]].copy()
            if use != "perp":
                j["signal"] = 0
        elif "spot" in ind and "perp" in ind:
            j = ind["spot"][["open_time", "close_time", "signal"]].merge(
                ind["perp"][["open_time", "signal"]], on="open_time", suffixes=("_s", "_p"))
            j["signal"] = combine(j["signal_s"], j["signal_p"])
        else:
            j = src[["open_time", "close_time", "signal"]].copy()
            if "perp" not in ind:
                j["signal"] = combine(j["signal"], [0] * len(j))
            else:
                j["signal"] = combine([0] * len(j), j["signal"])
        cross = last_cross(j)
        prev_sig = None  # 上一段信号（当前信号段开始前的方向），供信号变化日志使用
        if cross is not None:
            hit = j.index[j["close_time"].eq(cross)]
            if len(hit):
                at = j.index.get_loc(hit[-1])
                prev_sig = int(j["signal"].iloc[at - 1]) if at > 0 else None
        as_of = last["close_time"]
        warn = [f"{m} 数据不可用：{errs.get(f'{sym}:{m}', 'K 线不足')}" for m in (("perp",) if is_flow else ("spot", "perp")) if m not in ind]
        if xm == "perp" and "perp" not in ind:
            warn.append("多空都走永续：永续 K 线不可用，本标的暂不交易")
        if "spot" in ind and "perp" in ind and ind["spot"]["close_time"].iloc[-1] != ind["perp"]["close_time"].iloc[-1]:
            warn.append("现货与永续最新收盘 K 线时间不一致")
        row = {
            "symbol": sym, "rule_id": st["rule_id"], "signal": sig, "advice": ADVICE[sig], "side": side,
            "market": mkt, "market_cn": MARKET_CN[mkt], "signal_market": use,
            "spot_signal": ssig, "perp_signal": psig, "conflict": bool(xm == "split" and ssig == 1 and psig == -1),
            "exec_market": xm, "bot": bot_of(cfg),
            "bar_close": float(last["close"]),
            "sma_fast": float(last["sma_fast"]), "sma_slow": float(last["sma_slow"]), "atr": float(last["atr"]),
            "spot_close": float(ind["spot"]["close"].iloc[-1]) if "spot" in ind else None,
            "perp_close": float(ind["perp"]["close"].iloc[-1]) if "perp" in ind else None,
            "as_of": iso(as_of.to_pydatetime()), "as_of_la": la(as_of.to_pydatetime()),
            "as_of_sh": sh(as_of.to_pydatetime()),
            "signal_since": iso(cross.to_pydatetime()) if cross is not None else "",
            "prev_run_close": iso((cross - step).to_pydatetime()) if cross is not None else "",
            "next_check": iso((as_of + step).to_pydatetime()), "next_check_la": la((as_of + step).to_pydatetime()),
            "next_check_sh": sh((as_of + step).to_pydatetime()),
            "venue": venue, "data_source": src.attrs.get("data_source", ""), "source_host": src.attrs.get("source_host", ""),
            "fetched_at": src.attrs.get("fetched_at", ""), "candle_cache": src.attrs.get("cache", ""),
            "error": "", "warning": "；".join(warn), "prev_signal": prev_sig,
        }
        if flow_detail is not None:
            row["flow"] = flow_detail
        px, kind = float(last["close"]), "bar_close"
        if with_quotes and mkt != "-":
            try:
                px, kind, q = _quote(venue, sym, mkt)
                row.update(ref_price_time=iso(q.ts), ref_price_source=q.data_source, ref_price_host=q.source_host)
            except MarketDataError as e:
                row["error"] = f"报价失败：{e}"
        row["ref_price"], row["ref_price_kind"] = px, kind
        pos = bk.positions.get(sym)
        # 单币波动率封顶：用信号所在市场（perp 模式=永续；split 模式 多=现货、空=永续）最近已收盘 K 线算 m，与回测第 i 根用 m_{i-1} 一致
        nvm = float(name_vol_mult(src["close"].to_numpy(), nv_t, nv_l, BARS_PER_YEAR_MS / INTERVAL_MS[st["interval"]])[-1]) if nv_t > 0 else 1.0
        row["name_vol_mult"] = nvm
        z = size(side=side, equity=eq, price=px, atr=row["atr"], max_risk=rk["max_risk_per_trade"] * nvm,
                 max_weight=rk["max_weight_per_name"] * nvm, atr_mult=st["atr_stop_mult"], lev=LV.params(rk, mkt))
        row.update({"target_notional_usdt": z.notional, "target_qty": z.qty, "target_weight": z.weight,
                    "stop_price": z.stop_price, "stop_pct": z.stop_pct, "risk_usdt": z.risk_usdt, "capped_by": z.capped_by,
                    "leverage": z.leverage, "liq_price": z.liq_price, "_z": z})
        blocked = block_active(bk, sym, row)
        tl = int(st.get("trend_ma", 0) or 0)
        tma = float(last["trend_ma"]) if tl else float("nan")
        tok = trend_ok(sig, float(last["close"]), tma, tl)
        row.update({"trend_ma": tma if tl else None, "trend_ok": bool(tok)})
        if cn:
            cv = float(last["chop"])
            row["chop"] = cv if cv == cv else None
            if sig != 0 and not chop_ok(cv, cn, cmax):
                row["chop_ok"] = False
        if rg["n"]:
            row["btc_regime_block_long"] = bool(rg["blocked"])
            if sig > 0 and rg["blocked"]:
                row["regime_ok"] = False
        row["suggested_stop_price"] = z.stop_price
        row["in_universe"] = sym in universe
        row["halted"] = sym in bk.halts
        if pos:
            # 已有持仓：始终展示账本里按入场价计算的真实止损（不是按现价重算的建议止损）
            entry = f"持有中：{pos.entry_time} 以 {pos.entry_price:g} 入场"
            exit_ = f"出现反向/归零信号（下次收盘检查 {row['next_check_sh']}）或价格触及止损 {pos.stop_price:g} 时离场"
            row["stop_price"] = pos.stop_price
            row["stop_source"] = "position"
            row["position_entry"] = pos.entry_price
            row["stop_side"] = pos.side
            if pos.side != side:
                state = "exit_pending"
                exit_ = f"信号已转为{ADVICE[sig]}，等待离场；持仓止损仍为 {pos.stop_price:g}（按入场价）"
            elif row["halted"]:
                state = "halted"
            elif not row["in_universe"]:
                state = "held_outside"
            else:
                state = "holding"
        elif sig == 0:
            entry, exit_, state = "无信号，保持空仓", "—", "flat"
            row["stop_source"] = "suggested"
            row["stop_side"] = side
        elif blocked:
            entry = "已止损，观望中：等待信号方向改变后再入场"
            exit_, state = "—", "blocked"
            row["stop_source"] = "suggested"
            row["stop_side"] = side
        elif sig < 0 and sb["blocked_now"]:
            entry = f"空头熔断中：最近 {sb['bars']} 根 K 线影子空单合计 {sb['trailing_pnl']:+.2f} USDT，暂不新开空单（转正后恢复）"
            exit_, state = "—", "short_paused"
            row["stop_source"] = "suggested"
            row["stop_side"] = side
        elif sig > 0 and row.get("regime_ok") is False:
            entry = f"BTC 熊市过滤中：BTC 现货收盘低于 SMA{rg['n']}，暂不新开多单（BTC 站回均线后恢复；已有持仓不受影响）"
            exit_, state = "—", "regime_wait"
            row["stop_source"] = "suggested"
            row["stop_side"] = side
        elif row.get("chop_ok") is False:
            cv = row.get("chop")
            entry = f"震荡指数闸门：CHOP{cn} = {cv:.1f} > {cmax:g}（震荡市），暂不新开 / 反手开仓（CHOP 回落后恢复；已有持仓不受影响）" if cv is not None else f"震荡指数 CHOP{cn} 尚未形成，暂不新开仓"
            exit_, state = "—", "chop_wait"
            row["stop_source"] = "suggested"
            row["stop_side"] = side
        elif not tok:
            where = "下方" if sig > 0 else "上方"
            entry = f"信号有效，但收盘价在 SMA{tl} 趋势线{where}（趋势线 {tma:.6g}）：暂不开新仓"
            exit_, state = "—", "trend_wait"
            row["stop_source"] = "suggested"
            row["stop_side"] = side
        else:
            entry = f"信号自 {row['signal_since'] or '数据起点'} 生效 → 下一个执行周期按最新{('现货价' if mkt == 'spot' else '标记价')}入场"
            exit_ = (f"止损 {z.stop_price:.6g}（{st['atr_stop_mult']}×ATR）；或主动量综合分回到离场线 {st.get('flow_exit', 0):g} 时离场" if is_flow
                     else f"止损 {z.stop_price:.6g}（{st['atr_stop_mult']}×ATR）；或收盘出现反向交叉时离场")
            state = "entry_pending"
            row["stop_source"] = "suggested"
            row["stop_side"] = side
        row.update({"entry_timing": entry, "exit_timing": exit_, "state": state,
                    "position_side": pos.side if pos else "flat"})
        rows.append(row)
    # 待入场标的：按剩余总敞口等比缩放后的建议仓位
    pend = {r["symbol"]: r for r in rows if r.get("state") == "entry_pending"}
    alloc = LV.allocate({s: r["_z"] for s, r in pend.items()}, equity=eq, rk=rk, gross=bk.gross(),
                        open_margin=bk.margin(), open_risk=bk.open_risk(), fee=bk.fee)
    for s, r in pend.items():
        if alloc[s] < r["target_notional_usdt"] - 1e-9:
            r["capped_by"] = "gross"
        r["target_notional_usdt"] = alloc[s]
        r["target_qty"] = alloc[s] / r["ref_price"] if r["ref_price"] else 0
        r["target_weight"] = alloc[s] / eq if eq else 0
        r["risk_usdt"] = alloc[s] * r["stop_pct"]
    led = bk.ledger()
    for r in rows:  # 已持仓的显示实际仓位，并用开仓数据回填真正收紧仓位的约束
        p = bk.positions.get(r["symbol"])
        if p and r.get("state") in ("holding", "exit_pending", "held_outside", "halted"):
            r["target_notional_usdt"] = abs(p.qty * p.mark_price)
            r["leverage"], r["liq_price"] = float(p.leverage or 1.0), float(p.liq_price or 0.0)
            r["target_qty"] = p.qty
            r["target_weight"] = r["target_notional_usdt"] / eq if eq else 0
            r["risk_usdt"] = abs(p.qty * (p.stop_price - p.mark_price)) if p.direction * (p.mark_price - p.stop_price) > 0 else 0.0
            r["capped_by"] = cap_at_entry(
                entry_notional=p.notional_entry, entry_price=p.entry_price, stop_price=p.stop_price,
                entry_equity=_equity_near(led, p.entry_time, bk.starting),
                max_risk=cfg["_pv_base_risk"]["max_risk_per_trade"], max_weight=cfg["_pv_base_risk"]["max_weight_per_name"] * float(p.leverage or 1.0))
    for r in rows:
        r.pop("_z", None)
    return {"generated_at": iso(utcnow()), "generated_at_la": la(utcnow()), "generated_at_sh": sh(utcnow()),
            "venue": venue, "bot": bot_of(cfg), "exec_market": xm, "interval": st["interval"], "equity": eq, "short_breaker": sb, "btc_regime": rg, "port_vol_k": cfg["_pv_k"],
            "rows": rows, "errors": errs}


def _equity_near(ledger: list[dict], when: str, fallback: float) -> float:
    """Ledger equity at or just before entry; else the first snapshot / starting capital."""
    if not ledger:
        return fallback
    before = [float(r["equity_usdt"]) for r in ledger if r.get("time") and when and r["time"] <= when]
    if before:
        return before[-1]
    return float(ledger[0].get("equity_usdt") or fallback)


def _log_order(cfg=None, **kw):
    book(cfg).log_order(**kw)


def _trader(cfg):
    from . import vault
    keys = vault.get_keys(cfg["venue"])
    if not keys:
        return None
    if cfg["venue"] == "okx":
        from .live.okx import OkxTrader
        return OkxTrader(keys, demo=cfg["live"]["okx_demo"])
    from .live.gate import GateTrader
    return GateTrader(keys, testnet=cfg["live"]["gate_testnet"])


def block_active(bk, sym: str, row: dict) -> bool:
    """止损锁是否仍然有效，与回测一致：止损之后只要有任一根已收盘 K 线的信号与被锁方向不同，就解锁。
    引擎可能错过中间的检查（停机/暂停），所以除了看最新信号，还看当前信号段之前那一段的
    最后一根 K 线是否在止损成交之后收盘。"""
    b = bk.blocks.get(sym)
    sig = int(row.get("signal") or 0)
    if not b or sig != b:
        return False
    prev_end, stop_t = row.get("prev_run_close") or "", bk.last_stop_time(sym)
    if prev_end and stop_t:
        try:
            if pd.Timestamp(prev_end) > pd.Timestamp(stop_t):
                return False
        except (ValueError, TypeError):
            pass
    return True


def _route(cfg, sym, market, action, qty, price, stop: float | None = None, partial: bool = False, lev: float | None = None):
    """纸面执行之外，若实盘闸门全部通过才会发单；否则只记录被拦截原因。"""
    # 附加机器人只做纸面：同一交易所账户里两套策略的仓位会互相抵消，实盘只允许主策略
    mode = "live" if S.live_armed(cfg) and bot_of(cfg) == "main" else "paper"
    if mode == "paper":
        _log_order(cfg, mode="paper", venue=cfg["venue"], symbol=sym, market=market, action=action, qty=qty,
                   ref_price=price, status="paper_filled", detail="纸面成交")
        return "paper_filled"
    ok, reasons = guard.check(cfg, cfg["venue"])
    if not ok:
        _log_order(cfg, mode="live", venue=cfg["venue"], symbol=sym, market=market, action=action, qty=qty,
                   ref_price=price, status="blocked", detail="；".join(reasons))
        return "blocked"
    try:
        tr = _trader(cfg)
        spec = get_client(cfg["venue"]).perp_spec(sym) if market == "perp" else None
        if spec is not None and (cfg.get("live") or {}).get("ioc_open") and action.startswith("open_"):
            spec = {**spec, "ioc_cap": 0.0005 if shield.is_major(sym) else 0.001}
        if spec is not None and lev:
            spec = {**spec, "lever": lev}  # 开仓前在交易所把该合约设成这个逐仓杠杆
        lv = cfg.get("live") or {}
        closing = action.startswith("close_")
        if market == "perp" and closing and not partial:
            _native_cancel(cfg, tr, sym)
        if market == "perp" and closing and lv.get("ioc_close") and spec and hasattr(tr, "close_tiered"):
            res = tr.close_tiered(cfg, sym, action, qty, price, spec)  # 三波限价 IOC，剩余市价
        else:
            res = tr.place_order(cfg, sym, market, action, qty, price, spec)
        if market == "perp" and not closing and not partial and stop and lv.get("native_stops") and spec and hasattr(tr, "place_native_stops"):
            try:
                ids = tr.place_native_stops(cfg, sym, "long" if action == "open_long" else "short", qty, price, abs(price - stop), spec)
                _native_store(cfg["venue"], sym, ids)
            except Exception as e:  # noqa: BLE001 — 兜底止损失败只记录，本地止损仍然有效
                _log_order(cfg, mode="live", venue=cfg["venue"], symbol=sym, market=market, action="native_stop", qty=qty,
                           ref_price=price, status="error", detail=f"交易所端兜底止损下单失败：{e}"[:300])
        detail = str(res)[:300]
        try:
            avg = tr.fill_price(res, sym, market) if hasattr(tr, "fill_price") else None
            if avg and price:
                buy = action in ("open_long", "close_short")
                slip = ((avg - price) if buy else (price - avg)) / price
                shield.record_slip(cfg["venue"], sym, slip, "live")
                detail = f"成交均价 {avg:g}，滑点 {slip:+.3%}；" + detail
        except Exception as e:  # noqa: BLE001 — 查成交失败不影响下单结果
            log.warning("查询成交均价失败 %s：%s", sym, e)
        _log_order(cfg, mode="live", venue=cfg["venue"], symbol=sym, market=market, action=action, qty=qty,
                   ref_price=price, status="sent", detail=detail[:300])
        return "sent"
    except Exception as e:  # noqa: BLE001
        _log_order(cfg, mode="live", venue=cfg["venue"], symbol=sym, market=market, action=action, qty=qty,
                   ref_price=price, status="error", detail=str(e)[:300])
        return "error"


_SHIELD_LAST: dict = {}  # bot -> 最近一次周期被熔断拦下的开仓


def run_cycle(cfg: dict | None = None, note: str = "") -> dict:
    with CYCLE_LOCK:
        cfg = cfg or S.load()
        bk = book(cfg)
        cfg = vol_scaled_cfg(cfg, bk)  # 可选组合波动率目标：入场与调仓的风险/权重上限 × k（默认关闭 k=1）
        venue, st, rk = cfg["venue"], cfg["strategy"], cfg["risk"]
        sig = compute_signals(cfg, with_quotes=False)
        events, errors = [], dict(sig["errors"])
        events_f: list[str] = []
        rows = {r["symbol"]: r for r in sig["rows"] if not r.get("error")}
        # 1) 用最新公共价格给持仓计价
        prices = {}
        for s, p in list(bk.positions.items()):
            try:
                px, kind, q = _quote(venue, s, p.market)
                prices[s] = (px, kind, q)
                bk.mark(s, px, iso(q.ts), q.data_source)
            except MarketDataError as e:
                errors[s] = f"报价失败：{e}"
        # 1b) 永续资金费（官方已结算费率；纸面账本记一笔 funding 流水）
        events_f = accrue_funding(cfg, bk)
        # 2) 离场：信号改变 / 触及止损
        flipped: set = set()  # 本周期因信号反向而平掉、接下来要开反向仓的币（反手：仓位 × 0.7、止损 k=0.9）
        for s, p in list(bk.positions.items()):
            if s not in prices:
                continue
            px, kind, q = prices[s]
            reason = None
            row = rows.get(s)
            if row and row.get("side") != p.side and s not in bk.halts:
                reason = "信号反转" if row.get("side") != "flat" else "信号转空仓"
                if row.get("side") in ("long", "short"):
                    flipped.add(s)
            else:
                reason = stop_reason(cfg, bk, p, px)
                if reason and (reason != "止盈" or not st.get("tp_reentry", False)):
                    bk.blocks[s] = p.direction
            if reason:
                px = exit_price(p, px, reason)
                pnl = bk.close(s, px, kind, reason, venue, data_source=q.data_source, price_time=iso(q.ts))
                _route(cfg, s, p.market, "close_long" if p.side == "long" else "close_short", p.qty, px)
                events.append(f"{s} 平{('多' if p.side == 'long' else '空')} @ {px:g}（{reason}，盈亏 {pnl:+.2f}）")
        # 解除止损锁
        for s in list(bk.blocks):
            if s in rows and not block_active(bk, s, rows[s]):
                bk.blocks.pop(s)
        bk.save()
        # 3) 入场（多个新仓按剩余总敞口额度等比缩放，并预留手续费）
        eq = bk.equity()
        want = {}
        guard_hits: dict = {}
        room0 = eq * rk["max_gross_exposure"] - bk.gross()
        dd_now = shield.daily_drawdown(bk)["now"] if shield.enabled(cfg, "dyn_size") else 0.0
        need_snap = shield.enabled(cfg, "breakers") or shield.enabled(cfg, "dyn_size") or st.get("stop_mode") == "micro"
        for s in cfg["symbols"]:
            r = rows.get(s)
            if not r or s in bk.positions or s in bk.halts or r["signal"] == 0 or block_active(bk, s, r) or r.get("trend_ok") is False or r.get("regime_ok") is False or r.get("chop_ok") is False or r.get("state") == "short_paused":
                continue
            if r["side"] == "long" and not rk["allow_spot_long"] or r["side"] == "short" and not rk["allow_perp_short"]:
                continue
            try:
                px, kind, q = _quote(venue, s, r["market"])
            except MarketDataError as e:
                errors[s] = f"报价失败：{e}"
                continue
            # 止损所用 ATR 必须来自该市场自己的 K 线（perp 模式=永续；split 模式 做多=现货、做空=永续）
            if r["signal_market"] != r["market"]:
                errors[s] = f"{r['market']} K 线不可用，跳过入场"
                continue
            if room0 < 1.0:
                continue  # 总敞口已满：不必再取实时 ATR
            snap = None
            if need_snap:
                try:
                    snap = ratr.snapshot(venue, s, r["market"])
                except Exception as e:  # noqa: BLE001 — 拿不到实时 ATR：熔断只用推送价判断
                    log.warning("R-ATR 快照失败 %s：%s", s, e)
            hits = shield.gate(cfg, bk, s, snap)
            if hits:
                guard_hits[s] = hits
                continue
            nvm = float(r.get("name_vol_mult", 1.0) or 1.0)  # 单币波动率封顶（compute_signals 已算）
            atr_eff, risk_k, w_k = r["atr"], 1.0, 1.0
            if st.get("stop_mode") == "micro":
                rr = (snap or {}).get("r") or {}
                if not (rr.get("1m") and rr.get("5m") and rr.get("15m")):
                    errors[s] = "微观止损需要 1m/5m/15m 实时 ATR，暂时拿不到，跳过入场"
                    continue
                b_ = shield._book.get((venue, s)) or {}  # noqa: SLF001
                spread = (b_["ask"] - b_["bid"]) if b_.get("ask") and b_.get("bid") else None
                ms = ratr.mm_stop(px, rr["1m"], rr["5m"], rr["15m"], 2 * bk.fee_for(r["market"]), spread, reversal=s in flipped)
                atr_eff = ms["d_stop"] / float(st["atr_stop_mult"])
            if shield.enabled(cfg, "dyn_size"):
                m = shield.size_mult(side=r["side"], snap=snap, dd=dd_now, flip=s in flipped)["mult"]
                if m <= 0:
                    continue
                risk_k, w_k = m, min(1.0, m)
            slip_k = shield.slip_stats(venue, s)["mult"] if shield.enabled(cfg, "breakers") else 1.0  # 最近滑点偏大 → 单币上限 × 0.7
            lev = LV.params(rk, r["market"], inst_max_lev(venue, s) if r["market"] == "perp" and LV.on(rk) else None)
            z = size(side=r["side"], equity=eq, price=px, atr=atr_eff,
                     max_risk=min(0.05, rk["max_risk_per_trade"] * nvm * risk_k),
                     max_weight=rk["max_weight_per_name"] * nvm * w_k * slip_k, atr_mult=st["atr_stop_mult"], lev=lev)
            if z.notional > 0 and r["market"] == "perp" and shield.enabled(cfg, "breakers"):
                z, why = _book_limits(venue, s, r["side"], z, s in flipped)
                if why:
                    guard_hits[s] = [{"level": "L1", "name": why, "why": why, "left": 0}]
                    continue
            if z.notional > 0:
                want[s] = (r, px, kind, z, q)
        alloc = LV.allocate({s: w[3] for s, w in want.items()}, equity=eq, rk=rk, gross=bk.gross(),
                            open_margin=bk.margin(), open_risk=bk.open_risk(), fee=bk.fee)
        for s, (r, px, kind, z, q) in want.items():
            if alloc[s] < 1.0:
                continue
            qty = alloc[s] / px
            bk.open(symbol=s, market=r["market"], side=r["side"], qty=qty, price=px, price_kind=kind,
                    stop=z.stop_price, signal_bar=r["as_of"], reason=f"{r['advice']}信号（{st['rule_id']}）" + (f"·{z.leverage:g}x" if z.leverage > 1 else ""),
                    venue=venue, data_source=q.data_source, price_time=iso(q.ts), leverage=z.leverage, liq_price=z.liq_price)
            _route(cfg, s, r["market"], "open_long" if r["side"] == "long" else "open_short", qty, px, stop=z.stop_price, lev=z.leverage)
            if r["market"] == "perp" and not S.live_armed(cfg):
                es = shield.est_slip(shield.book(venue, s), "buy" if r["side"] == "long" else "sell", alloc[s])
                if es is not None:
                    shield.record_slip(venue, s, es, "paper_est")
            events.append(f"{s} 开{('多' if r['side'] == 'long' else '空')}·{MARKET_CN.get(r['market'], r['market'])} {qty:.6g} @ {px:g}，止损 {z.stop_price:.6g}"
                          + (f"，{z.leverage:g} 倍逐仓、强平 {z.liq_price:.6g}" if z.leverage > 1 else ""))
        opened = {s for s in want if s in bk.positions and alloc.get(s, 0) >= 1.0}
        shield.set_open(bot_of(cfg), bk.positions)
        _SHIELD_LAST[bot_of(cfg)] = {"time": iso(utcnow()), "blocked": guard_hits}
        # 4) 每根新收盘 K 线调仓一次（rebalance_band；公式与回测第 2c 步相同，见 qtw/rebalance.py）
        events += _rebalance(cfg, bk, rows, opened, errors)
        # 5) 信号变化日志（旧 → 新 + 本周期对该标的的动作）
        try:
            acts = {}
            for e in events:
                sym_ = e.split(" ", 1)[0]
                acts[sym_] = (acts.get(sym_, "") + "；" if sym_ in acts else "") + e.split(" ", 1)[-1]
            signal_log.record([r for r in sig["rows"] if not r.get("error")], acts, venue, bk.conn)
        except Exception as e:  # noqa: BLE001 — 日志失败不影响交易
            log.warning("信号日志写入失败：%s", e)
        events += events_f
        snap = bk.snapshot(note or ("; ".join(events)[:240] if events else "无变化"))
        export_paper_csv(cfg)
        return {"bot": bot_of(cfg), "time": snap["time"], "time_la": la(utcnow()), "time_sh": sh(utcnow()), "events": events,
                "errors": errors, "snapshot": snap, "shield": {k: [h["level"] + " " + h["name"] for h in v] for k, v in guard_hits.items()}}



FUNDING_TTL_SEC = 300
_FUNDING_CACHE: dict = {}  # (venue, symbol) -> (fetched_at, [(ts_ms, rate)])


def _funding_history(venue: str, sym: str) -> list[tuple[int, float]]:
    import time
    k = (venue, sym)
    hit = _FUNDING_CACHE.get(k)
    if hit and time.time() - hit[0] < FUNDING_TTL_SEC:
        return hit[1]
    try:
        h = get_client(venue).funding_history(sym, 100)
    except MarketDataError:
        raise
    except Exception as e:  # noqa: BLE001 — 网络 / 格式错误统一当作行情错误（不记资金费，不编造）
        raise MarketDataError(str(e)) from e
    _FUNDING_CACHE[k] = (time.time(), h)
    return h


def _ms(t: str) -> int:
    try:
        return int(pd.Timestamp(t).timestamp() * 1000) if t else 0
    except (ValueError, TypeError):
        return 0


def accrue_funding(cfg: dict, bk, now_ms: int | None = None) -> list[str]:
    """CYCLE_LOCK 已持有。给每个永续纸面持仓补记入场之后、尚未记账的官方资金费结算。
    realtime.funding = False 关闭；拿不到费率就跳过（下个周期再补），绝不编造费率。"""
    if not (cfg.get("realtime") or {}).get("funding", True):
        return []
    now_ms = int(utcnow().timestamp() * 1000) if now_ms is None else int(now_ms)
    events = []
    for s, p in list(bk.positions.items()):
        if p.market != "perp":
            continue
        since = max(_ms(p.entry_time), _ms(bk.last_funding_time(s, p.entry_time)))
        try:
            hist = _funding_history(cfg["venue"], s)
        except MarketDataError as e:
            log.warning("资金费率获取失败 %s：%s", s, e)
            continue
        for ts, rate in hist:
            if ts <= since or ts > now_ms or s not in bk.positions:
                continue
            when = iso(pd.Timestamp(ts, unit="ms", tz="UTC").to_pydatetime())
            amt = bk.funding(s, rate, when, cfg["venue"], data_source=f"{cfg['venue']}_public_funding_rate")
            events.append(f"{s} 资金费 {amt:+.4f} USDT（费率 {rate * 100:+.4f}%，结算 {when}）")
    return events


def _rebalance(cfg, bk, rows: dict, opened: set, errors: dict) -> list[str]:
    """CYCLE_LOCK 已持有。新收盘 K 线后第一次周期：把已有持仓调向目标名义（见 qtw/rebalance.py）。"""
    from . import rebalance as RB
    st = cfg["strategy"]
    if float(st.get("rebalance_band", 0) or 0) <= 0 or not bk.positions:
        return []
    bars = [r["as_of"] for r in rows.values() if r.get("as_of")]
    if not bars:
        return []
    bar = max(bars)
    if RB.last_bar(bk.conn) == bar:
        return []  # 这根 K 线已评估过
    held, prices, kinds, atrs = {}, {}, {}, {}
    for s, p in bk.positions.items():
        r = rows.get(s)
        if s in opened or s in bk.halts or not r or r.get("side") != p.side:
            continue
        try:
            px, kind, q = _quote(cfg["venue"], s, p.market)
        except MarketDataError as e:
            errors[s] = f"报价失败，跳过调仓：{e}"
            continue
        if not _px_ok(px):
            continue
        held[s], prices[s], kinds[s], atrs[s] = p, px, (kind, q), r.get("atr")
    new_n = sum(abs(bk.positions[s].qty * bk.positions[s].mark_price) for s in opened if s in bk.positions)
    plan = RB.plan(held, prices, atrs, equity=bk.equity(), new_notional=new_n, cfg=cfg, gross_now=bk.gross(), fee=bk.fee,
                   name_mult={s: float(rows[s].get("name_vol_mult", 1.0) or 1.0) for s in held})
    events = []
    for it in plan:
        s, px = it["symbol"], it["price"]
        p = bk.positions[s]
        kind, q = kinds[s]
        if it["delta_usdt"] > 0 and (LV.on(cfg["risk"]) or shield.gate(cfg, bk, s)):
            continue  # 熔断中不加仓（减仓照常）；开杠杆时调仓只减不加（加仓会改变逐仓保证金与强平价）
        new_qty = max(0.0, p.qty + it["delta_usdt"] / px)
        side, mkt = p.side, p.market
        res = bk.resize(s, new_qty, px, kind, f"调仓（目标 {it['target_usdt']:.2f} USDT，偏离>{float(st['rebalance_band']):.0%}）",
                        cfg["venue"], data_source=q.data_source, price_time=iso(q.ts))
        if res["action"] == "reduce":
            _route(cfg, s, mkt, "close_long" if side == "long" else "close_short", res["qty"], px, partial=True)
            events.append(f"{s} 减仓{('多' if side == 'long' else '空')} {res['qty']:.6g} @ {px:g}（调仓，已实现 {res['pnl']:+.2f}）")
        elif res["action"] == "add":
            _route(cfg, s, mkt, "open_long" if side == "long" else "open_short", res["qty"], px, partial=True)
            events.append(f"{s} 加仓{('多' if side == 'long' else '空')} {res['qty']:.6g} @ {px:g}（调仓，止损不变 {p.stop_price:.6g}）")
    RB.set_last_bar(bk.conn, bar)
    return events


def _px_ok(x) -> bool:
    try:
        v = float(x)
        return math.isfinite(v) and v > 0
    except (TypeError, ValueError):
        return False


def _official_fill_px(cfg, p):
    """官方公共价（优先新报价，否则该持仓最后一次真实标记价）。永不编造价格。"""
    try:
        px, kind, q = _quote(cfg["venue"], p.symbol, p.market)
        if not _px_ok(px):
            raise MarketDataError("报价无效")
        return px, kind, q.data_source, iso(q.ts)
    except MarketDataError:
        if _px_ok(getattr(p, "mark_price", None)) and p.mark_time:
            return p.mark_price, f"last_real_mark@{p.mark_time}", p.mark_source or "", p.mark_time
        raise


def _close_one(cfg, bk, symbol: str, reason: str) -> dict:
    """CYCLE_LOCK 已持有。按市价（taker、分市场）平掉一只纸面持仓；实盘仅在闸门全开时由 _route 发单。"""
    p = bk.positions.get(symbol)
    if not p:
        return {"ok": False, "error": f"当前无 {symbol} 持仓", "symbol": symbol}
    try:
        px, kind, src, pt = _official_fill_px(cfg, p)
    except MarketDataError as e:
        return {"ok": False, "error": f"无官方报价，未平仓：{e}", "symbol": symbol}
    if not _px_ok(px):
        return {"ok": False, "error": "无官方报价，未平仓（不会编造价格）", "symbol": symbol}
    side, mkt, qty = p.side, p.market, p.qty
    fee_rate = bk.fee_for(mkt)
    pnl = bk.close(symbol, px, kind, reason, cfg["venue"], data_source=src, price_time=pt)
    route_status = _route(cfg, symbol, mkt, "close_long" if side == "long" else "close_short", qty, px)
    return {
        "ok": True, "symbol": symbol, "market": mkt, "side": side, "qty": qty,
        "price": px, "price_kind": kind, "pnl": pnl, "fee_rate": fee_rate,
        "fee_bps": fee_rate * 10_000, "reason": reason,
        "live_armed": S.live_armed(cfg), "route_status": route_status,
        "events": [f"{symbol} 已平仓 @ {px:g}（{kind}），盈亏 {pnl:+.2f}"],
    }


def close_position(symbol: str, cfg: dict | None = None, reason: str = "手动平仓") -> dict:
    """按最新官方价手动平掉一只持仓。市价腿按该市场 taker 费率记账。实盘默认关闭。"""
    cfg = cfg or S.load()
    symbol = str(symbol or "").strip().upper()
    with CYCLE_LOCK:
        bk = book(cfg)
        out = _close_one(cfg, bk, symbol, reason)
        if out.get("ok"):
            bk.snapshot(f"{reason} {symbol}")
            export_paper_csv(cfg)
        return out


def flatten_all(cfg: dict | None = None, reason: str = "一键清仓") -> dict:
    """按最新官方价平掉全部纸面持仓。不关闭自动交易、不改变实盘开关（与紧急停止不同）。"""
    cfg = cfg or S.load()
    with CYCLE_LOCK:
        bk = book(cfg)
        events, errors, closed = [], {}, []
        for s in list(bk.positions):
            out = _close_one(cfg, bk, s, reason)
            if out.get("ok"):
                events.extend(out["events"])
                closed.append(out)
            else:
                errors[s] = out.get("error") or "平仓失败"
        if closed:
            bk.snapshot(f"{reason}：平掉 {len(closed)} 个持仓")
            export_paper_csv(cfg)
        return {
            "ok": not errors, "events": events, "errors": errors, "closed": closed,
            "live_armed": S.live_armed(cfg), "remaining": list(bk.positions),
        }


def set_halt(symbol: str, halted: bool, cfg: dict | None = None) -> dict:
    """停止/恢复该标的的信号自动开平。ATR 止损仍然生效。停止在平仓后仍阻止重新开仓，直到恢复。"""
    cfg = cfg or S.load()
    symbol = str(symbol or "").strip().upper()
    if not symbol:
        return {"ok": False, "error": "缺少标的", "halted": False}
    with CYCLE_LOCK:
        bk = book(cfg)
        if halted:
            bk.halts.add(symbol)
        else:
            bk.halts.discard(symbol)
        bk.save()
        return {"ok": True, "symbol": symbol, "halted": symbol in bk.halts}

def kill_switch(cfg: dict | None = None) -> dict:
    """紧急停止：关闭自动交易与实盘开关，并按最新公共价平掉全部纸面持仓。"""
    cfg = S.update({"worker": {"enabled": False}, "live": {"mode": "paper", "live_enabled": False, "confirm_phrase": ""}})
    from . import worker
    worker.stop()
    events = []
    for bid in S.bot_ids(cfg, enabled_only=False):
        if bid != "main" and not bot_db_path(bid).exists():
            continue
        events += _kill_one(S.bot_cfg(cfg, bid))
    return {"time": iso(utcnow()), "events": events}


def _kill_one(cfg: dict) -> list[str]:
    tag = "" if bot_of(cfg) == "main" else f"[{bot_of(cfg)}] "
    with CYCLE_LOCK:
        bk = book(cfg)
        events = []
        for s, p in list(bk.positions.items()):
            try:
                px, kind, q = _quote(cfg["venue"], s, p.market)
                src, pt = q.data_source, iso(q.ts)
            except MarketDataError:
                # 拿不到新报价时使用该持仓最后一次真实公共标记价（明确标注时间），不编造价格
                px, kind, src, pt = p.mark_price, f"last_real_mark@{p.mark_time}", p.mark_source, p.mark_time
            pnl = bk.close(s, px, kind, "紧急停止(Kill Switch)", cfg["venue"], data_source=src, price_time=pt)
            events.append(f"{tag}{s} 已平仓 @ {px:g}（{kind}），盈亏 {pnl:+.2f}")
        bk.snapshot("Kill Switch：全部平仓并停止自动交易")
        export_paper_csv(cfg)
    return events


def export_paper_csv(cfg: dict) -> list[str]:
    """把纸面账本导出为 output/ 下的 CSV 交付物。"""
    bk = book(cfg)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    out = []
    pos_rows = []
    for p in bk.positions.values():
        pos_rows.append({"symbol": p.symbol, "market": p.market, "side": p.side, "qty": p.qty,
                         "entry_price": p.entry_price, "entry_time": p.entry_time, "mark_price": p.mark_price,
                         "mark_time": p.mark_time, "mark_source": p.mark_source, "venue": p.venue, "stop_price": p.stop_price,
                         "notional_usdt": p.qty * p.mark_price,
                         "weight": p.qty * p.mark_price / bk.equity() if bk.equity() else 0,
                         "unrealized_pnl_usdt": p.upnl()})
    pre = "paper_" if bot_of(cfg) == "main" else f"bot_{bot_of(cfg)}_"
    for name, rows in ((f"{pre}positions.csv", pos_rows), (f"{pre}fills.csv", bk.fills()),
                       (f"{pre}trades.csv", bk.trade_records()), (f"{pre}ledger.csv", bk.ledger()),
                       (f"{pre}orders.csv", bk.orders(100000)[::-1])):
        path = OUTPUT_DIR / name
        cols = list(rows[0].keys()) if rows else ["empty"]
        with path.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            w.writerows(rows)
        out.append(str(path))
    return out


def export_signals_csv(sig: dict) -> str:
    path = OUTPUT_DIR / "signals.csv"
    rows = [r for r in sig["rows"] if not r.get("error")]
    cols = ["symbol", "venue", "market", "data_source", "source_host", "fetched_at", "rule_id", "signal", "spot_signal",
            "perp_signal", "conflict", "advice", "signal_market", "ref_price", "ref_price_kind", "ref_price_time",
            "ref_price_source", "spot_close", "perp_close", "bar_close", "sma_fast",
            "sma_slow", "atr", "as_of", "signal_since", "next_check", "target_notional_usdt", "target_qty",
            "target_weight", "stop_price", "risk_usdt", "capped_by", "state", "entry_timing", "exit_timing"]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return str(path)
