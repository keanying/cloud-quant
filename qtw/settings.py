"""非敏感配置，存于 SQLite（data/qtw.sqlite 的 settings 表）。API 密钥不在这里，见 qtw/vault.py。"""
from __future__ import annotations

import copy
import threading
from typing import Any

import json

import yaml

from . import db
from .paths import DATA_DIR, ensure_dirs
from .timeutil import iso, utcnow

LIVE_CONFIRM_PHRASE = "我已了解实盘交易可能亏损全部资金"

# 短线风险组的默认每笔风险 / 全部持仓风险上限（10–100 倍杠杆下按 1 分钟回放选定，见 README「短线 / 长线」）
SHORT_RISK_DEFAULT, SHORT_TOTAL_DEFAULT = 0.005, 0.20

DEFAULTS: dict[str, Any] = {
    "venue": "okx",  # okx | gate —— 行情与（未来的）实盘交易所
    "symbols": ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "ADAUSDT", "DOGEUSDT", "AVAXUSDT"],
    "strategy": {
        "rule_id": "dual_ma_trend_4h_v1",
        # 策略类型：dual_ma = 双均线趋势（主策略）；taker_flow = 多周期合约主动买卖量（只给附加机器人用，见 qtw/flow.py）
        "kind": "dual_ma",
        "interval": "4h",
        # 2026-12-05：执行市场。perp = 多空都在 USDT 永续（1 倍保证金，信号只看永续 K 线，纸面按官方资金费率记资金费）；
        # split = 旧版「多=现货、空=永续」，信号 = combine(现货, 永续)。旧版现货持仓在切换后仍按原市场离场。
        "exec_market": "perp",
        # BTC 熊市过滤用的 K 线周期（空 = 与 interval 相同）。短周期机器人用 4h 才能沿用 SMA1200≈日线 SMA200 的口径
        "btc_regime_interval": "",
        # 2026-11-10 12:30：由 20/60 改为 50/150。官方 Gate / OKX 4h 长历史（4500 根，2024-10 起）上，
        # 20/60 在调参窗口之前（2024-12-31 ~ 2026-03-05）亏 −41%（回撤 −47.6%）；40~60 / 120~200 慢均线是一片平台，
        # 50/150 两段都为正：Gate +27.0% / +21.9%、OKX +30.3% / +25.0%，整段回撤约 −28%，压力费率同向
        # （output/research_gate_long_history_param_revalidation.csv、research_gate_long_history_slow_ma_plateau.csv）
        "fast_ma": 50,
        "slow_ma": 150,
        "atr_period": 14,
        "atr_stop_mult": 2.0,
        "confirm_bars": 2,  # 2026-11-10：OKX+Gate 各 3 段滚动样本外均优于 1
        # 2026-11-10：仅入场的趋势过滤（多需收盘>SMA100，空需收盘<SMA100；不强制平仓）。
        # 6 段不重叠窗口：前 3 段选出 100，后 3 段（未参与选择）在 OKX/Gate、4/14bps 下均优于不过滤。0=关闭
        "trend_ma": 100,
        # 2026-11-10：空头熔断。影子「只做空」账本最近 N 根已平仓合计亏损时暂停新开空单（因果，不平已有仓）。
        # 6/12 段不重叠窗口：前半段从 {60,120,240} 选出 60，后半段（未参与选择）在 OKX/Gate、4/14bps 下均明显优于不熔断。0=关闭
        # 2026-11-10 12:30：随 50/150 改为 0（关闭）。长历史上 50/150 + 熔断 60 调参前段只有 +7.8%（不熔断 +27.0%），
        # 2025Q1 熔断拦掉了盈利空单。仍可手动设为 10–500 开启
        "short_breaker_bars": 0,
        # 2026-11-10 12:45：BTC 熊市体制过滤（仅入场）。BTC 现货 4h 收盘 < SMA_N（上一根已收盘）时不新开多单，不平已有仓、空单不受影响。
        # 1200 根 4h ≈ 日线 SMA200。Gate / OKX 官方 4500 根长历史、50/150 基线：调参前段（未见）Gate +27.0%→+42.2%、OKX +30.3%→+45.6%，
        # 2026-03 后 +21.9%→+56.7% / +25.0%→+57.9%；N = 300–1500 全部两段都优于不过滤，压力费率（现货 20 / 永续 15.1 bps）同向；
        # 滚动选 N（回看 90/180/365 天、测下 30 天）12 组全部优于不过滤。最大回撤不变（约 −28%）。0=关闭
        # （output/research_long_history_regime_filter_and_knobs_50_150.csv、research_long_history_btc_regime_fee_stress.csv、
        #   research_long_history_btc_regime_walkforward.csv）
        "btc_regime_ma": 1200,
        # 2026-11-11：可选震荡指数入场闸门（默认关闭）。上一根 CHOP_n > chop_max 时不新开 / 反手开仓，离场、止损、调仓不变。
        # 严格月度 walk-forward（候选 off + n{42,56,70}×T{48,50,52}，回看 3/6/12 个月按 Calmar/Sharpe 选）：Gate/OKX、真实与压力费率
        # 24 组全部 ≥ 固定关闭、回撤低 0.5–5 个百分点，但收益主要来自 2026-03 之前，n42 固定参数整段明显差于关闭（参数敏感），
        # 未达到改默认的标准（output/research_choppiness_entry_gate_monthly_walkforward.csv）。0=关闭；建议试用 chop_n 56 / chop_max 50
        "chop_n": 0,
        "chop_max": 50.0,
        # 2026-11-10：可选浮盈加仓（默认关闭）。前一根收盘浮盈 ≥ pyramid_r × R 时加仓一次，规模 pyramid_frac × 原名义，止损不动。
        # 12 组邻域整段全优于基线，但前推后 6 段只高约 0.5 个百分点，未达到改默认的标准。0=关闭（仅回测生效）
        "pyramid_r": 0.0,
        "pyramid_frac": 0.5,
        # 2026-11-10：可选固定止盈（默认关闭）。目标价 = 入场价 ± tp_r × R（R = 初始止损距离 = atr_stop_mult × ATR），触及全部平仓。
        # tp_reentry = False：止盈后像止损一样锁定，信号改变前不再开同向仓；True：下一根若信号仍在则按新 ATR 重新开仓。0=关闭
        "tp_r": 0.0,
        "tp_reentry": False,
        # 2026-12-11：极端行情风控（qtw/shield.py、qtw/ratr.py）。breakers = 四级熔断（插针 / 盘口 / 连亏 / 数据异常时不开新仓，
        # 从不拦平仓）；dyn_size = 动态仓位（大周期方向 × 宏观波动 ρ_macro × 当日回撤 × 反手折扣，只作用在单笔风险，单币 20% 不变）；
        # trailing = 四阶梯移动止损（0.7R 保本、1.2R 起按 5m R-ATR 追、2.5R 起按 1m R-ATR 锁）；stop_mode = bar（本周期 ATR 止损）
        # / micro（1m/5m/15m 实时 ATR 毫米级止损，止损很近、只适合短周期）。后三项没有长历史回测，默认关闭
        "breakers": True,
        "dyn_size": False,
        "trailing": False,
        "stop_mode": "bar",
        # 2026-11-11：持仓调仓（每根新收盘 K 线一次）。目标名义 = min(权益×单笔风险/现有止损距离%, 权益×单币权重)，
        # 再按总敞口等比缩放；|当前−目标|/目标 > rebalance_band 才调，先减后加，止损不变（见 qtw/rebalance.py）。
        # 真实费率（现货 10 / 永续 5.1 bps）：前 6 段选出 0.1，后 6 段（未参与选择）OKX +33.6% vs 基线 +29.4%，
        # Gate +33.2% vs +29.3%；费率 ×2 仍更好；0.1/0.25/0.5 三档全优（平台而非尖峰）。0 = 关闭
        "rebalance_band": 0.1,
        # 2026-11-10 13:05 改为默认 30%/180，并已接入模拟/实盘引擎（qtw/engine.vol_scaled_cfg：账本按 4h 分桶的收盘权益，
        # 不足 181 根即约 30 天时 k=1 不缩放）。严格月度 walk-forward（候选 0/25/30/35%，训练 3/6/12 月 × Calmar/夏普，两所 × 真实/压力费率
        # 共 24 组）：月度切换不优于固定选择；固定 30% 相对 0% 在全部 24 组样本外窗口回撤都更小（约 −2~−5 点）、夏普都更高，收益真实费率 −9~+4 点、压力费率 −16~−2 点（用收益换回撤）
        # （output/research_port_vol_target_monthly_walkforward.csv）。原 13:00 结论：组合波动率目标。最近 port_vol_lookback 根 4h 权益收益的年化波动 σ，
        # 单笔风险与单币权重上限 × min(1, 目标/σ)。Gate / OKX 4500 根长历史、新基线：目标 25–40% × 回看 90/180/360 共 12 组最大回撤全部
        # 从 −28.3% 降到 −20%~−26%、日夏普 1.25→1.3–1.5；30%/180：Gate 调参前 +42.2%→+54.7%、之后 +56.7%→+55.4%，回撤 −23.5%。
        # （output/research_long_history_drawdown_equity_vol_throttle.csv、research_long_history_port_vol_target_robustness.csv）0=关闭
        "port_vol_target": 0.30,
        "port_vol_lookback": 180,
        # 2026-11-10 14:10 新默认：单币波动率封顶。σ_s = 最近 name_vol_lookback 根 4h 对数收益年化标准差（多头用现货、空头用永续），
        # 单笔风险与单币权重上限再 × min(1, name_vol_target/σ_s)（叠加在组合波动率系数之上，只缩不放）。默认风险 5% 在 2×ATR 下几乎总被
        # 单币 20% 截住，原本接近等名义；封顶只压极高波动的币。Gate / OKX 4500 根：abs 0.6–0.7 × L 60–360 是平台，回撤 −23.5%→−19~−21%，
        # 夏普 1.47→1.55–1.68；严格月度 walk-forward（候选 关闭 / 0.6 / 0.7 × L120 / 180，训练 3/6/12 月 × Calmar/夏普，两所 × 真实/压力费率
        # 共 24 组）：固定 0.6/120 相对关闭在全部 12 个样本外窗口回撤都更小、夏普都更高，收益 11/12 更高，2026-03 后段也略高
        # （output/research_inverse_vol_sizing.csv、_abs_nbhd.csv、_monthly_walkforward.csv）。0 = 关闭
        "name_vol_target": 0.60,
        "name_vol_lookback": 120,
        "rebalance_mode": "stop",  # stop：按现有止损距离定目标；atr：再取与最新 ATR 止损距离的较大者（更保守）
        "lookback_bars": 200,
    },
    "risk": {
        "starting_equity_usdt": 1000.0,
        "max_risk_per_trade": 0.05,
        "max_weight_per_name": 0.20,
        "max_gross_exposure": 1.0,  # 总敞口 ≤ 1 倍权益（永续开杠杆时按保证金算：保证金合计 ≤ 1 倍权益）
        # 2026-12-12 按用户要求：永续逐仓杠杆 10–100 倍，按止损距离动态选，强平距离 ≥ liq_buffer × 止损距离
        # （下限杠杆放不下时收紧止损）。单笔风险仍 ≤ 5%；所有持仓按止损算的风险合计 ≤ max_total_risk。
        # leverage_max = 1 → 回到旧的 1 倍规则。公式见 qtw/leverage.py
        "leverage_min": 10,
        "leverage_max": 100,
        "max_total_risk": 0.20,
        "liq_buffer": 2.0,
        "mmr": 0.005,
        "allow_spot_long": True,
        "allow_perp_short": True,
    },
    # 2026-12-12：短线 / 长线分组。顶层 risk = 长线（主策略 4h）；短线机器人（horizon = "short"，默认按周期：
    # 4h / 1d = 长线，其余 = 短线）在 bot_cfg 里先套用这一组，再套机器人自己的 risk 覆盖。键只能是下面四个
    "short_risk": {"leverage_min": 10, "leverage_max": 100, "max_risk_per_trade": SHORT_RISK_DEFAULT, "max_total_risk": SHORT_TOTAL_DEFAULT},
    # 手续费（bps，1 bp = 0.01%）。2026-11-10 按 kean 实际账户费率：现货 maker 0.08% / taker 0.10%，
    # 永续 maker 0.02% / taker 0.051%。策略在下一根开盘以市价成交，按 taker 计费、每条市价腿各收一次。
    # taker_bps 为旧版单一费率字段（仅在缺少分市场费率时回退使用）。
    "fees": {"spot_taker_bps": 10.0, "spot_maker_bps": 8.0, "perp_taker_bps": 5.1, "perp_maker_bps": 2.0, "taker_bps": 4.0},
    "worker": {"enabled": True, "interval_sec": 60},
    # 2026-12-05：实时执行。tick_stops = 每个 WS 推送价一到就检查 ATR 止损 / 止盈（不再最多等 15 秒轮询）；
    # funding = 纸面永续持仓按交易所官方资金费率历史记资金费（多头在正费率时付、空头收）
    "realtime": {"tick_stops": True, "funding": True},
    # 2026-12-05：自动调参（qtw/tune.py，走步验证）。每 every_hours 小时在当前参数附近试一小组候选，
    # 只有训练段最好的一组在检验段（没参与挑选的最近 30%）也更好时才换。风控上限不参与调整。默认关闭
    "autotune": {"bots": {"main": False, "fast": False, "flow": False}, "every_hours": 24},
    # 2026-12-05：附加机器人（各自独立的纸面账本 data/bot_<id>.sqlite，与主策略不共用资金）。
    # 只在纸面运行（永不发实盘单）；参数没有经过长历史回测验证，默认关闭。strategy / risk 覆盖主配置的同名字段
    "bots": {
        "fast": {
            "name": "短周期 1h 双均线",
            "enabled": False,
            "horizon": "short",
            "strategy": {"rule_id": "dual_ma_trend_1h_fast", "interval": "1h", "fast_ma": 50, "slow_ma": 150, "trend_ma": 100,
                         "btc_regime_ma": 1200, "btc_regime_interval": "4h",
                         "port_vol_lookback": 720, "name_vol_lookback": 480, "lookback_bars": 200},
            "risk": {"starting_equity_usdt": 1000.0},
        },
        # 2026-12-05：多周期合约主动买卖量。1m/5m/10m/15m/30m/1h/4h/1d 的永续主动买 / 卖量不平衡 z 分数加权成综合分，
        # 5m 收盘决策、多空都走 USDT 永续、ATR 止损。未经长历史样本外验证，默认关闭、只跑纸面（公式见 qtw/flow.py）
        "flow": {
            "name": "多周期主动买卖量",
            "enabled": False,
            "horizon": "short",
            "strategy": {"rule_id": "taker_flow_mtf_v1", "kind": "taker_flow", "interval": "5m", "fast_ma": 2, "slow_ma": 3,
                         "trend_ma": 0, "btc_regime_ma": 0, "confirm_bars": 1, "atr_stop_mult": 4.0, "rebalance_band": 0,
                         "port_vol_target": 0, "name_vol_target": 0, "chop_n": 0, "tp_r": 0, "lookback_bars": 120,
                         "flow_tfs": ["1m", "5m", "10m", "15m", "30m", "1h", "4h", "1d"],
                         "flow_weights": {"1m": 1, "5m": 1, "10m": 1, "15m": 1, "30m": 1, "1h": 1, "4h": 1, "1d": 1},
                         "flow_smooth": 12, "flow_z_lookback": 48, "flow_entry": 0.65, "flow_exit": 0.0,
                         "flow_min_agree": 0.75, "flow_min_tfs": 4},
            "risk": {"starting_equity_usdt": 1000.0},
        },
    },  # 7×24 纸面自动交易（服务运行即运行；紧急停止会关闭）
    "live": {
        "mode": "paper",  # paper | live
        "live_enabled": False,
        "confirm_phrase": "",
        "okx_demo": True,  # OKX 模拟盘 (x-simulated-trading: 1)
        "gate_testnet": True,
        # 2026-12-11：实盘开仓用限价 IOC 代替市价，价格帽 BTC/ETH 0.05%、其他 0.10%（成交不了就不开，绝不追价）。
        # 平仓 / 止损仍用市价，保证能出场。默认关闭
        "ioc_open": False,
        # 2026-12-11：实盘平仓 / 止损用三波限价 IOC（0.12% → 0.25% → 0.50%，间隔 0.5 秒），剩余部分市价只减仓；
        # native_stops = 开仓后在交易所挂两张标记价触发的只减仓止损（1.25 × 止损距离限价、1.8 × 市价），本机断线时兜底。
        # 两项都没有在交易所真实环境验证过（只有离线测试），默认关闭
        "ioc_close": False,
        "native_stops": False,
    },
}

HORIZON_KEYS = ("leverage_min", "leverage_max", "max_risk_per_trade", "max_total_risk")
HORIZON_CN = {"long": "长线", "short": "短线"}

_LOCK = threading.RLock()
PATH = DATA_DIR / "settings.yaml"


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def _read_db() -> dict | None:
    r = db.query("SELECT value FROM settings WHERE key='config'")
    return json.loads(r[0]["value"]) if r else None


def _write_db(s: dict) -> None:
    db.execute("INSERT INTO settings(key,value,updated_at) VALUES('config',?,?) "
               "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
               (db.dumps(s), iso(utcnow())))


def load() -> dict:
    with _LOCK:
        ensure_dirs()
        data = _read_db()
        if data is None:
            data = {}
            if PATH.exists():  # 旧版 YAML → SQLite 一次性迁移
                data = yaml.safe_load(PATH.read_text(encoding="utf-8")) or {}
                _write_db(_merge(DEFAULTS, data))
                PATH.rename(PATH.with_suffix(".yaml.migrated"))
        return _merge(DEFAULTS, data)


def taker_rate(cfg: dict, market: str) -> float:
    """某市场（spot / perp）的 taker 费率（小数）。缺少分市场字段时回退到旧版 taker_bps。"""
    fees = cfg.get("fees") or {}
    v = fees.get(f"{market}_taker_bps")
    if v is None:
        v = fees.get("taker_bps", 0.0)
    return float(v) / 10_000


def validate(s: dict) -> dict:
    st, rk = s["strategy"], s["risk"]
    for k in ("spot_taker_bps", "spot_maker_bps", "perp_taker_bps", "perp_maker_bps", "taker_bps"):
        if k in s["fees"]:
            s["fees"][k] = float(s["fees"][k])
            if not 0 <= s["fees"][k] <= 100:
                raise ValueError("手续费需在 0–100 bps 之间")
    if st["interval"] not in ("5m", "15m", "1h", "4h", "1d"):
        raise ValueError("K 线周期只支持 5m / 15m / 1h / 4h / 1d")
    st["kind"] = str(st.get("kind", "dual_ma") or "dual_ma")
    if st["kind"] not in ("dual_ma", "taker_flow"):
        raise ValueError("策略类型只能是 dual_ma（双均线）或 taker_flow（多周期主动买卖量）")
    if st["kind"] == "dual_ma" and st["interval"] == "5m":
        raise ValueError("双均线策略不支持 5m 周期（只有主动买卖量策略用 5m 决策）")
    _validate_flow(st)
    st["exec_market"] = str(st.get("exec_market", "perp") or "perp")
    if st["exec_market"] not in ("perp", "split"):
        raise ValueError("执行市场只能是 perp（多空都走永续）或 split（多=现货、空=永续）")
    st["btc_regime_interval"] = str(st.get("btc_regime_interval", "") or "")
    if st["btc_regime_interval"] not in ("", "15m", "1h", "4h", "1d"):
        raise ValueError("BTC 熊市过滤周期只支持 空 / 15m / 1h / 4h / 1d")
    st["fast_ma"], st["slow_ma"], st["atr_period"] = int(st["fast_ma"]), int(st["slow_ma"]), int(st["atr_period"])
    if not (2 <= st["fast_ma"] < st["slow_ma"] <= 400):
        raise ValueError("需要 2 ≤ 快线 < 慢线 ≤ 400")
    st["atr_stop_mult"] = float(st["atr_stop_mult"])
    if not 0.5 <= st["atr_stop_mult"] <= 10:
        raise ValueError("ATR 止损倍数需在 0.5–10 之间")
    st["confirm_bars"] = int(st.get("confirm_bars", 1))
    if not 1 <= st["confirm_bars"] <= 5:
        raise ValueError("信号确认根数需在 1–5 之间")
    st["trend_ma"] = int(st.get("trend_ma", 0) or 0)
    if st["trend_ma"] and not 20 <= st["trend_ma"] <= 400:
        raise ValueError("趋势过滤 SMA 需为 0（关闭）或 20–400")
    st["short_breaker_bars"] = int(st.get("short_breaker_bars", 0) or 0)
    if st["short_breaker_bars"] and not 10 <= st["short_breaker_bars"] <= 500:
        raise ValueError("空头熔断回看根数需为 0（关闭）或 10–500")
    st["btc_regime_ma"] = int(st.get("btc_regime_ma", 0) or 0)
    if st["btc_regime_ma"] and not 50 <= st["btc_regime_ma"] <= 2000:
        raise ValueError("BTC 熊市过滤 SMA 需为 0（关闭）或 50–2000")
    st["chop_n"] = int(st.get("chop_n", 0) or 0)
    if st["chop_n"] and not 5 <= st["chop_n"] <= 300:
        raise ValueError("震荡指数周期需为 0（关闭）或 5–300")
    st["chop_max"] = float(st.get("chop_max", 50) or 50)
    if not 20 <= st["chop_max"] <= 100:
        raise ValueError("震荡指数阈值需在 20–100 之间")
    st["pyramid_r"] = float(st.get("pyramid_r", 0) or 0)
    st["pyramid_frac"] = float(st.get("pyramid_frac", 0.5) or 0)
    if st["pyramid_r"] and not 0.5 <= st["pyramid_r"] <= 5:
        raise ValueError("浮盈加仓触发倍数需为 0（关闭）或 0.5–5 R")
    if not 0 <= st["pyramid_frac"] <= 1:
        raise ValueError("加仓比例需在 0–1 之间")
    st["tp_r"] = float(st.get("tp_r", 0) or 0)
    if st["tp_r"] and not 0.5 <= st["tp_r"] <= 20:
        raise ValueError("止盈倍数需为 0（关闭）或 0.5–20 R")
    st["tp_reentry"] = bool(st.get("tp_reentry", False))
    for k_, d_ in (("breakers", True), ("dyn_size", False), ("trailing", False)):
        st[k_] = bool(st.get(k_, d_))
    st["stop_mode"] = str(st.get("stop_mode") or "bar")
    if st["stop_mode"] not in ("bar", "micro"):
        raise ValueError("止损模式只能是 bar（本周期 ATR）或 micro（实时毫米级）")
    st["rebalance_band"] = float(st.get("rebalance_band", 0) or 0)
    if st["rebalance_band"] and not 0.05 <= st["rebalance_band"] <= 2:
        raise ValueError("调仓阈值需为 0（关闭）或 0.05–2（即 5%–200%）")
    st["port_vol_target"] = float(st.get("port_vol_target", 0) or 0)
    if st["port_vol_target"] and not 0.05 <= st["port_vol_target"] <= 2:
        raise ValueError("组合波动率目标需为 0（关闭）或 0.05–2（年化 5%–200%）")
    st["port_vol_lookback"] = int(st.get("port_vol_lookback", 180) or 180)
    if not 30 <= st["port_vol_lookback"] <= 1000:
        raise ValueError("组合波动率回看根数需在 30–1000 之间")
    st["name_vol_target"] = float(st.get("name_vol_target", 0) or 0)
    if st["name_vol_target"] and not 0.1 <= st["name_vol_target"] <= 5:
        raise ValueError("单币波动率封顶需为 0（关闭）或 0.1–5（年化 10%–500%）")
    st["name_vol_lookback"] = int(st.get("name_vol_lookback", 120) or 120)
    if not 20 <= st["name_vol_lookback"] <= 1000:
        raise ValueError("单币波动率回看根数需在 20–1000 之间")
    st["rebalance_mode"] = str(st.get("rebalance_mode", "stop") or "stop")
    if st["rebalance_mode"] not in ("stop", "atr"):
        raise ValueError("调仓模式只能是 stop 或 atr")
    rk["max_risk_per_trade"] = float(rk["max_risk_per_trade"])
    rk["max_weight_per_name"] = float(rk["max_weight_per_name"])
    if not 0 < rk["max_risk_per_trade"] <= 0.05:
        raise ValueError("单笔风险上限不能超过 5%（已约定规则）")
    if not 0 < rk["max_weight_per_name"] <= 0.20:
        raise ValueError("单币权重上限不能超过 20%（已约定规则）")
    rk.pop("perp_leverage", None)  # 旧字段（固定 1 倍）已由 leverage_min / leverage_max 取代
    if float(rk["max_gross_exposure"]) > 1.0:
        raise ValueError("总敞口（开杠杆时为保证金合计）不能超过 1 倍权益")
    rk["leverage_min"], rk["leverage_max"] = int(rk.get("leverage_min", 1) or 1), int(rk.get("leverage_max", 1) or 1)
    if rk["leverage_max"] <= 1:
        rk["leverage_min"] = 1  # 上限 1 = 关闭杠杆，回到 1 倍规则
    if not 1 <= rk["leverage_min"] <= rk["leverage_max"] <= 125:
        raise ValueError("杠杆需满足 1 ≤ 下限 ≤ 上限 ≤ 125")
    rk["max_total_risk"] = float(rk.get("max_total_risk", 0.2))
    if not 0.05 <= rk["max_total_risk"] <= 0.40:
        raise ValueError("全部持仓风险合计上限需在 5%–40% 之间")
    rk["liq_buffer"], rk["mmr"] = float(rk.get("liq_buffer", 2.0)), float(rk.get("mmr", 0.005))
    if not 1.25 <= rk["liq_buffer"] <= 5 or not 0.001 <= rk["mmr"] <= 0.05:
        raise ValueError("强平缓冲需在 1.25–5 倍、维持保证金率需在 0.1%–5% 之间")
    if s["venue"] not in ("okx", "gate"):
        raise ValueError("交易所只能是 okx 或 gate")
    syms = [x.strip().upper().replace("/", "").replace("-", "") for x in s["symbols"] if x.strip()]
    syms = [x if x.endswith("USDT") else x + "USDT" for x in syms]
    if not 1 <= len(syms) <= 30:
        raise ValueError("标的数量需在 1–30 之间")
    s["symbols"] = list(dict.fromkeys(syms))
    for k_ in ("ioc_open", "ioc_close", "native_stops"):
        s["live"][k_] = bool(s["live"].get(k_, False))
    if s["live"]["mode"] not in ("paper", "live"):
        raise ValueError("模式只能是 paper 或 live")
    s["worker"]["interval_sec"] = max(60, int(s["worker"]["interval_sec"]))
    rt = s.setdefault("realtime", {})
    rt["tick_stops"], rt["funding"] = bool(rt.get("tick_stops", True)), bool(rt.get("funding", True))
    at = s.setdefault("autotune", {})
    at["bots"] = {str(k): bool(v) for k, v in (at.get("bots") or {}).items()}
    at["every_hours"] = int(min(168, max(6, float(at.get("every_hours", 24)))))
    sr = s.get("short_risk")
    if sr:  # 短线风险组：只允许四个键，取值套用与顶层 risk 相同的校验
        bad = [k for k in sr if k not in HORIZON_KEYS]
        if bad:
            raise ValueError(f"短线风险设置只能包含 {' / '.join(HORIZON_KEYS)}，多了：{bad}")
        tmp = copy.deepcopy({k: v for k, v in s.items() if k not in ("bots", "short_risk")})
        tmp["risk"] = _merge(tmp["risk"], sr)
        try:
            validate(tmp)
        except ValueError as e:
            raise ValueError(f"短线：{e}") from None
        s["short_risk"] = {k: tmp["risk"][k] for k in sr}
    bots = s.get("bots") or {}
    if not isinstance(bots, dict):
        raise ValueError("bots 必须是 {id: 配置}")
    for bid, b in bots.items():
        if not str(bid).isidentifier() or bid == "main" or len(str(bid)) > 24:
            raise ValueError(f"机器人 id 无效：{bid}（字母数字下划线，且不能叫 main）")
        b["enabled"] = bool(b.get("enabled", False))
        if b.get("horizon") not in (None, "", "long", "short"):
            raise ValueError(f"机器人 {bid}：horizon 只能是 long（长线）或 short（短线）")
        validate_bot(s, bid)  # 合并后的有效配置也必须通过同一套风控校验
    return s


def _validate_flow(st: dict) -> None:
    if st.get("kind") != "taker_flow":
        return
    from . import flow
    flow.validate(st)
    if st["interval"] != "5m":
        raise ValueError("主动买卖量策略固定用 5m 收盘决策")


def horizon_of(s: dict, bot: str | None) -> str:
    """长线 / 短线：主策略固定长线；附加机器人看 horizon 字段，没写就按周期（4h / 1d = 长线，其余 = 短线）。"""
    if not bot or bot == "main":
        return "long"
    b = (s.get("bots") or {}).get(bot) or {}
    h = b.get("horizon")
    if h in HORIZON_CN:
        return h
    iv = ((b.get("strategy") or {}).get("interval")) or (s.get("strategy") or {}).get("interval", "4h")
    return "long" if iv in ("4h", "1d") else "short"


def bot_cfg(s: dict, bot: str | None) -> dict:
    """某个机器人的有效配置：主配置 +（短线机器人）短线风险组 + 该机器人的 strategy / risk 覆盖，带 _bot / _horizon 标记。
    main / 空 = 主策略（长线，直接用顶层 risk）。"""
    if not bot or bot == "main":
        return {**s, "_bot": "main", "_horizon": "long"}
    b = (s.get("bots") or {}).get(bot)
    if b is None:
        raise KeyError(f"没有这个机器人：{bot}")
    hz = horizon_of(s, bot)
    out = copy.deepcopy({k: v for k, v in s.items() if k != "bots"})
    out["strategy"] = _merge(out["strategy"], b.get("strategy") or {})
    if hz == "short":
        out["risk"] = _merge(out["risk"], {k: v for k, v in (s.get("short_risk") or {}).items() if k in HORIZON_KEYS})
    out["risk"] = _merge(out["risk"], b.get("risk") or {})
    out["_bot"], out["_bot_name"], out["_horizon"] = bot, b.get("name") or bot, hz
    return out


def validate_bot(s: dict, bot: str) -> None:
    c = bot_cfg(s, bot)
    c.pop("_bot", None)
    c.pop("_bot_name", None)
    c["bots"] = {}
    try:
        validate(c)
    except ValueError as e:
        raise ValueError(f"机器人 {bot}：{e}") from None
    b = s["bots"][bot]
    b["strategy"] = {k: c["strategy"][k] for k in (b.get("strategy") or {})}
    b["risk"] = {k: c["risk"][k] for k in (b.get("risk") or {})}


def bot_ids(s: dict, enabled_only: bool = True) -> list[str]:
    """主策略 + 附加机器人 id（main 永远在第一位）。"""
    return ["main"] + [k for k, v in (s.get("bots") or {}).items() if v.get("enabled") or not enabled_only]


def save(s: dict) -> dict:
    with _LOCK:
        s = validate(_merge(DEFAULTS, s))
        _write_db(s)
        return s


def update(patch: dict) -> dict:
    with _LOCK:
        return save(_merge(load(), patch))


def live_armed(s: dict) -> bool:
    lv = s["live"]
    return lv["mode"] == "live" and bool(lv["live_enabled"]) and lv.get("confirm_phrase") == LIVE_CONFIRM_PHRASE
