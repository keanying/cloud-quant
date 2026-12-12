"""多周期合约主动买卖量（taker flow）策略。2026-12-05 新增，作为独立附加机器人（bots.flow），只在纸面运行。

数据（全部是交易所官方公共数据，拿不到就缺失、绝不编造）：
* 5m / 15m / 30m / 1h / 4h / 1d：USDT 永续的主动买入量 / 主动卖出量
  - OKX：GET /api/v5/rubik/stat/taker-volume-contract（只给最近 100 根）
  - Gate：GET /api/v4/futures/usdt/contract_stats 的 long_taker_size / short_taker_size（可分页回看 180 天）
* 10m：两根对齐的 5m 相加（官方没有 10m 周期）
* 1m：两家都没有 1m 统计接口 → 订阅永续逐笔成交推送（OKX trades / Gate futures.trades），按吃单方向实时累加；
  只有服务运行期间的数据，没有历史，回测不含 1m

公式（只用已收盘的统计桶，因果）：
  每个周期 tf：I_t = (Σ买 − Σ卖) / (Σ买 + Σ卖)，Σ 为最近 flow_smooth 个桶
            z_t = (I_t − mean(I_{t−L..t−1})) / std(I_{t−L..t−1})，L = flow_z_lookback（扣掉该币长期的买卖偏向）
            c_t = clip(z_t / 2, −1, 1)
  决策时刻 T（5m K 线收盘）：每个周期取收盘时间 ≤ T 的最新一个桶（超过 2 个周期没更新视为缺失）
  综合分 score = Σ w·c / Σ w（只算可用周期），一致度 agree = 与 score 同号的周期数 / 可用周期数
  入场：score ≥ +flow_entry 且 agree ≥ flow_min_agree → 做多；score ≤ −flow_entry 且 agree ≥ flow_min_agree → 做空
  离场：多头 score ≤ flow_exit、空头 score ≥ −flow_exit 时平仓（满足反向入场条件则直接反手）；另有 ATR 止损
  可用周期少于 flow_min_tfs 时不新开仓

注意：docs/STRATEGY_FORMULAS.md 2026-11-10 的研究里，4h 主动买卖不平衡对下一根收益几乎没有预测力（相关 −0.05~+0.03）。
这个机器人的参数没有经过长历史样本外验证，默认关闭、只跑纸面。
"""
from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict

import numpy as np
import pandas as pd

from .market.base import HttpJson, MarketDataError

log = logging.getLogger("qtw.flow")

TFS = ["1m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"]
TF_MS = {"1m": 60_000, "5m": 300_000, "10m": 600_000, "15m": 900_000, "30m": 1_800_000,
         "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000}
TF_CN = {"1m": "1分钟", "5m": "5分钟", "10m": "10分钟", "15m": "15分钟", "30m": "30分钟", "1h": "1小时", "4h": "4小时", "1d": "1日"}
OKX_P = {"5m": "5m", "15m": "15m", "30m": "30m", "1h": "1H", "4h": "4H", "1d": "1D"}
GATE_P = {"5m": "5m", "15m": "15m", "30m": "30m", "1h": "1h", "4h": "4h", "1d": "1d"}
REST_TFS = list(OKX_P)

DEFAULTS = {"flow_tfs": list(TFS), "flow_weights": {t: 1.0 for t in TFS}, "flow_smooth": 12, "flow_z_lookback": 48,
            "flow_entry": 0.65, "flow_exit": 0.0, "flow_min_agree": 0.75, "flow_min_tfs": 4}


def params(st: dict) -> dict:
    p = {k: st.get(k, v) for k, v in DEFAULTS.items()}
    p["flow_tfs"] = [t for t in TFS if t in (p["flow_tfs"] or [])]
    w = p["flow_weights"] or {}
    p["flow_weights"] = {t: float(w.get(t, 1.0)) for t in TFS}
    return p


def validate(st: dict) -> None:
    """就地校验 / 规范化 strategy 里的 flow_* 字段（双均线策略也会带着默认值，不影响它）。"""
    p = params(st)
    if not p["flow_tfs"]:
        raise ValueError("主动买卖量策略至少要选一个周期")
    for t, v in p["flow_weights"].items():
        if not 0 <= v <= 10:
            raise ValueError(f"周期 {t} 的权重需在 0–10 之间")
    p["flow_smooth"] = int(p["flow_smooth"])
    if not 1 <= p["flow_smooth"] <= 12:
        raise ValueError("主动量平滑桶数需在 1–12 之间")
    p["flow_z_lookback"] = int(p["flow_z_lookback"])
    if not 12 <= p["flow_z_lookback"] <= 90:
        raise ValueError("主动量 z 分数回看需在 12–90 个桶之间（OKX 只提供最近 100 个桶）")
    p["flow_entry"], p["flow_exit"] = float(p["flow_entry"]), float(p["flow_exit"])
    if not 0.05 <= p["flow_entry"] <= 1:
        raise ValueError("主动量入场阈值需在 0.05–1 之间")
    if not -0.5 <= p["flow_exit"] < p["flow_entry"]:
        raise ValueError("主动量离场阈值需在 −0.5 到入场阈值之间")
    p["flow_min_agree"] = float(p["flow_min_agree"])
    if not 0.5 <= p["flow_min_agree"] <= 1:
        raise ValueError("周期一致度需在 0.5–1 之间")
    p["flow_min_tfs"] = int(p["flow_min_tfs"])
    if not 1 <= p["flow_min_tfs"] <= len(TFS):
        raise ValueError("最少可用周期数需在 1–8 之间")
    st.update(p)


# ---------------- 官方数据 ----------------
_HTTP: dict[str, HttpJson] = {}
_CACHE: dict[tuple, tuple[float, pd.DataFrame]] = {}
_CLOCK = threading.Lock()
_OKX_GAP = 0.25  # rubik 限频约 5 次 / 2 秒
_last_okx = [0.0]


def _http(venue: str) -> HttpJson:
    if venue not in _HTTP:
        if venue == "okx":
            from .net import okx_rest_bases
            _HTTP[venue] = HttpJson(okx_rest_bases(), timeout=12, max_retries=2, backoff=1.0)
        else:
            from .market.gate import BASES
            _HTTP[venue] = HttpJson(BASES, timeout=12, max_retries=2, backoff=1.0)
    return _HTTP[venue]


def _frame(rows: list[tuple[int, float, float]], tf: str, now_ms: int | None = None) -> pd.DataFrame:
    """rows = [(桶开始 ms, 主动买, 主动卖)] → 只保留已收盘的桶，按时间升序、去重。"""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    df = pd.DataFrame(rows, columns=["open_ms", "buy", "sell"])
    if df.empty:
        return pd.DataFrame(columns=["open_ms", "close_ms", "buy", "sell"])
    df = df.drop_duplicates("open_ms", keep="last").sort_values("open_ms").reset_index(drop=True)
    df["close_ms"] = df["open_ms"] + TF_MS[tf]
    df = df[df["close_ms"] <= now_ms].reset_index(drop=True)
    return df[["open_ms", "close_ms", "buy", "sell"]].astype({"buy": float, "sell": float})


def fetch(venue: str, symbol: str, tf: str, limit: int = 100, start_s: int | None = None, end_s: int | None = None) -> pd.DataFrame:
    """某币某周期的官方主动买卖量（已收盘的桶）。10m 由 5m 合成，1m 由逐笔推送汇总（见 live_1m）。"""
    if tf == "1m":
        return live_1m(venue, symbol)
    if tf == "10m":
        five = fetch(venue, symbol, "5m", limit * 2 + 2, start_s, end_s)
        return combine_10m(five)
    base = symbol[:-4] if symbol.endswith("USDT") else symbol
    if venue == "okx":
        with _CLOCK:
            wait = _OKX_GAP - (time.time() - _last_okx[0])
            if wait > 0:
                time.sleep(wait)
            _last_okx[0] = time.time()
        j = _http("okx").get("/api/v5/rubik/stat/taker-volume-contract",
                             {"instId": f"{base}-USDT-SWAP", "period": OKX_P[tf], "limit": min(100, int(limit))})
        if str(j.get("code")) != "0":
            raise MarketDataError(f"OKX taker-volume-contract code={j.get('code')} msg={j.get('msg')}")
        rows = [(int(r[0]), float(r[2]), float(r[1])) for r in j.get("data") or [] if len(r) >= 3]  # [ts, sellVol, buyVol]
        return _frame(rows, tf)
    if venue == "gate":
        q = {"contract": f"{base}_USDT", "interval": GATE_P[tf], "limit": min(1000, int(limit))}
        if start_s is None:
            d = _http("gate").get("/futures/usdt/contract_stats", q)
            if not isinstance(d, list):
                raise MarketDataError(f"Gate contract_stats 返回格式异常: {str(d)[:120]}")
            rows = [(int(r["time"]) * 1000, float(r.get("long_taker_size") or 0), float(r.get("short_taker_size") or 0)) for r in d]
            return _frame(rows, tf)
        rows, cur, step = [], int(start_s), TF_MS[tf] // 1000
        end_s = int(end_s or time.time())
        while cur < end_s:
            d = _http("gate").get("/futures/usdt/contract_stats", {**q, "limit": 1000, "from": cur})
            if not isinstance(d, list):
                raise MarketDataError(f"Gate contract_stats 返回格式异常: {str(d)[:120]}")
            if not d:
                break
            rows += [(int(r["time"]) * 1000, float(r.get("long_taker_size") or 0), float(r.get("short_taker_size") or 0)) for r in d]
            nxt = max(int(r["time"]) for r in d) + step
            if nxt <= cur:
                break
            cur = nxt
            time.sleep(0.05)
        return _frame(rows, tf)
    raise ValueError(f"不支持的交易所: {venue}")


def combine_10m(five: pd.DataFrame) -> pd.DataFrame:
    """两根对齐（开盘在 10 分钟整点）的已收盘 5m 桶相加成一根 10m；缺一半的不合成。"""
    if five.empty:
        return pd.DataFrame(columns=["open_ms", "close_ms", "buy", "sell"])
    f = five.copy()
    f["k"] = (f["open_ms"] // TF_MS["10m"]) * TF_MS["10m"]
    g = f.groupby("k").agg(buy=("buy", "sum"), sell=("sell", "sum"), n=("buy", "size")).reset_index()
    g = g[g["n"] == 2].rename(columns={"k": "open_ms"})
    g["close_ms"] = g["open_ms"] + TF_MS["10m"]
    return g[["open_ms", "close_ms", "buy", "sell"]].reset_index(drop=True)


def cached(venue: str, symbol: str, tf: str, limit: int) -> pd.DataFrame:
    """按周期缓存：在下一个桶应收盘（+ 20 秒交易所出数延迟）之前不重复请求。"""
    key = (venue, symbol, tf, limit)
    now = time.time() * 1000
    hit = _CACHE.get(key)
    if hit and now < hit[0]:
        return hit[1]
    df = fetch(venue, symbol, tf, limit)
    step = TF_MS["5m" if tf == "10m" else tf]
    _CACHE[key] = ((now // step + 1) * step + 20_000, df)
    return df


# ---------------- 1m：逐笔成交实时汇总 ----------------
_LIVE: dict[tuple[str, str], "OrderedDict[int, list[float]]"] = {}
_LIVE_LOCK = threading.Lock()
LIVE_KEEP_MIN = 600
LIVE_STATS = {"trades": 0, "last_ms": 0}


def on_trade(venue: str, symbol: str, side: str, size: float, ts_ms: int) -> None:
    """逐笔成交回调（stream.py 调用）：side = buy / sell 为吃单方向，size 为合约张数（同一币内口径一致即可）。"""
    if not size or side not in ("buy", "sell"):
        return
    m = int(ts_ms) // 60_000 * 60_000
    with _LIVE_LOCK:
        d = _LIVE.setdefault((venue, symbol), OrderedDict())
        b = d.get(m)
        if b is None:
            b = d[m] = [0.0, 0.0]
            while len(d) > LIVE_KEEP_MIN:
                d.popitem(last=False)
        b[0 if side == "buy" else 1] += abs(float(size))
        LIVE_STATS["trades"] += 1
        LIVE_STATS["last_ms"] = int(ts_ms)


def live_1m(venue: str, symbol: str, now_ms: int | None = None) -> pd.DataFrame:
    """已收盘的 1m 桶。服务启动后的第一分钟不完整，丢弃；中间断流的分钟也不补。"""
    with _LIVE_LOCK:
        d = list((_LIVE.get((venue, symbol)) or {}).items())
    if len(d) < 2:
        return pd.DataFrame(columns=["open_ms", "close_ms", "buy", "sell"])
    rows = [(m, b, s) for m, (b, s) in d[1:]]
    return _frame(rows, "1m", now_ms)


# ---------------- 特征与信号（纯函数，回测与实盘共用） ----------------
def tf_features(df: pd.DataFrame, smooth: int, zlb: int) -> pd.DataFrame:
    """每个已收盘桶的不平衡 I、z 分数与得分 c ∈ [−1, 1]。z 只用之前 zlb 个桶的均值 / 标准差（不含当桶）。"""
    if df is None or df.empty:
        return pd.DataFrame(columns=["close_ms", "imb", "z", "c", "buy", "sell"])
    b = df["buy"].rolling(smooth, min_periods=smooth).sum()
    s = df["sell"].rolling(smooth, min_periods=smooth).sum()
    tot = b + s
    imb = ((b - s) / tot.where(tot > 0)).astype(float)
    mu = imb.shift(1).rolling(zlb, min_periods=max(8, zlb // 2)).mean()
    sd = imb.shift(1).rolling(zlb, min_periods=max(8, zlb // 2)).std()
    z = (imb - mu) / sd.where(sd > 1e-9)
    c = (z / 2).clip(-1, 1)
    return pd.DataFrame({"close_ms": df["close_ms"].astype("int64"), "imb": imb, "z": z, "c": c,
                         "buy": df["buy"], "sell": df["sell"]}).reset_index(drop=True)


def align(feats: dict[str, pd.DataFrame], times_ms) -> dict[str, np.ndarray]:
    """每个决策时刻取各周期收盘 ≤ T 的最新桶得分；超过 2 个周期没更新视为缺失（NaN）。"""
    t = np.asarray(times_ms, dtype="int64")
    out = {}
    for tf, f in feats.items():
        f = f.dropna(subset=["c"])
        if f.empty:
            out[tf] = np.full(len(t), np.nan)
            continue
        cm = f["close_ms"].to_numpy("int64")
        idx = np.searchsorted(cm, t, side="right") - 1
        ok = idx >= 0
        val = np.full(len(t), np.nan)
        val[ok] = f["c"].to_numpy(float)[idx[ok]]
        stale = np.zeros(len(t), bool)
        stale[ok] = (t[ok] - cm[idx[ok]]) > 2 * TF_MS[tf] + 60_000
        val[stale] = np.nan
        out[tf] = val
    return out


def composite(aligned: dict[str, np.ndarray], weights: dict[str, float]):
    """→ (score, agree, n_avail) 三个数组。"""
    tfs = [t for t in aligned if weights.get(t, 1.0) > 0]
    if not tfs:
        z = np.zeros(0)
        return z, z, z
    m = np.vstack([aligned[t] for t in tfs])
    w = np.array([weights.get(t, 1.0) for t in tfs])[:, None]
    avail = ~np.isnan(m)
    wsum = (w * avail).sum(0)
    score = np.where(wsum > 0, np.nansum(m * w, 0) / np.where(wsum > 0, wsum, 1), np.nan)
    n = avail.sum(0)
    same = (np.sign(np.nan_to_num(m)) == np.sign(score)[None, :]) & avail & (np.nan_to_num(m) != 0)
    agree = np.where(n > 0, same.sum(0) / np.where(n > 0, n, 1), 0.0)
    return score, agree, n


def signals(score, agree, n, p: dict) -> np.ndarray:
    """带滞回的有状态信号：+1 做多 / −1 做空 / 0 空仓。"""
    ent, ex, ma, mt = p["flow_entry"], p["flow_exit"], p["flow_min_agree"], p["flow_min_tfs"]
    out = np.zeros(len(score), dtype=int)
    pos = 0
    for i in range(len(score)):
        s = score[i]
        if not np.isfinite(s):
            out[i] = pos
            continue
        ok = n[i] >= mt and agree[i] >= ma
        want = 1 if (ok and s >= ent) else -1 if (ok and s <= -ent) else 0
        if pos == 0:
            pos = want
        elif pos == 1 and s <= ex:
            pos = want if want == -1 else 0
        elif pos == -1 and s >= -ex:
            pos = want if want == 1 else 0
        out[i] = pos
    return out


def to_ms(t) -> np.ndarray:
    """时间序列 → 毫秒整数（不依赖 datetime64 的存储单位：pandas 可能是 ns 也可能是 us）。"""
    idx = pd.DatetimeIndex(pd.to_datetime(pd.Series(t).to_numpy(), utc=True))
    return np.asarray((idx - pd.Timestamp(0, tz="UTC")) // pd.Timedelta(milliseconds=1), dtype="int64")


# ---------------- 实盘 / 纸面引擎接口 ----------------
def symbol_features(venue: str, symbol: str, st: dict) -> tuple[dict[str, pd.DataFrame], dict[str, str]]:
    p = params(st)
    need = p["flow_z_lookback"] + p["flow_smooth"] + 4
    feats, errs = {}, {}
    for tf in p["flow_tfs"]:
        try:
            raw = live_1m(venue, symbol) if tf == "1m" else cached(venue, symbol, tf, min(100, need) if venue == "okx" else need)
            feats[tf] = tf_features(raw, p["flow_smooth"], p["flow_z_lookback"])
        except Exception as e:  # noqa: BLE001 —— 真实错误原样上报
            errs[tf] = str(e)[:200]
            feats[tf] = tf_features(None, 1, 1)
    return feats, errs


def signal_series(venue: str, symbol: str, st: dict, close_times: pd.Series) -> tuple[pd.Series, dict]:
    """给引擎用：按永续 5m K 线收盘时间对齐的主动量信号序列 + 最新一根的明细。"""
    p = params(st)
    feats, errs = symbol_features(venue, symbol, st)
    t = to_ms(close_times)
    al = align(feats, t)
    score, agree, n = composite(al, p["flow_weights"])
    sig = signals(score, agree, n, p) if len(score) else np.zeros(len(t), int)
    last_t = int(t[-1]) if len(t) else 0
    tfs = []
    for tf in p["flow_tfs"]:
        f = feats[tf]
        f = f[f["close_ms"] <= last_t] if len(f) else f
        r = f.iloc[-1] if len(f) else None
        c = float(al[tf][-1]) if len(t) and np.isfinite(al[tf][-1]) else None
        tfs.append({"tf": tf, "name": TF_CN[tf], "weight": p["flow_weights"][tf], "c": c,
                    "imb": float(r["imb"]) if r is not None and np.isfinite(r["imb"]) else None,
                    "z": float(r["z"]) if r is not None and np.isfinite(r["z"]) else None,
                    "buy": float(r["buy"]) if r is not None else None, "sell": float(r["sell"]) if r is not None else None,
                    "bucket_close_ms": int(r["close_ms"]) if r is not None else None,
                    "error": errs.get(tf, "" if c is not None else ("等待逐笔推送累计（服务启动后约 " + str(p["flow_smooth"] + max(8, p["flow_z_lookback"] // 2) + 1) + " 分钟可用）" if tf == "1m" else "数据不足或已过期"))})
    detail = {"score": float(score[-1]) if len(score) and np.isfinite(score[-1]) else None,
              "agree": float(agree[-1]) if len(agree) else 0.0, "n_tfs": int(n[-1]) if len(n) else 0,
              "signal": int(sig[-1]) if len(sig) else 0, "tfs": tfs, "entry": p["flow_entry"], "exit": p["flow_exit"],
              "min_agree": p["flow_min_agree"], "min_tfs": p["flow_min_tfs"],
              "source": {"okx": "OKX rubik taker-volume-contract", "gate": "Gate contract_stats"}.get(venue, venue) + " + 逐笔成交推送（1m）",
              "history": [{"time": int(t[i] // 1000), "score": float(score[i])} for i in range(max(0, len(t) - 288), len(t)) if np.isfinite(score[i])]}
    return pd.Series(sig, index=close_times.index), detail


# ---------------- 回测（Gate 官方历史） ----------------
_BT_MEMO: dict[tuple, tuple[float, object]] = {}


def _memo(key: tuple, fn):
    """回测数据 10 分钟内存缓存：同一时段反复调参不重复拉官方数据（缓存的就是官方原始返回）。"""
    now = time.time()
    for k in [k for k, (t, _) in _BT_MEMO.items() if now - t > 600]:
        _BT_MEMO.pop(k, None)
    if key not in _BT_MEMO:
        _BT_MEMO[key] = (now, fn())
    return _BT_MEMO[key][1]


def backtest(cfg: dict, days: int = 30) -> dict:
    """Gate 官方 5m 永续 K 线（最多约 34 天）+ Gate contract_stats 各周期主动量。1m 没有公开历史 → 回测不含 1m。

    执行：信号在 5m 收盘时计算，下一根开盘按 taker 费率成交；ATR 止损在 K 线内按最高 / 最低价触发（跳空按开盘价）；
    仓位 = 权益 × min(单币权重, 单笔风险 / 止损距离)，新仓按剩余总敞口等比缩小；止损后同方向锁定，直到信号改变。不计资金费。
    """
    from .backtest import BARS_PER_YEAR
    from .market.gate import GatePublic
    from .risk import size
    from .settings import taker_rate
    from .strategy import indicators

    st, rk = cfg["strategy"], cfg["risk"]
    p = params(st)
    days = max(3, min(34, int(days)))
    fee = taker_rate(cfg, "perp")
    now = int(time.time())
    warm = {tf: TF_MS[tf] // 1000 * (p["flow_z_lookback"] + p["flow_smooth"] + 4) for tf in REST_TFS}
    gp = GatePublic()
    bars = days * 288 + 40
    data, feats, errs = {}, {}, {}
    for sym in cfg["symbols"]:
        try:
            df = _memo(("c", sym, bars, now // 300), lambda: gp.candles(sym, "5m", bars, "perp"))
            if len(df) < 100:
                raise MarketDataError("5m K 线不足")
            ind = indicators(df, 2, 3, st["atr_period"])
            data[sym] = ind
            start = int(df["open_time"].iloc[0].timestamp())
            fs = {}
            for tf in p["flow_tfs"]:
                if tf == "1m":
                    continue
                src = "5m" if tf == "10m" else tf
                a0 = max(now - 179 * 86400, start - warm[src])
                raw = _memo(("f", sym, src, a0 // 300, now // 300), lambda: fetch("gate", sym, src, 1000, a0, now))
                fs[tf] = tf_features(combine_10m(raw) if tf == "10m" else raw, p["flow_smooth"], p["flow_z_lookback"])
            feats[sym] = fs
        except Exception as e:  # noqa: BLE001
            errs[sym] = str(e)[:200]
    if not data:
        raise ValueError(f"Gate 官方数据获取失败：{errs}")
    times = sorted(set().union(*[set(d["close_time"]) for d in data.values()]))
    T = pd.DatetimeIndex(times)
    sig, px = {}, {}
    for sym, d in data.items():
        d = d.set_index("close_time").reindex(T)
        tm = to_ms(T)
        al = align(feats[sym], tm)
        score, agree, n = composite(al, {**p["flow_weights"], "1m": 0.0})
        sig[sym] = signals(score, agree, n, p)
        px[sym] = d
    eq0 = float(rk["starting_equity_usdt"])
    cash = eq0  # 已实现权益
    pos: dict[str, dict] = {}
    lock: dict[str, int] = {}
    trades, curve = [], []
    peak = eq0
    for i in range(1, len(T)):
        t = T[i]
        # 1) 上一根收盘的信号 → 本根开盘执行
        mark = {s: px[s]["open"].iloc[i] for s in px}
        eq_open = cash + sum(q["dir"] * q["qty"] * (mark[s] - q["entry"]) for s, q in pos.items() if np.isfinite(mark[s]))
        for s in list(pos):
            q, want, o = pos[s], int(sig[s][i - 1]), mark[s]
            if want != q["dir"] and np.isfinite(o):
                pnl = q["dir"] * q["qty"] * (o - q["entry"]) - fee * q["qty"] * o
                cash += pnl
                trades.append({**q["rec"], "exit_time": t.isoformat(), "exit_price": o, "exit_reason": "主动量信号反转" if want else "主动量信号消失",
                               "pnl_usdt": pnl - q["fee_in"], "fees_usdt": q["fee_in"] + fee * q["qty"] * o,
                               "return_pct": q["dir"] * (o / q["entry"] - 1) - 2 * fee, "bars_held": i - q["i"], "status": "closed"})
                del pos[s]
        from . import leverage as LV
        lev = LV.params(rk, "perp")
        want_new = {}
        for s in px:
            w = int(sig[s][i - 1])
            if w and s not in pos and lock.get(s) != w and np.isfinite(mark[s]):
                atr = px[s]["atr"].iloc[i - 1]
                if not np.isfinite(atr) or atr <= 0:
                    continue
                z = size(side="long" if w > 0 else "short", equity=eq_open, price=mark[s], atr=float(atr),
                         max_risk=rk["max_risk_per_trade"], max_weight=rk["max_weight_per_name"], atr_mult=st["atr_stop_mult"], lev=lev)
                want_new[s] = (w, z)
            if lock.get(s) is not None and int(sig[s][i - 1]) != lock[s]:
                lock.pop(s, None)
        alloc = LV.allocate({s: z for s, (_, z) in want_new.items()}, equity=eq_open, rk=rk,
                            gross=sum(q["qty"] * mark[s] for s, q in pos.items()),
                            open_margin=sum(q["qty"] * mark[s] / q["lev"] for s, q in pos.items()),
                            open_risk=sum(LV.pos_risk("long" if q["dir"] > 0 else "short", q["qty"], mark[s], q["stop"]) for s, q in pos.items()), fee=fee)
        for s, (w, z) in want_new.items():
            notional = alloc[s]
            if notional < 5:
                continue
            qty = notional / mark[s]
            fin = fee * notional
            cash -= fin
            pos[s] = {"dir": w, "qty": qty, "entry": mark[s], "stop": z.stop_price, "i": i, "fee_in": fin, "lev": z.leverage, "liq": z.liq_price,
                      "rec": {"symbol": s, "market": "perp", "side": "long" if w > 0 else "short", "entry_time": t.isoformat(),
                              "entry_price": mark[s], "qty": qty, "notional_usdt": notional, "stop_price": z.stop_price,
                              "leverage": z.leverage, "liq_price": z.liq_price}}
        # 2) 本根内的止损
        for s in list(pos):
            q, row = pos[s], px[s].iloc[i]
            hit = (q["dir"] > 0 and row["low"] <= q["stop"]) or (q["dir"] < 0 and row["high"] >= q["stop"])
            if hit and np.isfinite(row["open"]):
                fill = min(row["open"], q["stop"]) if q["dir"] > 0 else max(row["open"], q["stop"])
                sd_ = "long" if q["dir"] > 0 else "short"
                liq_hit = bool(q["liq"]) and LV.crossed(sd_, row["open"], q["liq"])
                if liq_hit:  # 逐仓：开盘直接跳过强平价 → 保证金亏光
                    fill = LV.bankrupt_price(sd_, q["entry"], q["lev"])
                pnl = q["dir"] * q["qty"] * (fill - q["entry"]) - fee * q["qty"] * fill
                cash += pnl
                trades.append({**q["rec"], "exit_time": t.isoformat(), "exit_price": fill, "exit_reason": "强平" if liq_hit else "ATR止损",
                               "pnl_usdt": pnl - q["fee_in"], "fees_usdt": q["fee_in"] + fee * q["qty"] * fill,
                               "return_pct": q["dir"] * (fill / q["entry"] - 1) - 2 * fee, "bars_held": i - q["i"], "status": "closed"})
                lock[s] = q["dir"]
                del pos[s]
        close = {s: px[s]["close"].iloc[i] for s in px}
        upnl = sum(q["dir"] * q["qty"] * (close[s] - q["entry"]) for s, q in pos.items() if np.isfinite(close[s]))
        eq = cash + upnl
        peak = max(peak, eq)
        gross = sum(q["qty"] * close[s] for s, q in pos.items() if np.isfinite(close[s]))
        net = sum(q["dir"] * q["qty"] * close[s] for s, q in pos.items() if np.isfinite(close[s]))
        curve.append({"time": t.isoformat(), "equity": eq, "drawdown": eq / peak - 1, "gross_exposure": gross, "net_exposure": net, "positions": len(pos)})
    last_t = T[-1]
    for s, q in pos.items():
        c = px[s]["close"].iloc[-1]
        trades.append({**q["rec"], "exit_time": None, "exit_price": c, "exit_reason": "", "pnl_usdt": q["dir"] * q["qty"] * (c - q["entry"]) - q["fee_in"],
                       "fees_usdt": q["fee_in"], "return_pct": q["dir"] * (c / q["entry"] - 1) - fee, "bars_held": len(T) - 1 - q["i"], "status": "open"})
    ec = pd.DataFrame(curve)
    tr = pd.DataFrame(trades, columns=["symbol", "market", "side", "entry_time", "entry_price", "qty", "notional_usdt", "stop_price", "exit_time",
                                       "exit_price", "exit_reason", "pnl_usdt", "fees_usdt", "return_pct", "bars_held", "status",
                                       "leverage", "liq_price"])
    closed = tr[tr["status"] == "closed"]
    r = ec["equity"].pct_change().dropna()
    bpy = BARS_PER_YEAR["5m"]
    end_eq = float(ec["equity"].iloc[-1]) if len(ec) else eq0
    yrs = len(ec) / bpy
    gpos, gneg = closed.loc[closed.pnl_usdt > 0, "pnl_usdt"].sum(), -closed.loc[closed.pnl_usdt <= 0, "pnl_usdt"].sum()
    btc = "BTCUSDT" if "BTCUSDT" in px else next(iter(px))
    cs, os_ = px[btc]["close"].dropna(), px[btc]["open"].dropna()
    bh = float(cs.iloc[-1] / os_.iloc[0] - 1) if len(cs) and len(os_) else float("nan")
    used = [t for t in p["flow_tfs"] if t != "1m"]
    summary = {
        "rule_id": st.get("rule_id", "taker_flow_mtf_v1"), "kind": "taker_flow", "venue": "gate", "interval": "5m",
        "symbols": " ".join(px), "start_time": T[1].isoformat(), "end_time": last_t.isoformat(), "bars": len(ec),
        "starting_equity_usdt": eq0, "ending_equity_usdt": end_eq, "total_return": end_eq / eq0 - 1,
        "cagr": (end_eq / eq0) ** (1 / yrs) - 1 if yrs > 0 and end_eq > 0 else float("nan"),
        "max_drawdown": float(ec["drawdown"].min()) if len(ec) else 0.0,
        "sharpe": float(r.mean() / r.std() * np.sqrt(bpy)) if len(r) > 2 and r.std() > 0 else float("nan"),
        "closed_trades": int(len(closed)), "open_trades": int((tr["status"] == "open").sum()),
        "win_rate": float((closed.pnl_usdt > 0).mean()) if len(closed) else float("nan"),
        "profit_factor": float(gpos / gneg) if gneg > 0 else float("nan"),
        "avg_bars_held": float(closed.bars_held.mean()) if len(closed) else float("nan"),
        "fees_usdt": float(tr["fees_usdt"].sum()), "stop_exits": int((closed.exit_reason == "ATR止损").sum()), "take_profit_exits": 0,
        "liquidations": int((closed.exit_reason == "强平").sum()),
        "avg_leverage": float(tr["leverage"].mean()) if len(tr) else float("nan"),
        "avg_gross_exposure_pct": float((ec["gross_exposure"] / ec["equity"]).mean()) if len(ec) else 0.0,
        "benchmark": f"{btc} 永续买入持有", "benchmark_return": bh, "exec_market": "perp",
        "signal_rule": f"多周期主动买卖量：{'/'.join(used)}（回测不含 1m：无公开历史）；入场 ±{p['flow_entry']}，离场 {p['flow_exit']}，一致度 ≥ {p['flow_min_agree']}",
        "flow_tfs": " ".join(used), "flow_entry": p["flow_entry"], "flow_exit": p["flow_exit"], "flow_min_agree": p["flow_min_agree"],
        "flow_smooth": p["flow_smooth"], "flow_z_lookback": p["flow_z_lookback"], "days": days,
        "fee_bps": round(fee * 10_000, 4), "spot_taker_bps": round(taker_rate(cfg, "spot") * 10_000, 4), "perp_taker_bps": round(fee * 10_000, 4),
        "fast_ma": "—", "slow_ma": "—", "trend_ma": 0, "atr_stop_mult": st["atr_stop_mult"], "resizes": 0,
        "funding": "未计入", "excluded_symbols": " ".join(errs), "max_risk_per_trade": rk["max_risk_per_trade"],
        "max_weight_per_name": rk["max_weight_per_name"],
    }
    return {"summary": summary, "equity": ec, "trades": tr, "errors": errs,
            "provenance": {"data_source": "gate_public_rest(futures candlesticks 5m + contract_stats)", "source_host": gp.http.last_host or "",
                           "fetched_at": pd.Timestamp.utcnow().isoformat()}}
