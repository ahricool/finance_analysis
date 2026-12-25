"""Production USD-M account reader and typed trader operations on the bound Live account."""

import hashlib
import hmac
import logging
import time
from urllib.parse import urlencode

import httpx

REST = "https://fapi.binance.com"
WS = "wss://fstream.binance.com/private"
PUBLIC_READS = frozenset({"/fapi/v1/time", "/fapi/v1/exchangeInfo", "/fapi/v1/premiumIndex",
                          "/fapi/v2/ticker/price", "/fapi/v1/tradingSchedule"})
PRIVATE_READS = frozenset(
    {
        "/fapi/v3/account",
        "/fapi/v3/balance",
        "/fapi/v3/positionRisk",
        "/fapi/v1/accountConfig",
        "/fapi/v1/symbolConfig",
        "/fapi/v1/leverageBracket",
        "/fapi/v1/openOrders",
        "/fapi/v1/openAlgoOrders",
        "/fapi/v1/allOrders",
        "/fapi/v1/allAlgoOrders",
        "/fapi/v1/userTrades",
        "/fapi/v1/income",
        "/fapi/v1/order",
        "/fapi/v1/algoOrder",
    }
)
LISTEN = "/fapi/v1/listenKey"


class LiveReadError(Exception):
    def __init__(self, code, *, uncertain=False):
        self.uncertain = uncertain
        self.code = code
        super().__init__(f"Binance Live error ({code})")


class _SignedRequestFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        return not (REST in message and ("signature=" in message or LISTEN in message))


class LiveReader:
    def __init__(self, config, transport=None):
        self._secret = config.secret.encode()
        self._key = config.key
        self._offset = 0
        log = logging.getLogger("httpx")
        if not any(isinstance(f, _SignedRequestFilter) for f in log.filters):
            log.addFilter(_SignedRequestFilter())
        self._http = httpx.AsyncClient(base_url=REST, transport=transport, timeout=10, follow_redirects=False)

    async def close(self):
        await self._http.aclose()

    async def _request(self, method, path, params=None):
        signed = method == "GET" and path in PRIVATE_READS
        stream = path == LISTEN and method in {"POST", "PUT"}
        if not (signed or stream or (method == "GET" and path in PUBLIC_READS)):
            raise LiveReadError("READ_ONLY_TRANSPORT")
        return await self._send(method, path, params, signed=signed, stream=stream)

    async def _send(self, method, path, params, *, signed, stream=False):
        values = dict(params or {})
        if signed:
            values.update(timestamp=int(time.time() * 1000) + self._offset, recvWindow=5000)
            values["signature"] = hmac.new(self._secret, urlencode(values).encode(), hashlib.sha256).hexdigest()
        try:
            response = await self._http.request(
                method,
                path,
                params=values,
                headers={"X-MBX-APIKEY": self._key} if signed or stream else {},
            )
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise LiveReadError("NETWORK", uncertain=method != "GET") from None
        code = response.status_code
        if isinstance(data, dict) and "code" in data:
            try:
                code = int(data["code"])
            except (TypeError, ValueError):
                pass
        if not response.is_success or code < 0:
            raise LiveReadError(code, uncertain=response.status_code >= 500 or response.status_code == 408 or code in {-1006, -1007})
        return data

    async def sync_clock(self):
        data = await self._request("GET", "/fapi/v1/time")
        self._offset = int(data["serverTime"]) - int(time.time() * 1000)

    async def account(self):
        return await self._request("GET", "/fapi/v3/account")

    async def balances(self):
        return await self._request("GET", "/fapi/v3/balance")

    async def positions(self, symbol=None):
        return await self._request("GET", "/fapi/v3/positionRisk", {"symbol": symbol} if symbol else None)

    async def configuration(self):
        return await self._request("GET", "/fapi/v1/accountConfig")

    async def symbol_config(self):
        return await self._request("GET", "/fapi/v1/symbolConfig")

    async def rules(self):
        return (await self._request("GET", "/fapi/v1/exchangeInfo"))["symbols"]

    async def funding(self, symbol):
        return await self._request("GET", "/fapi/v1/premiumIndex", {"symbol": symbol})

    async def open_orders(self, algo=False):
        return await self._request("GET", "/fapi/v1/openAlgoOrders" if algo else "/fapi/v1/openOrders")

    async def history(self, symbol, kind, **params):
        paths = {"order": "allOrders", "algo": "allAlgoOrders", "trade": "userTrades"}
        return await self._request("GET", "/fapi/v1/" + paths[kind], {"symbol": symbol, **params})

    async def income(self, **params):
        return await self._request("GET", "/fapi/v1/income", params)

    async def query(self, symbol, client_id, algo=False):
        params = {"clientAlgoId": client_id} if algo else {"symbol": symbol, "origClientOrderId": client_id}
        return await self._request("GET", "/fapi/v1/algoOrder" if algo else "/fapi/v1/order", params)

    async def listen(self, method="POST"):
        return await self._request(method, LISTEN)


class LiveExecutionClient(LiveReader):
    """Trader-only writer; account sync and lookup still use the read-only request allowlist."""

    async def leverage_brackets(self, symbol):
        return await self._request("GET", "/fapi/v1/leverageBracket", {"symbol": symbol})

    async def set_leverage(self, symbol, leverage):
        if type(leverage) is not int or not 1 <= leverage <= 20:
            raise ValueError("INVALID_LEVERAGE")
        return await self._send("POST", "/fapi/v1/leverage", {"symbol": symbol, "leverage": leverage}, signed=True)

    async def submit(self, order):
        pos_side = order.get("positionSide")
        side = order.get("side")
        valid_side = (
            pos_side == "BOTH"
            or (pos_side == "LONG" and side == "SELL")
            or (pos_side == "SHORT" and side == "BUY")
        )
        if order.get("type") != "MARKET" or not valid_side:
            raise ValueError("INVALID_PORTFOLIO_ORDER")
        return await self._send("POST", "/fapi/v1/order", order, signed=True)

    async def quote(self, symbol):
        return await self._request("GET", "/fapi/v2/ticker/price", {"symbol": symbol})

    async def schedule(self):
        return await self._request("GET", "/fapi/v1/tradingSchedule")

    async def protect(self, order):
        if order.get("type") != "STOP_MARKET" or order.get("reduceOnly") != "true":
            raise ValueError("INVALID_PROTECTION_ORDER")
        return await self._send("POST", "/fapi/v1/algoOrder", order, signed=True)

    async def cancel_stop(self, algo_id):
        return await self._send("DELETE", "/fapi/v1/algoOrder", {"algoId": algo_id}, signed=True)

    async def cancel(self, symbol, exchange_id, algo=False):
        params = {"algoId": exchange_id} if algo else {"symbol": symbol, "orderId": exchange_id}
        return await self._send("DELETE", "/fapi/v1/algoOrder" if algo else "/fapi/v1/order", params, signed=True)

    async def order_by_id(self, symbol, order_id):
        return await self._request("GET", "/fapi/v1/order", {"symbol": symbol, "orderId": order_id})
