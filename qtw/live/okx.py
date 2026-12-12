"""OKX v5 私有 REST 签名与下单。

签名: base64(HMAC_SHA256(secret, timestamp + METHOD + requestPath + body))
模拟盘: 请求头 x-simulated-trading: 1
只有 send=True 且 guard.require 通过时才会真正发出请求。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
from datetime import datetime, timezone

import requests

BASE = "https://www.okx.com"


def _ts() -> str:
    now = datetime.now(timezone.utc)
    return now.strftime("%Y-%m-%dT%H:%M:%S.") + f"{now.microsecond // 1000:03d}Z"


def sign(secret: str, ts: str, method: str, path: str, body: str) -> str:
    mac = hmac.new(secret.encode(), f"{ts}{method.upper()}{path}{body}".encode(), hashlib.sha256)
    return base64.b64encode(mac.digest()).decode()


def build(keys: dict, method: str, path: str, payload: dict | None = None, demo: bool = True, ts: str | None = None) -> dict:
    body = json.dumps(payload, separators=(",", ":")) if payload else ""
    ts = ts or _ts()
    headers = {
        "OK-ACCESS-KEY": keys["api_key"],
        "OK-ACCESS-SIGN": sign(keys["secret"], ts, method, path, body),
        "OK-ACCESS-TIMESTAMP": ts,
        "OK-ACCESS-PASSPHRASE": keys["passphrase"],
        "Content-Type": "application/json",
    }
    if demo:
        headers["x-simulated-trading"] = "1"
    return {"method": method, "url": BASE + path, "headers": headers, "body": body}


def redacted(req: dict) -> dict:
    """给界面/日志看的版本：不含任何密钥或签名。"""
    return {"method": req["method"], "url": req["url"], "body": req["body"],
            "headers": {k: ("***" if k.startswith("OK-ACCESS") and k != "OK-ACCESS-TIMESTAMP" else v)
                        for k, v in req["headers"].items()}}


def _send(req: dict) -> dict:
    r = requests.request(req["method"], req["url"], headers=req["headers"], data=req["body"] or None, timeout=15)
    try:
        j = r.json()
    except ValueError:
        j = {"code": str(r.status_code), "msg": r.text[:200]}
    if r.status_code != 200 or str(j.get("code")) != "0":
        raise RuntimeError(f"OKX 拒绝: HTTP {r.status_code} code={j.get('code')} msg={j.get('msg')} data={j.get('data')}")
    return j


def order_payload(symbol: str, market: str, action: str, qty: float, price: float, spec: dict | None = None) -> dict:
    """现货：open_long(买) / close_long(卖)。永续：open_long(买) / close_long(卖, reduceOnly) /
    open_short(卖) / close_short(买, reduceOnly)。"""
    base = symbol[:-4]
    if market == "spot":
        if action == "open_long":
            return {"instId": f"{base}-USDT", "tdMode": "cash", "side": "buy", "ordType": "market",
                    "tgtCcy": "quote_ccy", "sz": f"{qty * price:.4f}"}
        return {"instId": f"{base}-USDT", "tdMode": "cash", "side": "sell", "ordType": "market",
                "tgtCcy": "base_ccy", "sz": f"{qty:.8f}".rstrip("0").rstrip(".")}
    spec = spec or {"ct_val": 1, "lot_sz": 1}
    lots = math.floor(qty / spec["ct_val"] / spec["lot_sz"]) * spec["lot_sz"]
    # 永续（单向持仓 net 模式）：开多=买、平多=卖(reduceOnly)、开空=卖、平空=买(reduceOnly)
    p = {"instId": f"{base}-USDT-SWAP", "tdMode": "isolated", "ordType": "market",
         "side": "sell" if action in ("open_short", "close_long") else "buy", "sz": f"{lots:g}"}
    if action in ("close_short", "close_long"):
        p["reduceOnly"] = True
    px = ioc_price(p["side"], price, spec)
    if px and action in ("open_long", "open_short"):
        p["ordType"], p["px"] = "ioc", px  # 限价 IOC：价格帽以内能成交多少算多少，剩下的撤掉
    return p


def ioc_price(side: str, price: float, spec: dict | None) -> str | None:
    """开仓滑点帽：买 = 参考价 × (1 + cap) 向下取整到最小价位，卖 = × (1 − cap) 向上取整（取整只会更保守）。"""
    cap, tick = (spec or {}).get("ioc_cap"), (spec or {}).get("tick_sz")
    if not cap or not tick or not price or price <= 0:
        return None
    raw = price * (1 + cap) if side == "buy" else price * (1 - cap)
    n = math.floor(raw / tick + 1e-9) if side == "buy" else math.ceil(raw / tick - 1e-9)
    dec = max(0, -int(math.floor(math.log10(tick)))) if tick < 1 else 0
    return f"{n * tick:.{dec}f}"


def lever_str(spec: dict | None) -> str:
    """逐仓杠杆（engine 按止损距离选好放在 spec["lever"]；没有则 1 倍）。"""
    return str(int(max(1, min(125, float((spec or {}).get("lever") or 1)))))


class OkxTrader:
    def __init__(self, keys: dict, demo: bool = True):
        self.keys, self.demo = keys, demo

    def preview_order(self, symbol, market, action, qty, price, spec=None) -> dict:
        return redacted(build(self.keys, "POST", "/api/v5/trade/order",
                              order_payload(symbol, market, action, qty, price, spec), self.demo))

    def place_order(self, cfg: dict, symbol, market, action, qty, price, spec=None) -> dict:
        from .guard import require
        require(cfg, "okx")
        if market == "perp" and action in ("open_short", "open_long"):
            _send(build(self.keys, "POST", "/api/v5/account/set-leverage",
                        {"instId": f"{symbol[:-4]}-USDT-SWAP", "lever": lever_str(spec), "mgnMode": "isolated"}, self.demo))
        return _send(build(self.keys, "POST", "/api/v5/trade/order",
                           order_payload(symbol, market, action, qty, price, spec), self.demo))

    def order_info(self, inst: str, ord_id: str) -> dict:
        res = _send(build(self.keys, "GET", f"/api/v5/trade/order?instId={inst}&ordId={ord_id}", None, self.demo))
        return (res.get("data") or [{}])[0]

    def fill_price(self, res: dict, symbol: str, market: str) -> float | None:
        oid = ((res or {}).get("data") or [{}])[0].get("ordId")
        if not oid:
            return None
        inst = f"{symbol[:-4]}-USDT" + ("-SWAP" if market == "perp" else "")
        px = self.order_info(inst, oid).get("avgPx")
        return float(px) if px not in (None, "", "0") else None

    def close_tiered(self, cfg: dict, symbol: str, action: str, qty: float, price: float, spec: dict, sleep=None) -> dict:
        """紧急平仓：三波限价 IOC（0.12% → 0.25% → 0.50%，间隔 0.5 秒），剩余部分市价只减仓。"""
        import time as _t
        from .guard import require
        require(cfg, "okx")
        sleep = sleep or _t.sleep
        inst, side = f"{symbol[:-4]}-USDT-SWAP", ("sell" if action == "close_long" else "buy")
        left = _lots(qty, spec)
        steps = []
        for k, cap in enumerate(CLOSE_WAVES):
            if left <= 0:
                break
            px = price * (1 - cap) if side == "sell" else price * (1 + cap)
            oid, _ = _okx_close_wave(self, inst, side, left, _px_str(px, spec.get("tick_sz")))
            info = self.order_info(inst, oid) if oid else {}
            filled = float(info.get("accFillSz") or 0)
            left = max(0.0, round(left - filled, 10))
            steps.append({"cap": cap, "filled": filled, "avg": info.get("avgPx")})
            if left > 0 and k < len(CLOSE_WAVES) - 1:
                sleep(0.5)
        if left > 0:
            p = {"instId": inst, "tdMode": "isolated", "side": side, "ordType": "market", "sz": f"{left:g}", "reduceOnly": True}
            _send(build(self.keys, "POST", "/api/v5/trade/order", p, self.demo))
            steps.append({"cap": "market", "filled": left})
        return {"waves": steps}

    def place_native_stops(self, cfg: dict, symbol: str, side: str, qty: float, entry: float, d: float, spec: dict) -> list[str]:
        from .guard import require
        require(cfg, "okx")
        ids = []
        for p in native_stop_payloads(symbol, side, _lots(qty, spec), entry, d, spec):
            res = _send(build(self.keys, "POST", "/api/v5/trade/order-algo", p, self.demo))
            ids.append((res.get("data") or [{}])[0].get("algoId", ""))
        return [x for x in ids if x]

    def cancel_native_stops(self, cfg: dict, symbol: str, ids: list[str]) -> None:
        from .guard import require
        require(cfg, "okx")
        if ids:
            inst = f"{symbol[:-4]}-USDT-SWAP"
            _send(build(self.keys, "POST", "/api/v5/trade/cancel-algos", [{"algoId": i, "instId": inst} for i in ids], self.demo))

    def balance(self) -> dict:
        """只读：查询余额（不下单）。"""
        return _send(build(self.keys, "GET", "/api/v5/account/balance", None, self.demo))


# ------------------------------------------------------------------ 防滑点 / 兜底止损（默认关闭，需在设置里打开）
CLOSE_WAVES = (0.0012, 0.0025, 0.005)  # 紧急平仓三波限价 IOC 价格帽，之后剩余部分市价


def _lots(qty: float, spec: dict) -> float:
    return math.floor(qty / spec["ct_val"] / spec["lot_sz"] + 1e-9) * spec["lot_sz"]


def _px_str(px: float, tick: float | None) -> str:
    if not tick:
        return f"{px:.8g}"
    dec = max(0, -int(math.floor(math.log10(tick)))) if tick < 1 else 0
    return f"{round(px / tick) * tick:.{dec}f}"


def native_stop_payloads(symbol: str, side: str, lots: float, entry: float, d: float, spec: dict) -> list[dict]:
    """交易所端两张标记价触发的只减仓条件单：1.25 × d 处限价（偏 0.25%），1.8 × d 处市价。side = 持仓方向。"""
    inst, tick = f"{symbol[:-4]}-USDT-SWAP", spec.get("tick_sz")
    close_side = "sell" if side == "long" else "buy"
    sgn = -1 if side == "long" else 1
    t1, t2 = entry + sgn * 1.25 * d, entry + sgn * 1.8 * d
    lim = t1 * (1 + sgn * 0.0025)
    base = {"instId": inst, "tdMode": "isolated", "side": close_side, "ordType": "conditional", "sz": f"{lots:g}",
            "reduceOnly": True, "slTriggerPxType": "mark"}
    return [{**base, "slTriggerPx": _px_str(t1, tick), "slOrdPx": _px_str(lim, tick)},
            {**base, "slTriggerPx": _px_str(t2, tick), "slOrdPx": "-1"}]


def _okx_close_wave(self, inst: str, side: str, lots: float, px: str) -> tuple[str, dict]:
    p = {"instId": inst, "tdMode": "isolated", "side": side, "ordType": "ioc", "px": px, "sz": f"{lots:g}", "reduceOnly": True}
    res = _send(build(self.keys, "POST", "/api/v5/trade/order", p, self.demo))
    return (res.get("data") or [{}])[0].get("ordId", ""), res
