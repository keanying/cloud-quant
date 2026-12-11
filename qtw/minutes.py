"""OKX USDT 永续 1 分钟官方 K 线：下载 + 本地存储（风控实验室用）。

* 数据：OKX `/api/v5/market/history-candles`（bar=1m，每次 300 根，往前翻页），只保留已收盘（confirm=1）的 K 线。
* 存储：`data/minutes/okx_perp_<SYMBOL>.npz`（毫秒时间 + 开高低收 + 成交额），增量补齐两端，不重复下载。
* Gate 的 1m 历史只给最近 10000 根（约 7 天），所以 1m 回放只用 OKX。
* 全局限速 8 次 / 秒（OKX 公共接口限制 20 次 / 2 秒），失败重试 3 次后报错，绝不补造数据。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np

from .market import MarketDataError
from .paths import DATA_DIR

MIN_MS = 60_000
DIR = DATA_DIR / "minutes"
COLS = ("t", "o", "h", "l", "c", "qv")
_RATE = 8.0
_rl = threading.Lock()
_last = [0.0]
_flock: dict = {}


def _throttle():
    with _rl:
        wait = _last[0] + 1.0 / _RATE - time.time()
        if wait > 0:
            time.sleep(wait)
        _last[0] = time.time()


def path(sym: str):
    return DIR / f"okx_perp_{sym}.npz"


def load(sym: str) -> dict | None:
    p = path(sym)
    if not p.exists():
        return None
    with np.load(p) as z:
        return {k: z[k] for k in COLS}


def _save(sym: str, d: dict) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    tmp = path(sym).with_name(path(sym).stem + ".tmp.npz")
    np.savez_compressed(tmp, **d)
    tmp.replace(path(sym))


def _page(client, inst: str, after_ms: int) -> list:
    for k in range(4):
        try:
            _throttle()
            return client._data("/api/v5/market/history-candles",  # noqa: SLF001
                                {"instId": inst, "bar": "1m", "limit": 300, "after": int(after_ms)})
        except Exception as e:  # noqa: BLE001
            if k == 3:
                raise MarketDataError(f"OKX 1m 历史 K 线下载失败（{inst} after={after_ms}）：{e}") from e
            time.sleep(1.5 * (k + 1))
    return []


def _fetch_back(client, inst: str, end_ms: int, stop_ms: int, progress=None) -> list:
    """从 end_ms（不含）往前翻页，直到早于 stop_ms。返回原始行。"""
    rows, cur = [], end_ms
    while cur > stop_ms:
        page = _page(client, inst, cur)
        if not page:
            break
        page = [r for r in page if len(r) < 9 or str(r[8]) == "1"]
        if not page:
            break
        rows.extend(page)
        oldest = min(int(r[0]) for r in page)
        if oldest >= cur:
            break
        cur = oldest
        if progress:
            progress(len(page))
    return rows


def _merge(old: dict | None, rows: list) -> dict:
    if rows:
        a = np.array([[int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4]),
                       float(r[7]) if len(r) > 7 and r[7] not in (None, "") else np.nan] for r in rows])
        new = {"t": a[:, 0].astype(np.int64), "o": a[:, 1], "h": a[:, 2], "l": a[:, 3], "c": a[:, 4], "qv": a[:, 5]}
    else:
        new = {k: np.array([], dtype=np.int64 if k == "t" else float) for k in COLS}
    if old is not None:
        new = {k: np.concatenate([old[k], new[k]]) for k in COLS}
    t, idx = np.unique(new["t"], return_index=True)
    return {k: (t if k == "t" else new[k][idx]) for k in COLS}


def ensure(sym: str, start_ms: int, end_ms: int | None = None, progress=None) -> dict:
    """保证本地有 [start_ms, end_ms) 的 1m K 线（end 默认 = 当前已收盘的最后一分钟）。返回该区间的数据。"""
    from .market.okx import OkxPublic, swap_id
    end_ms = end_ms or (int(time.time() * 1000) // MIN_MS) * MIN_MS
    start_ms = (int(start_ms) // MIN_MS) * MIN_MS
    lk = _flock.setdefault(sym, threading.Lock())
    with lk:
        d = load(sym)
        cl = OkxPublic()
        inst = swap_id(sym)
        rows = []
        if d is None or not len(d["t"]):
            rows += _fetch_back(cl, inst, end_ms, start_ms, progress)
        else:
            first, last = int(d["t"][0]), int(d["t"][-1])
            if end_ms - MIN_MS > last:
                rows += _fetch_back(cl, inst, end_ms, last, progress)
            if start_ms < first:
                rows += _fetch_back(cl, inst, first, start_ms, progress)
        if rows:
            d = _merge(d, rows)
            _save(sym, d)
        if d is None:
            raise MarketDataError(f"OKX {sym} 没有 1m 历史 K 线")
        m = (d["t"] >= start_ms) & (d["t"] < end_ms)
        return {k: d[k][m] for k in COLS}


def ensure_many(symbols, start_ms: int, end_ms: int | None = None, progress=None) -> tuple[dict, dict]:
    out, errs = {}, {}

    def one(s):
        try:
            return s, ensure(s, start_ms, end_ms, progress), None
        except Exception as e:  # noqa: BLE001
            return s, None, str(e)[:200]

    with ThreadPoolExecutor(max_workers=4) as ex:
        for s, d, e in ex.map(one, symbols):
            if e:
                errs[s] = e
            else:
                out[s] = d
    return out, errs


def gaps(d: dict) -> dict:
    """数据完整性：缺失分钟数、最长缺口（分钟）。"""
    t = d["t"]
    if len(t) < 2:
        return {"bars": int(len(t)), "missing": 0, "longest_gap_min": 0}
    dt = np.diff(t) // MIN_MS
    return {"bars": int(len(t)), "missing": int((dt - 1)[dt > 1].sum()), "longest_gap_min": int(dt.max() - 1)}
