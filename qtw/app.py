"""FastAPI 服务：REST API + 静态单页前端。只监听 127.0.0.1。"""
from __future__ import annotations

import csv
import logging
import math
import threading
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from typing import Any

import pandas as pd
from fastapi import Body, FastAPI, HTTPException
import asyncio
import json

from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, db, engine, stream, vault, worker
from . import settings as S
from .backtest import run_backtest
from . import equity_series
from .live import guard
from .logsafe import setup_logging
from .market import MarketDataError
from .market import cache as mcache
from .paths import OUTPUT_DIR, STATIC_DIR, ensure_dirs
from .strategy import indicators
from .timeutil import iso, la, sh, utcnow

setup_logging()
log = logging.getLogger("qtw")
ensure_dirs()
_bt_lock = threading.Lock()
_last_bt: dict[str, Any] = {}
_persist_thread: threading.Thread | None = None
_persist_stop = threading.Event()
_persist_ticks = 0  # for periodic WAL TRUNCATE / candle+ledger prune
# 15s tick → 20 ≈ 5 min TRUNCATE; 40 ≈ 10 min prune (24/7 disk hygiene)
_WAL_TRUNCATE_EVERY = 20
_PRUNE_EVERY = 40


def clean(o):
    """NaN/Inf → None，numpy → python，保证 JSON 可序列化。"""
    if isinstance(o, dict):
        return {k: clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if hasattr(o, "item") and not isinstance(o, (str, bytes)):
        try:
            o = o.item()
        except Exception:  # noqa: BLE001
            pass
    if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
        return None
    return o


def ok(data) -> JSONResponse:
    return JSONResponse(clean(data))


def _persist_tick() -> None:
    """One mark-flush + intrabar stop poll + WAL / storage maintenance."""
    global _persist_ticks
    try:
        engine.persist_marks()
    except Exception:  # noqa: BLE001
        log.exception("persist marks failed")
    try:
        ev = engine.poll_stops_all()  # 兜底轮询；推送价越线时 tick 线程会更早处理
        if ev:
            log.info("实时止损：%s", "；".join(ev))
    except Exception:  # noqa: BLE001
        log.exception("poll stops failed")
    _persist_ticks += 1
    do_trunc = (_persist_ticks % _WAL_TRUNCATE_EVERY) == 0
    do_prune = (_persist_ticks % _PRUNE_EVERY) == 0
    try:
        # PASSIVE every tick; TRUNCATE every ~5 min so the -wal file actually shrinks
        # (PASSIVE alone left a multi-MB empty WAL after candle bulk writes).
        # Candle/ledger prune every ~10 min keeps 24/7 SQLite bounded.
        info = db.maintain_storage(truncate_wal=do_trunc, prune=do_prune)
        if do_prune and (info.get("candles_deleted") or info.get("ledger_deleted")):
            log.info(
                "storage prune: candles -%s · ledger -%s · wal=%sB",
                info.get("candles_deleted", 0),
                info.get("ledger_deleted", 0),
                info.get("wal_bytes", 0),
            )
    except Exception:  # noqa: BLE001
        log.debug("storage maintain skipped", exc_info=True)


def _mark_persister():
    # wait() returns True when stop is set (including mid-wait), so shutdown is
    # interruptible. After exit, flush dirty marks once more so a restart mid-tick
    # does not lose the last WS marks already applied in memory.
    while not _persist_stop.wait(15):
        _persist_tick()
    try:
        engine.persist_marks()
    except Exception:  # noqa: BLE001
        log.exception("final persist marks failed")


def _start_persist():
    global _persist_thread
    if _persist_thread and _persist_thread.is_alive():
        return
    _persist_stop.clear()
    _persist_thread = threading.Thread(target=_mark_persister, name="qtw-mark-persist", daemon=True)
    _persist_thread.start()


def _kick_after_freeze(gap: float) -> None:
    """机器暂停恢复后立刻跑一轮（信号 + 止损），不必等下一个 interval；自动交易关闭时什么也不做。"""
    worker.kick(f"resume after {gap:.0f}s host freeze")


def _stop_persist(timeout: float = 8.0) -> None:
    """Signal mark-persist / stop-poll to exit and join before clearing the book.

    Without a join, lifespan can null ``engine._BOOK`` while this thread is still
    inside ``poll_stops`` / ``persist_marks`` (AttributeError or lost flush).
    """
    _persist_stop.set()
    t = _persist_thread
    if t and t.is_alive():
        t.join(timeout=timeout)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup / shutdown via lifespan (replaces deprecated on_event handlers)."""
    db.connect()
    cfg = S.save(S.load())  # 确保非敏感设置落在 SQLite
    bk = engine.book(cfg)
    if bk.migrated:
        log.info("已把旧版 CSV 纸面账本迁移到 SQLite：%s", bk.migrated)
    stream.on_quote(engine.mark_from_stream)
    if _kick_after_freeze not in stream._on_host_freeze:
        stream._on_host_freeze.append(_kick_after_freeze)
    stream.start()
    _start_persist()
    engine.start_tick_watcher()
    # Tests set QTW_FORBID_LIVE=1 (conftest). Skip auto worker so lifespan does not
    # hold CYCLE_LOCK / open network during unrelated unit tests.
    import os as _os
    if cfg["worker"]["enabled"] and _os.environ.get("QTW_FORBID_LIVE") != "1":
        worker.start()
    elif cfg["worker"]["enabled"]:
        log.info("QTW_FORBID_LIVE=1：跳过自动启动 worker（测试/安全模式；可手动 /api/worker/start）")
    log.info("QTW %s 已启动；模式=%s；实盘闸门=%s", __version__, cfg["live"]["mode"],
             "通过" if guard.check(cfg, cfg["venue"])[0] else "关闭")
    try:
        yield
    finally:
        worker.stop()
        engine.stop_tick_watcher()
        _stop_persist()
        stream.stop()
        # Drop the process-wide paper-book singleton so TestClient lifespan
        # cannot leave CYCLE_LOCK / live positions poisoning later unit tests.
        with engine._BOOK_LOCK:
            engine._BOOK = None
            engine._BOT_BOOKS.clear()
            engine._MARK["venue"] = None
            engine._MARK["dirty"] = False
        try:
            # TRUNCATE on shutdown so the next start does not inherit a fat -wal file.
            db.checkpoint_wal("TRUNCATE")
        except Exception:  # noqa: BLE001
            try:
                db.checkpoint_wal("PASSIVE")
            except Exception:  # noqa: BLE001
                log.debug("shutdown wal checkpoint skipped", exc_info=True)
        log.info("QTW 已关闭（worker / stream / persist 已请求停止）")


app = FastAPI(title="QTW 量化交易控制台", version=__version__, lifespan=lifespan)


# ---------------- 状态 / 总览 ----------------
@app.get("/api/status")
def status():
    cfg = S.load()
    live_ok, reasons = guard.check(cfg, cfg["venue"])
    return ok({"version": __version__, "time": iso(utcnow()), "time_la": la(utcnow()), "time_sh": sh(utcnow()), "settings": cfg,
               "mode": "live" if S.live_armed(cfg) else "paper", "live_gate_open": live_ok,
               "live_block_reasons": reasons, "worker": worker.status(), "vault": vault.status(),
               "stream": stream.status(cfg["venue"]), "db": {"path": str(db.db_path()), "counts": db.counts()},
               "confirm_phrase_required": S.LIVE_CONFIRM_PHRASE})


@app.get("/api/health")
def health():
    """Lightweight smoke probe. No secrets, no vault, no full settings dump.

    Used by ensure_up.sh / the 10-minute polish routine. Includes venue,
    live-gate booleans, stream watchdog / rest_fill_inflight / ws_conn_max_age / early_stall_fill, persist_running, a compact paper
    snapshot, and BTC perp mark so monitors can confirm paper mode + live
    prices in one call without /api/status or inventing quotes.
    """
    cfg = S.load()
    st = stream.status(cfg["venue"])
    w = worker.status()
    live_ok, _reasons = guard.check(cfg, cfg["venue"])
    paper = None
    btc_perp = None
    try:
        bk = engine.book(cfg)
        paper = {
            "equity": round(float(bk.equity()), 4),
            "positions": len(bk.positions),
            "starting_equity": float(bk.starting),
        }
    except Exception:  # noqa: BLE001
        log.exception("health paper snapshot failed")
    try:
        snap = stream.snapshot(cfg["venue"])
        rec = (snap.get("prices") or {}).get("BTCUSDT", {}).get("perp")
        if isinstance(rec, dict) and rec.get("price") is not None:
            btc_perp = {
                "price": float(rec["price"]),
                "kind": rec.get("kind") or "mark",
                "age_sec": rec.get("age_sec"),
                "source": rec.get("source") or "",
            }
    except Exception:  # noqa: BLE001
        log.exception("health btc_perp snapshot failed")
    return ok({
        "ok": True,
        "mode": "live" if S.live_armed(cfg) else "paper",
        "venue": cfg["venue"],
        "live_enabled": bool(cfg.get("live", {}).get("live_enabled")),
        "live_gate_open": bool(live_ok),
        "stream": {
            "mode": st.get("mode"),
            "running": bool(st.get("running")),
            "quotes_ws_fresh": st.get("quotes_ws_fresh"),
            "quotes_rest_fresh": st.get("quotes_rest_fresh"),
            "watchdog_running": bool(st.get("watchdog_running")),
            "loop_heartbeat_age_sec": st.get("loop_heartbeat_age_sec"),
            "rest_fill_inflight": bool(st.get("rest_fill_inflight")),
            "stall_suspect_count": st.get("stall_suspect_count"),
            "host_freeze_count": st.get("host_freeze_count"),
            "last_host_freeze_gap_sec": st.get("last_host_freeze_gap_sec"),
            "ws_conn_max_age_sec": st.get("ws_conn_max_age_sec"),
            "early_stall_fill_count": st.get("early_stall_fill_count"),
            "last_early_stall_fill_age_sec": st.get("last_early_stall_fill_age_sec"),
            "last_early_stall_fill_n": st.get("last_early_stall_fill_n"),
            "last_zombie_kick_age_sec": st.get("last_zombie_kick_age_sec"),
            "last_zombie_max_age_sec": st.get("last_zombie_max_age_sec"),
        },
        "quotes_ws_fresh": st.get("quotes_ws_fresh"),
        "worker": {"running": bool(w.get("running"))},
        "persist_running": bool(_persist_thread and _persist_thread.is_alive()),
        "paper": paper,
        "btc_perp": btc_perp,
        "time": iso(utcnow()),
        "time_sh": sh(utcnow()),
    })


def _closed_trades(fills: list[dict]) -> list[dict]:
    return [f for f in fills if f["action"] == "close"]


def _cfg(bot: str | None = None) -> dict:
    """主配置，或某个附加机器人的有效配置（bot=main/空 → 主策略）。"""
    cfg = S.load()
    if not bot or bot == "main":
        return cfg
    try:
        return S.bot_cfg(cfg, bot)
    except KeyError as e:
        raise HTTPException(404, f"没有这个机器人：{bot}") from e


def _dashboard_data(bot: str | None = None) -> dict:
    """Shared paper-book snapshot used by /api/dashboard and thin monitoring aliases."""
    cfg = _cfg(bot)
    bk = engine.book(cfg)
    eq = bk.equity()
    positions = [{"symbol": p.symbol, "market": p.market, "side": p.side, "qty": p.qty, "entry_price": p.entry_price,
                  "entry_time": p.entry_time, "mark_price": p.mark_price, "mark_time": p.mark_time,
                  "mark_source": p.mark_source, "venue": p.venue,
                  "stop_price": p.stop_price, "notional": p.qty * p.mark_price,
                  "weight": (p.qty * p.mark_price / eq) if eq else 0, "upnl": p.upnl(),
                  "upnl_pct": p.upnl_pct(), "halted": p.symbol in bk.halts}
                 for p in bk.positions.values()]
    fills = bk.fills()
    ledger = bk.ledger()
    closed = _closed_trades(fills)
    wins = [f for f in closed if float(f["realized_pnl_usdt"]) > 0]
    week_ago = (utcnow() - timedelta(days=7)).isoformat()
    week_fills = [f for f in fills if f["time"].replace("Z", "+00:00") >= week_ago]
    eqs = [float(r["equity_usdt"]) for r in ledger] or [eq]
    peak, dd = -1e18, []
    for v in eqs:
        peak = max(peak, v)
        dd.append(v / peak - 1 if peak > 0 else 0)
    week_ledger = [r for r in ledger if r["time"].replace("Z", "+00:00") >= week_ago]
    week_start_eq = float(week_ledger[0]["equity_usdt"]) if week_ledger else bk.starting
    now = utcnow()
    return {
        "bot": engine.bot_of(cfg), "funding_total": bk.funding_total(),
        "time": iso(now), "time_la": la(now), "time_sh": sh(now),
        "mode": "live" if S.live_armed(cfg) and engine.bot_of(cfg) == "main" else "paper",
        "venue": cfg["venue"], "starting_equity": bk.starting, "equity": eq, "realized": bk.realized,
        "unrealized": eq - bk.realized, "cash_free": max(0.0, eq - bk.gross()) if abs(eq - bk.gross()) < 1e-6 else eq - bk.gross(), "gross": bk.gross(), "net": bk.net(),
        "total_pnl": eq - bk.starting, "total_return": eq / bk.starting - 1,
        # realized = 起始资金 + 已实现盈亏 − 手续费（账面资本）；realized_pnl 才是净已实现
        "book_capital": bk.realized, "realized_pnl": bk.realized - bk.starting,
        "week": {"pnl": eq - week_start_eq,
                 "gains": sum(float(f["realized_pnl_usdt"]) for f in week_fills if float(f["realized_pnl_usdt"]) > 0),
                 "losses": sum(float(f["realized_pnl_usdt"]) for f in week_fills if float(f["realized_pnl_usdt"]) < 0),
                 "fills": len(week_fills)},
        "positions": positions, "recent_fills": list(reversed(fills[-12:])),
        "ledger": [{"time": r["time"], "equity": float(r["equity_usdt"]), "gross": float(r["gross_exposure_usdt"]),
                    "net": float(r["net_exposure_usdt"])} for r in ledger[-300:]],
        "drawdown": dd[-300:], "max_drawdown": min(dd) if dd else 0, "closed_trades": len(closed),
        "win_rate": (len(wins) / len(closed)) if closed else None, "worker": worker.status(),
        "pnl_by_trade": [float(f["realized_pnl_usdt"]) for f in closed[-30:]],
    }


@app.get("/api/dashboard")
def dashboard(bot: str = ""):
    return ok(_dashboard_data(bot))


def _paper_payload(bot: str = "") -> dict:
    """Shared paper-book fields for /api/paper and monitoring aliases."""
    d = _dashboard_data(bot)
    return {k: d[k] for k in (
        "bot", "funding_total", "time", "time_la", "time_sh", "mode", "venue", "starting_equity", "equity",
        "realized", "book_capital", "realized_pnl", "unrealized", "cash_free", "gross", "net",
        "total_pnl", "total_return",
        "week", "positions", "recent_fills", "ledger", "max_drawdown", "closed_trades",
        "win_rate", "worker",
    )}


@app.get("/api/paper")
def paper(bot: str = ""):
    """Thin alias: paper-book snapshot (equity, exposure, positions, fills, ledger)."""
    return ok(_paper_payload(bot))


@app.get("/api/paper/book")
@app.get("/api/paper/snapshot")
def paper_book_alias():
    """Monitoring aliases (/api/paper/book, /api/paper/snapshot) → same as /api/paper."""
    return ok(_paper_payload())


@app.get("/api/paper/equity")
def paper_equity(bot: str = ""):
    """Ledger equity points with fills / orders / signal_log events attached by time.

    Every equity value is a real paper_ledger snapshot or the book's current
    official equity(). No interpolated or mock mid-points are returned.
    """
    cfg = _cfg(bot)
    return ok(equity_series.for_book(engine.book(cfg)))


@app.get("/api/positions")
def positions():
    """Thin alias: current paper positions plus equity / exposure."""
    d = _dashboard_data()
    return ok({k: d[k] for k in (
        "time", "time_la", "time_sh", "mode", "venue", "equity", "gross", "net", "positions",
    )})


@app.get("/api/quotes")
def quotes():
    """Thin alias: live public quotes from the stream snapshot (no new market calls)."""
    cfg = S.load()
    st = stream.status(cfg["venue"])
    snap = stream.snapshot(cfg["venue"])
    flat = []
    for sym, mkts in sorted(snap.get("prices", {}).items()):
        for mkt, rec in mkts.items():
            row = {"symbol": sym, "market": mkt}
            row.update(rec)
            flat.append(row)
    now = utcnow()
    return ok({
        "time": iso(now), "time_la": la(now), "time_sh": sh(now),
        "venue": cfg["venue"],
        "stream_mode": st.get("mode"),
        "quotes_ws_fresh": st.get("quotes_ws_fresh"),
        "quotes_rest_fresh": st.get("quotes_rest_fresh"),
        "quotes_total": st.get("quotes_total"),
        "prices": snap.get("prices", {}),
        "quotes": flat,
    })


@app.get("/api/risk")
def risk_overview():
    """Thin alias: risk rules plus current per-name weight and gross usage."""
    cfg = S.load()
    d = _dashboard_data()
    rk = cfg["risk"]
    eq = float(d["equity"] or 0)
    gross = float(d["gross"] or 0)
    name_cap = float(rk["max_weight_per_name"])
    gross_cap = float(rk["max_gross_exposure"])
    rows = []
    breaches = []
    for p in d["positions"]:
        w = float(p["weight"] or 0)
        over = w > name_cap + 1e-12
        if over:
            breaches.append(p["symbol"])
        rows.append({
            "symbol": p["symbol"], "market": p["market"], "side": p["side"],
            "notional": p["notional"], "weight": p["weight"], "upnl": p["upnl"],
            "stop_price": p["stop_price"], "over_name_cap": over,
        })
    gross_usage = (gross / eq) if eq else 0.0
    return ok({
        "time": d["time"], "time_la": d["time_la"], "time_sh": d["time_sh"],
        "mode": d["mode"], "venue": d["venue"],
        "rules": rk,
        "starting_equity": d["starting_equity"],
        "equity": d["equity"], "gross": d["gross"], "net": d["net"],
        "gross_usage": gross_usage,
        "max_risk_per_trade": rk["max_risk_per_trade"],
        "max_weight_per_name": name_cap,
        "max_gross_exposure": gross_cap,
        "positions": rows,
        "name_cap_breaches": breaches,
        "name_cap_ok": not breaches,
        "gross_cap_ok": gross_usage <= gross_cap + 1e-9,
    })


@app.get("/api/signals")
def signals(quotes: bool = True, bot: str = ""):
    cfg = _cfg(bot)
    sig = engine.compute_signals(cfg, with_quotes=quotes)
    if engine.bot_of(cfg) == "main":
        sig["csv"] = engine.export_signals_csv(sig)
    sig["cycle"] = _signal_cycle_meta(cfg, sig)
    try:
        from . import signal_log
        sig["signal_log"] = signal_log.recent(30, engine.book(cfg).conn)
    except Exception as e:  # noqa: BLE001
        sig["signal_log"], sig["signal_log_error"] = [], str(e)[:200]
    return ok(sig)


@app.get("/api/signals/log")
def signals_log(limit: int = 50, bot: str = ""):
    from . import signal_log
    return ok({"rows": signal_log.recent(max(1, min(500, int(limit))), engine.book(_cfg(bot)).conn)})


def _signal_cycle_meta(cfg: dict, sig: dict) -> dict:
    """信号重算节奏：页面显示「上次计算 / 依据的已收盘 K 线 / 下次重算（下一根收盘）」，北京时间。"""
    from . import worker
    rows = [r for r in sig.get("rows", []) if r.get("as_of")]
    bar = max((r["as_of"] for r in rows), default="")
    nxt = min((r["next_check"] for r in rows if r.get("next_check")), default="")
    to_sh = lambda t: sh(pd.Timestamp(t).to_pydatetime()) if t else ""
    ws = worker.status()
    return {"computed_at": sig.get("generated_at"), "computed_at_sh": sig.get("generated_at_sh"),
            "bar_as_of": bar, "bar_as_of_sh": to_sh(bar), "next_recompute": nxt, "next_recompute_sh": to_sh(nxt),
            "interval": cfg["strategy"]["interval"], "worker_running": ws.get("running"),
            "worker_last_run_sh": ws.get("last_run_sh"), "worker_interval_sec": cfg["worker"]["interval_sec"],
            "rebalance_band": cfg["strategy"].get("rebalance_band", 0)}


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


_FORMING: dict = {}


@app.get("/api/candles/forming")
def candles_forming(symbol: str, interval: str, market: str = "perp"):
    """当前还没收盘的那根 K 线（交易所 REST 原样数据，2 秒缓存）。只用于图表实时显示，不参与信号。"""
    from .market.base import INTERVAL_MS, get_client
    if interval not in INTERVAL_MS or market not in ("spot", "perp"):
        raise HTTPException(400, "interval / market 无效")
    venue = S.load()["venue"]
    key = (venue, symbol.upper(), interval, market)
    hit = _FORMING.get(key)
    now = datetime.now(timezone.utc).timestamp()
    if hit and now - hit[0] < 2:
        return ok(hit[1])
    try:
        c = get_client(venue).forming(symbol.upper(), interval, market)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"行情获取失败：{e}") from e
    out = {"symbol": symbol.upper(), "interval": interval, "market": market, "venue": venue, "candle": c}
    if len(_FORMING) > 500:
        _FORMING.clear()
    _FORMING[key] = (now, out)
    return ok(out)


@app.get("/api/candles")
def candles(symbol: str, bars: int = 300, market: str = "perp", bot: str = "", interval: str = ""):
    """K 线。interval 为空 = 机器人的策略周期（带均线和信号标记）；
    选别的周期时只返回真实 K 线，不画均线和信号（信号只在策略周期上计算）。"""
    cfg = _cfg(bot)
    st = cfg["strategy"]
    if market not in ("spot", "perp"):
        raise HTTPException(400, "market 只能是 spot 或 perp")
    from .market.base import INTERVAL_MS
    iv = interval or st["interval"]
    if iv not in INTERVAL_MS:
        raise HTTPException(400, f"interval 只能是 {' / '.join(INTERVAL_MS)}")
    if iv != st["interval"]:
        try:
            df = mcache.candles(cfg["venue"], symbol.upper(), iv, max(50, min(1000, bars)), market, need_turnover=True)
        except MarketDataError as e:
            raise HTTPException(502, f"行情获取失败：{e}") from e
        t = ((df["open_time"] - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)).astype(int).tolist()
        return ok({"symbol": symbol.upper(), "venue": cfg["venue"], "interval": iv, "strategy_interval": st["interval"], "market": market,
                   "data_source": df.attrs.get("data_source"), "source_host": df.attrs.get("source_host"), "fetched_at": df.attrs.get("fetched_at"),
                   "candles": [{"time": int(t[i]), "open": r.open, "high": r.high, "low": r.low, "close": r.close, "qv": _num(getattr(r, "quote_volume", None))} for i, r in enumerate(df.itertuples())],
                   "fast": [], "slow": [], "trend": [], "fast_ma": st["fast_ma"], "slow_ma": st["slow_ma"], "trend_ma": 0,
                   "kind": st.get("kind", "dual_ma"), "flow": None, "markers": []})
    bars = max(st["slow_ma"] + 10, min(1000, bars))
    try:
        df = mcache.candles(cfg["venue"], symbol.upper(), st["interval"], bars, market, need_turnover=True)
    except MarketDataError as e:
        raise HTTPException(502, f"行情获取失败：{e}") from e
    qv = df["quote_volume"].tolist() if "quote_volume" in df else [None] * len(df)
    ind = indicators(df, st["fast_ma"], st["slow_ma"], st["atr_period"], st.get("confirm_bars", 1), st.get("trend_ma", 0))
    is_flow = st.get("kind") == "taker_flow"
    flow_detail = None
    if is_flow:
        from . import flow
        fs, flow_detail = flow.signal_series(cfg["venue"], symbol.upper(), st, ind["close_time"])
        ind["signal"] = fs.to_numpy()
        ind["sma_fast"] = ind["sma_slow"] = ind["trend_ma"] = float("nan")
        ch0 = ind["signal"].ne(ind["signal"].shift(1)) & ind["signal"].shift(1).notna()
    t = ((ind["open_time"] - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(seconds=1)).astype(int).tolist()
    ch = ch0 if is_flow else ind["signal"].ne(ind["signal"].shift(1)) & ind["sma_slow"].notna() & ind["signal"].shift(1).notna()
    markers = [{"time": int(t[i]), "signal": int(ind["signal"].iloc[i])} for i in range(len(ind)) if ch.iloc[i] and i > 0]
    return ok({"symbol": symbol.upper(), "venue": cfg["venue"], "interval": st["interval"], "strategy_interval": st["interval"], "market": market,
               "data_source": df.attrs.get("data_source"), "source_host": df.attrs.get("source_host"),
               "fetched_at": df.attrs.get("fetched_at"),
               "candles": [{"time": int(t[i]), "open": r.open, "high": r.high, "low": r.low, "close": r.close,
                            "qv": _num(qv[i]) if i < len(qv) and len(qv) == len(ind) else None}
                           for i, r in enumerate(ind.itertuples())],
               "fast": [{"time": int(t[i]), "value": v} for i, v in enumerate(ind["sma_fast"]) if not pd.isna(v)],
               "slow": [{"time": int(t[i]), "value": v} for i, v in enumerate(ind["sma_slow"]) if not pd.isna(v)],
               "trend": [{"time": int(t[i]), "value": v} for i, v in enumerate(ind["trend_ma"]) if not pd.isna(v)],
               "fast_ma": st["fast_ma"], "slow_ma": st["slow_ma"], "trend_ma": st.get("trend_ma", 0),
               "kind": st.get("kind", "dual_ma"), "flow": flow_detail, "markers": markers})


# ---------------- 纸面 / 自动交易 ----------------
@app.post("/api/cycle")
def cycle(bot: str = ""):
    try:
        return ok(engine.run_cycle(_cfg(bot), note="手动执行"))
    except MarketDataError as e:
        raise HTTPException(502, str(e)) from e


@app.get("/api/worker/status")
def worker_status():
    """Read-only worker probe (avoid POST /api/worker/status → 405)."""
    return ok(worker.status())


@app.post("/api/worker/{action}")
def worker_ctl(action: str):
    if action == "start":
        S.update({"worker": {"enabled": True}})
        worker.start()
    elif action == "stop":
        S.update({"worker": {"enabled": False}})
        worker.stop()
    elif action == "status":
        # Allow POST /api/worker/status for clients that only speak POST.
        return ok(worker.status())
    else:
        raise HTTPException(404)
    return ok(worker.status())


@app.post("/api/kill")
def kill():
    return ok(engine.kill_switch())


@app.post("/api/paper/flatten")
def paper_flatten(bot: str = ""):
    """一键清仓：按官方价平掉全部纸面持仓。实盘仅在闸门全开时发减仓单；默认纸面、不关闭自动交易。"""
    return ok(engine.flatten_all(_cfg(bot)))


@app.post("/api/positions/{symbol}/close")
def position_close(symbol: str, bot: str = ""):
    out = engine.close_position(symbol, _cfg(bot))
    if not out.get("ok"):
        err = out.get("error") or "平仓失败"
        code = 404 if "无" in err and "持仓" in err else 409
        raise HTTPException(code, err)
    return ok(out)


@app.post("/api/positions/{symbol}/halt")
def position_halt(symbol: str, bot: str = ""):
    return ok(engine.set_halt(symbol, True, _cfg(bot)))


@app.post("/api/positions/{symbol}/resume")
def position_resume(symbol: str, bot: str = ""):
    return ok(engine.set_halt(symbol, False, _cfg(bot)))


# ---------------- 量化自动交易（多机器人 · 实时） ----------------
def _bot_summary(cfg_all: dict, bid: str) -> dict:
    c = S.bot_cfg(cfg_all, bid)
    st = c["strategy"]
    b = (cfg_all.get("bots") or {}).get(bid, {})
    enabled = True if bid == "main" else bool(b.get("enabled"))
    rk_ = c["risk"]
    out = {"id": bid, "name": "主策略 4h 双均线" if bid == "main" else c.get("_bot_name", bid), "enabled": enabled,
           "horizon": c.get("_horizon", "long"), "leverage": [rk_.get("leverage_min", 1), rk_.get("leverage_max", 1)],
           "max_risk_per_trade": rk_.get("max_risk_per_trade"), "max_total_risk": rk_.get("max_total_risk"),
           "paper_only": bid != "main", "symbols": list(c.get("symbols") or []), "interval": st["interval"], "exec_market": st.get("exec_market", "perp"),
           "fast_ma": st["fast_ma"], "slow_ma": st["slow_ma"], "trend_ma": st.get("trend_ma", 0),
           "atr_stop_mult": st["atr_stop_mult"], "btc_regime_ma": st.get("btc_regime_ma", 0),
           "btc_regime_interval": st.get("btc_regime_interval") or st["interval"], "kind": st.get("kind", "dual_ma"),
           "starting_equity": c["risk"]["starting_equity_usdt"], "validated": bid == "main",
           "worker": (worker.status().get("bots") or {}).get(bid, {})}
    if bid != "main" and not enabled and not engine.bot_db_path(bid).exists():
        return {**out, "equity": None, "positions": [], "long_notional": 0.0, "short_notional": 0.0}
    bk = engine.book(c)
    eq = bk.equity()
    pos = [{"symbol": p.symbol, "market": p.market, "side": p.side, "qty": p.qty, "entry_price": p.entry_price,
            "entry_time": p.entry_time, "mark_price": p.mark_price, "mark_time": p.mark_time, "stop_price": p.stop_price,
            "notional": p.qty * p.mark_price, "upnl": p.upnl(), "upnl_pct": p.upnl_pct(), "halted": p.symbol in bk.halts,
            "leverage": float(p.leverage or 1.0), "liq_price": float(p.liq_price or 0.0),
            "margin": p.qty * p.mark_price / max(1.0, float(p.leverage or 1.0)),
            "tp_price": (p.entry_price + p.direction * float(st.get("tp_r") or 0) * abs(p.entry_price - p.stop_price))
            if float(st.get("tp_r") or 0) > 0 else None}
           for p in bk.positions.values()]
    return {**out, "equity": eq, "starting_book": bk.starting, "total_return": eq / bk.starting - 1 if bk.starting else 0,
            "margin": bk.margin(), "open_risk": bk.open_risk(),
            "leverage_range": [c["risk"].get("leverage_min", 1), c["risk"].get("leverage_max", 1)] if float(c["risk"].get("leverage_max", 1) or 1) > 1 else None,
            "realized_pnl": bk.realized - bk.starting, "unrealized": eq - bk.realized, "gross": bk.gross(), "net": bk.net(),
            "long_notional": sum(x["notional"] for x in pos if x["side"] == "long"),
            "short_notional": sum(x["notional"] for x in pos if x["side"] == "short"),
            "funding_total": bk.funding_total(), "positions": pos, "recent_fills": list(reversed(bk.fills()[-20:])),
            "ledger": [{"time": r["time"], "equity": float(r["equity_usdt"])} for r in bk.ledger()[-300:]]}


@app.get("/api/autotrade")
def autotrade():
    """量化自动交易页：所有机器人（主策略 + 附加）的账本摘要、实时执行状态、实盘闸门。只读，不发起新行情请求。"""
    cfg = S.load()
    live_ok, reasons = guard.check(cfg, cfg["venue"])
    bots = [_bot_summary(cfg, b) for b in S.bot_ids(cfg, enabled_only=False)]
    st = stream.status(cfg["venue"])
    return ok({"time": iso(utcnow()), "time_sh": sh(utcnow()), "venue": cfg["venue"],
               "mode": "live" if S.live_armed(cfg) else "paper", "live_gate_open": live_ok, "live_block_reasons": reasons,
               "worker": worker.status(), "realtime": {**cfg.get("realtime", {}), "tick_watcher": dict(engine.TICK_STATS),
                                                       "stream_mode": st.get("mode"), "quotes_ws_fresh": st.get("quotes_ws_fresh")},
               "symbols": cfg["symbols"], "risk": cfg["risk"], "bots": bots})


@app.post("/api/bots/{bot}/{action}")
def bot_ctl(bot: str, action: str):
    """启用 / 停用附加机器人（主策略由 /api/worker/start|stop 控制）。停用不平仓，持仓仍受止损保护直到手动平仓。"""
    if bot == "main":
        raise HTTPException(400, "主策略请用 /api/worker/start 或 /api/worker/stop")
    cfg = S.load()
    if bot not in (cfg.get("bots") or {}):
        raise HTTPException(404, f"没有这个机器人：{bot}")
    if action not in ("enable", "disable"):
        raise HTTPException(404)
    S.update({"bots": {bot: {"enabled": action == "enable"}}})
    worker.kick(f"bot {bot} {action}")
    return ok(_bot_summary(S.load(), bot))


@app.post("/api/paper/reset")
def paper_reset(bot: str = ""):
    cfg = _cfg(bot)
    bid = engine.bot_of(cfg)
    # 停用的附加机器人不在 worker 里跑，可以单独重置；主策略 / 运行中的机器人需先停止自动交易
    in_worker = bid == "main" or bid in S.bot_ids(S.load())
    if worker.status()["running"] and in_worker:
        raise HTTPException(409, "请先停止自动交易（或先停用这个机器人）")
    engine.book(cfg).reset(cfg["risk"]["starting_equity_usdt"])
    engine.export_paper_csv(cfg)
    return ok({"reset": True})


@app.get("/api/fills")
def fills(bot: str = ""):
    return ok(list(reversed(engine.book(_cfg(bot)).fills())))


@app.get("/api/orders")
def orders(bot: str = ""):
    return ok(engine.book(_cfg(bot)).orders(300))


@app.get("/api/trades")
def trades(bot: str = ""):
    """Round-trip paper trade records (entry/exit paired). Newest first."""
    return ok(list(reversed(engine.book(_cfg(bot)).trade_records())))


# ---------------- 设置 / 密钥 ----------------
@app.get("/api/settings")
def get_settings():
    return ok(S.load())


@app.put("/api/settings")
def put_settings(patch: dict = Body(...)):
    patch.pop("live", None)  # 实盘相关只能走 /api/live
    # 有纸面持仓时禁止切换行情源：入场价/止损应按同一交易所公共价计价，避免 OKX↔Gate 混用
    if "venue" in patch:
        cur = S.load()
        want = str(patch.get("venue") or "").lower()
        if want in ("okx", "gate") and want != cur.get("venue"):
            n = sum(len(engine.book(S.bot_cfg(cur, b)).positions) for b in S.bot_ids(cur, enabled_only=False)
                    if b == "main" or engine.bot_db_path(b).exists())
            if n:
                raise HTTPException(
                    409,
                    f"当前有 {n} 个纸面持仓，不能切换行情源。请先平仓（紧急停止）或重置账本后再切换 OKX / Gate。",
                )
    try:
        return ok(S.update(patch))
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@app.put("/api/live")
def put_live(body: dict = Body(...)):
    """切换纸面/实盘。开启实盘必须同时提交确认语；关闭随时可以。"""
    cur = S.load()["live"]
    new = {**cur, **{k: body[k] for k in ("mode", "live_enabled", "okx_demo", "gate_testnet", "confirm_phrase") if k in body}}
    if new["mode"] == "live" or new["live_enabled"]:
        if new.get("confirm_phrase") != S.LIVE_CONFIRM_PHRASE:
            raise HTTPException(400, f"开启实盘需要输入确认语：{S.LIVE_CONFIRM_PHRASE}")
    else:
        new["confirm_phrase"] = ""
    cfg = S.update({"live": new})
    okk, reasons = guard.check(cfg, cfg["venue"])
    return ok({"live": cfg["live"], "live_gate_open": okk, "live_block_reasons": reasons})


@app.get("/api/keys")
def keys_status():
    return ok(vault.status())


@app.put("/api/keys/{exchange}")
def keys_put(exchange: str, body: dict = Body(...)):
    try:
        vault.set_keys(exchange, body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return ok(vault.status())


@app.delete("/api/keys/{exchange}")
def keys_delete(exchange: str):
    vault.delete_keys(exchange)
    return ok(vault.status())


@app.post("/api/keys/{exchange}/test")
def keys_test(exchange: str):
    """只读连通性测试：查询余额，不下单。"""
    k = vault.get_keys(exchange)
    if not k:
        raise HTTPException(400, "密钥未完整配置")
    cfg = S.load()
    try:
        if exchange == "okx":
            from .live.okx import OkxTrader
            r = OkxTrader(k, demo=cfg["live"]["okx_demo"]).balance()
            n = len((r.get("data") or [{}])[0].get("details", []))
        else:
            from .live.gate import GateTrader
            r = GateTrader(k).balance()
            n = len(r) if isinstance(r, list) else 0
        return ok({"ok": True, "message": f"连接成功（只读），返回 {n} 个币种余额"})
    except Exception as e:  # noqa: BLE001
        return ok({"ok": False, "message": str(e)[:300]})


# ---------------- 回测 ----------------
def _bt_payload(run: dict, eqdf: pd.DataFrame, trades: pd.DataFrame) -> dict:
    step = max(1, len(eqdf) // 800)
    return {"run_id": run["run_id"], "summary": run["summary"], "data_errors": run.get("data_errors", {}),
            "generated_at": run["created_at"], "generated_at_la": la(pd.Timestamp(run["created_at"]).to_pydatetime()),
            "generated_at_sh": sh(pd.Timestamp(run["created_at"]).to_pydatetime()),
            "equity": [{"time": int(pd.Timestamp(r.time).timestamp()), "equity": r.equity, "drawdown": r.drawdown}
                       for r in eqdf.iloc[::step].itertuples()],
            "trades": trades.to_dict("records")}


@app.get("/api/tune")
def tune_status(bot: str = "main"):
    from . import tune
    try:
        S.bot_cfg(S.load(), bot)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    return ok(tune.status(bot))


@app.post("/api/tune")
def tune_start(bot: str = "main"):
    from . import tune
    try:
        S.bot_cfg(S.load(), bot)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    if not tune.start(bot, "手动"):
        raise HTTPException(409, "已有自动调参在运行，请稍后再试")
    return ok({"started": True})


@app.post("/api/backtest")
def backtest(body: dict = Body(default={})):
    base = S.load()
    bot = str(body.get("bot") or "main")
    try:
        cfg = S.bot_cfg(base, bot)
    except KeyError as e:
        raise HTTPException(404, f"没有这个机器人：{bot}") from e
    cfg = {k: v for k, v in cfg.items() if not k.startswith("_")}
    cfg["bots"] = {}
    if body.get("venue") in ("okx", "gate"):
        cfg["venue"] = body["venue"]
    for k in ("interval", "fast_ma", "slow_ma", "atr_stop_mult", "confirm_bars", "exec_market", "trend_ma",
              "btc_regime_ma", "tp_r", "rebalance_band", "port_vol_target", "name_vol_target", "chop_n",
              "flow_entry", "flow_exit", "flow_min_agree", "flow_smooth", "flow_z_lookback", "flow_tfs"):
        if body.get(k) is not None and body.get(k) != "":
            cfg["strategy"][k] = body[k]
    try:
        cfg = S.validate(cfg)
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(400, str(e)) from e
    if cfg["strategy"].get("kind") == "taker_flow":
        return _flow_backtest(cfg, int(body.get("days") or 30))
    bars = int(body.get("bars", 1500))
    bars = max(cfg["strategy"]["slow_ma"] + 50, min(5000, bars))
    if not _bt_lock.acquire(blocking=False):
        raise HTTPException(409, "已有回测在运行")
    try:
        frames, errs = mcache.many(cfg["venue"], cfg["symbols"], cfg["strategy"]["interval"], bars)
        if not frames["spot"] or not frames["perp"]:
            raise HTTPException(502, f"官方公共行情获取失败（不会用任何替代数据）：{errs}")
        try:
            res = run_backtest(frames, cfg)
        except ValueError as e:
            raise HTTPException(502, f"{e}；行情错误：{errs}") from e
        prov = mcache.data_provenance(frames)
        summ = {**res["summary"], "venue": cfg["venue"], **prov, "bars_requested": bars,
                "data_errors": "; ".join(f"{k}: {v}" for k, v in errs.items())}
        eqdf, tr = res["equity"], res["trades"]
        return ok(_store_bt(cfg, summ, eqdf, tr, prov, errs, {"bars": bars}))
    finally:
        _bt_lock.release()


def _store_bt(cfg, summ, eqdf, tr, prov, errs, extra) -> dict:
    created = iso(utcnow())
    with db.tx() as c:
        cur = c.execute("INSERT INTO backtest_runs(created_at,venue,data_source,fetched_at,params,summary) VALUES(?,?,?,?,?,?)",
                        (created, summ.get("venue", cfg["venue"]), prov["data_source"], prov["fetched_at"],
                         db.dumps({"strategy": cfg["strategy"], "risk": cfg["risk"], "fees": cfg["fees"],
                                   "symbols": cfg["symbols"], **extra}), db.dumps(clean(summ))))
        run_id = cur.lastrowid
        c.executemany("INSERT INTO backtest_equity VALUES(?,?,?,?,?,?,?)",
                      [(run_id, r.time, r.equity, r.drawdown, r.gross_exposure, r.net_exposure, int(r.positions))
                       for r in eqdf.itertuples()])
        cols = ["symbol", "market", "side", "entry_time", "entry_price", "qty", "notional_usdt", "stop_price", "exit_time",
                "exit_price", "exit_reason", "pnl_usdt", "fees_usdt", "return_pct", "bars_held", "status"]
        c.executemany(f"INSERT INTO backtest_trades(run_id,seq,{','.join(cols)}) VALUES({','.join('?' * (len(cols) + 2))})",
                      [(run_id, i, *[clean(getattr(r, k)) for k in cols]) for i, r in enumerate(tr.itertuples())])
    _export_bt(run_id, summ, eqdf, tr, summ.get("venue", cfg["venue"]), prov)
    return _bt_payload({"run_id": run_id, "summary": {**summ, "run_id": run_id}, "created_at": created, "data_errors": errs}, eqdf, tr)


def _flow_backtest(cfg: dict, days: int):
    """多周期主动买卖量回测：Gate 官方 5m 永续 K 线 + contract_stats 主动量（最近约 34 天；1m 无公开历史，不含）。"""
    from . import flow
    if not _bt_lock.acquire(blocking=False):
        raise HTTPException(409, "已有回测在运行")
    try:
        try:
            res = flow.backtest(cfg, days)
        except (ValueError, MarketDataError) as e:
            raise HTTPException(502, str(e)) from e
        summ = {**res["summary"], **res["provenance"], "data_errors": "; ".join(f"{k}: {v}" for k, v in res["errors"].items())}
        return ok(_store_bt(cfg, summ, res["equity"], res["trades"], res["provenance"], res["errors"], {"days": days}))
    finally:
        _bt_lock.release()


def _export_bt(run_id, summ, eqdf, tr, venue, prov):
    d = OUTPUT_DIR / "backtest"
    d.mkdir(parents=True, exist_ok=True)
    tag = {"run_id": run_id, "venue": venue, "data_source": prov["data_source"], "fetched_at": prov["fetched_at"]}
    eqdf.assign(**tag).to_csv(d / "backtest_equity.csv", index=False)
    tr.assign(**tag, price_market=tr["market"] if "market" in tr else tr["side"].map({"long": "spot", "short": "perp"})).to_csv(d / "backtest_trades.csv", index=False)
    pd.DataFrame([{"metric": k, "value": v} for k, v in {"run_id": run_id, **summ}.items()]).to_csv(
        d / "backtest_summary.csv", index=False)


@app.get("/api/backtest/latest")
def backtest_latest():
    r = db.query("SELECT * FROM backtest_runs ORDER BY run_id DESC LIMIT 1")
    if not r:
        return ok({})
    run = r[0]
    run["summary"] = {**json.loads(run["summary"]), "run_id": run["run_id"]}
    eqdf = pd.DataFrame(db.query("SELECT time, equity, drawdown FROM backtest_equity WHERE run_id=? ORDER BY time", (run["run_id"],)))
    tr = pd.DataFrame(db.query("SELECT * FROM backtest_trades WHERE run_id=? ORDER BY seq", (run["run_id"],)))
    tr = tr.drop(columns=["run_id", "seq"], errors="ignore").fillna({"exit_time": "", "exit_reason": ""})
    return ok(_bt_payload(run, eqdf, tr))


@app.get("/api/backtest/runs")
def backtest_runs():
    rows = db.query("SELECT run_id, created_at, venue, data_source, fetched_at, summary FROM backtest_runs ORDER BY run_id DESC LIMIT 50")
    for r in rows:
        sm = json.loads(r.pop("summary"))
        r.update({k: sm.get(k) for k in ("total_return", "max_drawdown", "sharpe", "win_rate", "start_time", "end_time", "bars")})
    return ok(rows)


# ---------------- 实时推送（SSE） ----------------
def _live_payload() -> dict:
    cfg = S.load()
    bk = engine.book(cfg)
    eq = bk.equity()
    snap = stream.snapshot(cfg["venue"])
    st = stream.status(cfg["venue"])
    return clean({
        "time": iso(utcnow()), "venue": cfg["venue"], "interval": cfg["strategy"]["interval"],
        "stream": {k: v for k, v in st.items() if k != "connections"},
        "connections": [{k: c.get(k) for k in ("name", "status", "url", "last_msg", "last_msg_age_sec", "reconnects", "last_error")}
                        for c in st.get("connections") or []],
        "prices": snap["prices"], "forming": snap["forming"],
        "mark_candles": snap.get("mark_candles") or {},
        "paper": {"equity": eq, "realized": bk.realized, "unrealized": eq - bk.realized, "gross": bk.gross(),
                  "net": bk.net(), "total_pnl": eq - bk.starting,
                  "positions": {p.symbol: {"mark": p.mark_price, "mark_time": p.mark_time, "source": p.mark_source,
                                           "entry": p.entry_price, "upnl": p.upnl(), "upnl_pct": p.upnl_pct(),
                                           "weight": (p.qty * p.mark_price / eq) if eq else 0,
                                           "notional": p.qty * p.mark_price} for p in bk.positions.values()}},
        "worker": {k: v for k, v in worker.status().items() if k != "last_result"},
    })


@app.get("/api/stream")
async def sse():
    async def gen():
        last, beat = -1, 0.0
        yield "retry: 3000\n\n"
        while True:
            v = stream.version()
            now = asyncio.get_running_loop().time()
            if v != last or now - beat > 10:
                last, beat = v, now
                yield f"event: tick\ndata: {json.dumps(_live_payload(), ensure_ascii=False)}\n\n"
            await asyncio.sleep(1.5)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/stream/status")
@app.get("/api/market/status")
def stream_status():
    """Live WS/REST stream health. /api/market/status is a monitoring alias."""
    cfg = S.load()
    return ok(stream.status(cfg["venue"]))


@app.get("/api/config")
def config_alias():
    """Monitoring alias → non-secret settings (same as GET /api/settings)."""
    return ok(S.load())


EXPORTS = {"signals": "signals.csv", "paper_positions": "paper_positions.csv", "paper_fills": "paper_fills.csv",
           "paper_trades": "paper_trades.csv", "paper_orders": "paper_orders.csv",
           "paper_ledger": "paper_ledger.csv", "backtest_equity": "backtest/backtest_equity.csv",
           "backtest_trades": "backtest/backtest_trades.csv", "backtest_summary": "backtest/backtest_summary.csv"}


@app.get("/api/export/{name}.csv")
def export(name: str):
    if name not in EXPORTS:
        raise HTTPException(404)
    if name.startswith("paper"):
        engine.export_paper_csv(S.load())
    p = OUTPUT_DIR / EXPORTS[name]
    if not p.exists():
        raise HTTPException(404, "尚未生成，请先运行对应功能")
    return FileResponse(p, media_type="text/csv; charset=utf-8", filename=p.name)


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    """单页前端（浅色鼠尾草绿 v3）：首页 / 自动交易 / 行情信号 / 回测 / 持仓成交 / 风控策略 / API 与实盘 / 帮助。"""
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/autotrade")
@app.get("/classic")
def legacy_paths():
    """旧链接兼容：统一跳到新前端。"""
    from fastapi.responses import RedirectResponse
    return RedirectResponse("/#/auto")


# 2026-12-11：极端行情风控状态（四级熔断 / 当日回撤 / 移动止损 / 实时 ATR）
@app.get("/api/shield")
def shield_status(bot: str = "main", symbol: str = "", ratr: int = 0, side: str = "long"):
    from . import engine as E, ratr as RA, shield as SH
    try:
        cfg = S.bot_cfg(S.load(), bot)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    bk = E.book(cfg)
    st = cfg["strategy"]
    syms = list(dict.fromkeys(list(cfg["symbols"]) + list(bk.positions)))
    if symbol:
        symbol = symbol.upper()
    out = {"bot": bot, "venue": cfg["venue"],
           "switches": {k: st.get(k, SH.DEFAULTS[k]) for k in SH.DEFAULTS},
           "ioc_open": bool((cfg.get("live") or {}).get("ioc_open")),
           "account": SH.bot_levels(bk), "drawdown": SH.daily_drawdown(bk),
           "symbols": {s: SH.symbol_levels(cfg["venue"], s) for s in syms},
           "feed": {s: SH.feed(cfg["venue"], s) for s in syms},
           "trail": {s: v for s, v in SH.trail_info(bot).items() if s in bk.positions},
           "last_cycle": E._SHIELD_LAST.get(bot) or {}}
    if symbol and ratr:
        try:
            snap = RA.snapshot(cfg["venue"], symbol, "perp")
        except Exception as e:  # noqa: BLE001
            raise HTTPException(502, f"实时 ATR 取数失败：{e}") from e
        px = snap.get("price")
        r = snap["r"]
        info = {"r": r, "rho_micro": snap["rho_micro"], "rho_macro": snap["rho_macro"], "macro_dir": snap["macro_dir"],
                "price": px, "errors": snap["errors"], "levels": SH.symbol_levels(cfg["venue"], symbol, snap)}
        if px and r.get("1m") and r.get("5m") and r.get("15m"):
            bk_fee = 2 * bk.fee_for("perp")
            ms = RA.mm_stop(px, r["1m"], r["5m"], r["15m"], bk_fee)
            mult = SH.size_mult(side="short" if side == "short" else "long", snap=snap, dd=out["drawdown"]["now"], flip=False)
            info["mm_stop"], info["side"] = ms, "short" if side == "short" else "long"
            info["spec_leverage"] = RA.spec_leverage(px, ms["d_stop"], mult["mult"], SH.is_major(symbol))
        out["ratr"] = info
    return ok(out)


# 2026-12-11：风控实验室（OKX 1m 逐分钟回放，见 qtw/lab.py）
@app.get("/api/lab")
def lab_status(bot: str = "main"):
    from . import lab
    try:
        S.bot_cfg(S.load(), bot)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    st = lab.status(bot)
    st["busy"] = lab.running()
    return ok(st)


@app.post("/api/lab")
def lab_start(bot: str = "main", days: int = 180):
    from . import lab
    try:
        S.bot_cfg(S.load(), bot)
    except KeyError as e:
        raise HTTPException(404, str(e)) from e
    opts = lab.day_options(bot)
    if days not in opts:
        raise HTTPException(400, f"days 只能是 {' / '.join(map(str, opts))}")
    if not lab.start(bot, days):
        raise HTTPException(409, "已有一个风控测试在运行，请等它结束")
    return ok({"started": True})
