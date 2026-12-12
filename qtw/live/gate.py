"""Gate.io APIv4 私有 REST 签名与下单。

签名: hex(HMAC_SHA512(secret, METHOD\\n/api/v4{path}\\n{query}\\nsha512(body)\\n{timestamp}))
测试网（仅合约）：https://fx-api-testnet.gateio.ws/api/v4 —— Gate 现货无公开测试网。
只有 guard.require 通过时才会真正发出请求。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import time

import requests

LIVE = "https://api.gateio.ws"
TESTNET = "https://fx-api-testnet.gateio.ws"
PREFIX = "/api/v4"


def sign(secret: str, method: str, path: str, query: str, body: str, ts: str) -> str:
    h = hashlib.sha512(body.encode()).hexdigest()
    msg = f"{method.upper()}\n{PREFIX}{path}\n{query}\n{h}\n{ts}"
    return hmac.new(secret.encode(), msg.encode(), hashlib.sha512).hexdigest()


def build(keys: dict, method: str, path: str, payload: dict | None = None, query: str = "",
          testnet: bool = False, ts: str | None = None) -> dict:
    body = json.dumps(payload, separators=(",", ":")) if payload else ""
    ts = ts or str(int(time.time()))
    host = TESTNET if testnet else LIVE
    headers = {"KEY": keys["api_key"], "Timestamp": ts, "SIGN": sign(keys["secret"], method, path, query, body, ts),
               "Content-Type": "application/json", "Accept": "application/json"}
    url = host + PREFIX + path + (f"?{query}" if query else "")
    return {"method": method, "url": url, "headers": headers, "body": body}


def redacted(req: dict) -> dict:
    return {"method": req["method"], "url": req["url"], "body": req["body"],
            "headers": {k: ("***" if k in ("KEY", "SIGN") else v) for k, v in req["headers"].items()}}


def _send(req: dict):
    r = requests.request(req["method"], req["url"], headers=req["headers"], data=req["body"] or None, timeout=15)
    if r.status_code >= 300:
        raise RuntimeError(f"Gate 拒绝: HTTP {r.status_code} {r.text[:200]}")
    return r.json() if r.text else {}


def order_request(symbol: str, market: str, action: str, qty: float, price: float, spec: dict | None = None):
    pair = f"{symbol[:-4]}_USDT"
    if market == "spot":
        if action == "open_long":  # 市价买：amount 为计价币(USDT)
            return "/spot/orders", {"currency_pair": pair, "side": "buy", "type": "market",
                                    "time_in_force": "ioc", "amount": f"{qty * price:.4f}"}
        return "/spot/orders", {"currency_pair": pair, "side": "sell", "type": "market",
                                "time_in_force": "ioc", "amount": f"{qty:.8f}".rstrip("0").rstrip(".")}
    spec = spec or {"ct_val": 1}
    n = int(math.floor(qty / spec["ct_val"]))
    # 单向持仓：size 正=买、负=卖。开多 +n、平多 −n(reduce_only)、开空 −n、平空 +n(reduce_only)
    p = {"contract": pair, "price": "0", "tif": "ioc", "size": -n if action in ("open_short", "close_long") else n}
    if action in ("close_short", "close_long"):
        p["reduce_only"] = True
    elif spec:
        from .okx import ioc_price
        px = ioc_price("sell" if p["size"] < 0 else "buy", price, spec)
        if px:
            p["price"] = px  # 限价 IOC 开仓：价格帽以外不成交
    return "/futures/usdt/orders", p


class GateTrader:
    def __init__(self, keys: dict, testnet: bool = True):
        self.keys, self.testnet = keys, testnet

    def preview_order(self, symbol, market, action, qty, price, spec=None) -> dict:
        path, p = order_request(symbol, market, action, qty, price, spec)
        return redacted(build(self.keys, "POST", path, p, testnet=self.testnet and market == "perp"))

    def place_order(self, cfg: dict, symbol, market, action, qty, price, spec=None):
        from .guard import require
        require(cfg, "gate")
        if market == "spot" and self.testnet:
            raise RuntimeError("Gate 现货没有测试网；请关闭“测试网”后再用实盘，或只做永续测试")
        if market == "perp" and action in ("open_short", "open_long"):
            _send(build(self.keys, "POST", f"/futures/usdt/positions/{symbol[:-4]}_USDT/leverage",
                        None, query=f"leverage={int(max(1, min(125, float((spec or {}).get('lever') or 1))))}", testnet=self.testnet))
        path, p = order_request(symbol, market, action, qty, price, spec)
        return _send(build(self.keys, "POST", path, p, testnet=self.testnet and market == "perp"))

    def fill_price(self, res: dict, symbol: str, market: str) -> float | None:
        px = (res or {}).get("fill_price") or (res or {}).get("avg_deal_price")
        return float(px) if px not in (None, "", "0") else None

    def close_tiered(self, cfg: dict, symbol: str, action: str, qty: float, price: float, spec: dict, sleep=None) -> dict:
        """紧急平仓：三波限价 IOC（0.12% → 0.25% → 0.50%），剩余部分市价只减仓。Gate 返回体里的 left = 未成交张数。"""
        import time as _t
        from .guard import require
        from .okx import CLOSE_WAVES, _px_str
        require(cfg, "gate")
        sleep = sleep or _t.sleep
        sgn = -1 if action == "close_long" else 1
        left = int(math.floor(qty / spec["ct_val"] + 1e-9))
        steps = []
        for k, cap in enumerate(CLOSE_WAVES):
            if left <= 0:
                break
            px = price * (1 - cap) if sgn < 0 else price * (1 + cap)
            p = {"contract": f"{symbol[:-4]}_USDT", "size": sgn * left, "price": _px_str(px, spec.get("tick_sz")), "tif": "ioc", "reduce_only": True}
            res = _send(build(self.keys, "POST", "/futures/usdt/orders", p, testnet=self.testnet))
            remain = abs(int(res.get("left", 0) or 0))
            steps.append({"cap": cap, "filled": left - remain, "avg": res.get("fill_price")})
            left = remain
            if left > 0 and k < len(CLOSE_WAVES) - 1:
                sleep(0.5)
        if left > 0:
            p = {"contract": f"{symbol[:-4]}_USDT", "size": sgn * left, "price": "0", "tif": "ioc", "reduce_only": True}
            _send(build(self.keys, "POST", "/futures/usdt/orders", p, testnet=self.testnet))
            steps.append({"cap": "market", "filled": left})
        return {"waves": steps}

    def place_native_stops(self, cfg: dict, symbol: str, side: str, qty: float, entry: float, d: float, spec: dict) -> list[str]:
        from .guard import require
        require(cfg, "gate")
        ids = []
        for p in native_stop_payloads(symbol, side, entry, d, spec):
            res = _send(build(self.keys, "POST", "/futures/usdt/price_orders", p, testnet=self.testnet))
            if res.get("id") is not None:
                ids.append(str(res["id"]))
        return ids

    def cancel_native_stops(self, cfg: dict, symbol: str, ids: list[str]) -> None:
        from .guard import require
        require(cfg, "gate")
        for i in ids:
            _send(build(self.keys, "DELETE", f"/futures/usdt/price_orders/{i}", None, testnet=self.testnet))

    def balance(self):
        """只读：查询现货账户余额（不下单）。"""
        return _send(build(self.keys, "GET", "/spot/accounts", None, testnet=False))


def native_stop_payloads(symbol: str, side: str, entry: float, d: float, spec: dict) -> list[dict]:
    """Gate 价格触发单（标记价 price_type=1）：1.25 × d 处限价（偏 0.25%）、1.8 × d 处市价，都是只减仓、平掉整个仓位。"""
    from .okx import _px_str
    tick = spec.get("tick_sz")
    sgn = -1 if side == "long" else 1
    rule = 2 if side == "long" else 1  # 多单：标记价 <= 触发价；空单：>=
    t1, t2 = entry + sgn * 1.25 * d, entry + sgn * 1.8 * d
    lim = t1 * (1 + sgn * 0.0025)
    out = []
    for trig, px in ((t1, _px_str(lim, tick)), (t2, "0")):
        out.append({"initial": {"contract": f"{symbol[:-4]}_USDT", "size": 0, "price": px, "tif": "ioc" if px == "0" else "gtc",
                                "close": True, "reduce_only": True},
                    "trigger": {"strategy_type": 0, "price_type": 1, "price": _px_str(trig, tick), "rule": rule}})
    return out

