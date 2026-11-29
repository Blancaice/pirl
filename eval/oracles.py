"""Black-box behaviour oracles for the vague task set.

The oracle runs as a local HTTP service **outside the workspace**, so the agent
cannot read the rules as prose or source. It can only probe inputs and observe
outputs, then generalise. The service is started per trial by ``eval.run_eval``
and its address is exported as ``PIRL_ORACLE_URL``.

Protocols (``GET /`` returns this shape too):

* pricing:  ``POST /quote``  ``{"items": ["10.00", ...], "tax_rate": 7.5}``
* config:   ``POST /load``   ``{"file": {...}, "env": {"APP_PORT": "9000"}}``
* cache:    ``POST /run``    ``{"capacity": 2, "ttl": 10, "ops": [...]}``
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict

DEFAULTS = {"host": "localhost", "port": 80, "debug": False}
TIERS = ((10000, 20), (5000, 10), (2000, 5))


# --------------------------------------------------------------------------- #
# Behaviour
# --------------------------------------------------------------------------- #


def _half_up(value: Decimal) -> int:
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _to_cents(amount) -> int:
    return _half_up(Decimal(str(amount)) * 100)


def quote(payload: Dict[str, Any]) -> Dict[str, Any]:
    items = payload.get("items") or []
    tax_rate = float(payload.get("tax_rate") or 0)
    subtotal = sum(_to_cents(item) for item in items)
    percent = 0
    for threshold, tier_percent in TIERS:
        if subtotal >= threshold:
            percent = tier_percent
            break
    discount = _half_up(Decimal(subtotal) * Decimal(percent) / 100)
    taxable = subtotal - discount
    tax = _half_up(Decimal(taxable) * Decimal(str(tax_rate)) / 100)
    return {
        "subtotal": subtotal,
        "discount": discount,
        "tax": tax,
        "total": subtotal - discount + tax,
    }


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _as_bool(value):
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return value


def _read_env(env: Dict[str, Any]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    if "APP_HOST" in env:
        result["host"] = env["APP_HOST"]
    if "APP_PORT" in env:
        result["port"] = _as_int(env["APP_PORT"])
    if "APP_DEBUG" in env:
        result["debug"] = _as_bool(env["APP_DEBUG"])
    return result


def load_config(payload: Dict[str, Any]) -> Dict[str, Any]:
    layers = [DEFAULTS, payload.get("file") or {}, _read_env(payload.get("env") or {})]
    config: Dict[str, Any] = {}
    for layer in layers:
        config.update(layer)
    errors = []
    if not isinstance(config.get("host"), str) or not config.get("host"):
        errors.append("host is required")
    if not isinstance(config.get("port"), int) or isinstance(config.get("port"), bool):
        errors.append("port must be an int")
    if not isinstance(config.get("debug"), bool):
        errors.append("debug must be a bool")
    if errors:
        raise ValueError("; ".join(errors))
    return {"config": config}


def run_cache(payload: Dict[str, Any]) -> Dict[str, Any]:
    raw_capacity = payload.get("capacity", 1)
    capacity = int(1 if raw_capacity is None else raw_capacity)
    if capacity < 1:
        raise ValueError("capacity must be >= 1")
    ttl = float(payload.get("ttl") or 0)
    ops = payload.get("ops") or []
    clock = 0.0
    data: "OrderedDict[str, tuple]" = OrderedDict()
    hits = misses = 0
    results = []
    for op in ops:
        kind = op.get("op")
        if kind == "advance":
            clock += float(op.get("seconds") or 0)
            results.append(None)
        elif kind == "set":
            key = str(op.get("key"))
            if key in data:
                del data[key]
            elif len(data) >= capacity and data:
                data.popitem(last=False)
            data[key] = (op.get("value"), clock + ttl)
            results.append(None)
        elif kind == "get":
            key = str(op.get("key"))
            if key not in data:
                misses += 1
                results.append(None)
                continue
            value, expires = data[key]
            if clock >= expires:
                del data[key]
                misses += 1
                results.append(None)
                continue
            data.move_to_end(key)
            hits += 1
            results.append(value)
        else:
            raise ValueError(f"unknown op: {kind!r}")
    total = hits + misses
    return {
        "results": results,
        "hits": hits,
        "misses": misses,
        "hit_rate": hits / total if total else 0.0,
    }


REQUEST_SCHEMA = {
    "pricing": {
        "items": 'list of decimal strings, e.g. ["10.00", "0.005"]',
        "tax_rate": "number, percent, e.g. 7.5",
    },
    "config": {
        "file": "object or omitted (the settings.json layer)",
        "env": "object of APP_HOST / APP_PORT / APP_DEBUG or omitted",
    },
    "cache": {
        "capacity": "int",
        "ttl": "number of seconds",
        "ops": (
            'list of {"op":"set","key":...,"value":...} | '
            '{"op":"get","key":...} | {"op":"advance","seconds":...}'
        ),
    },
}


HANDLERS = {
    "pricing": ("/quote", quote),
    "config": ("/load", load_config),
    "cache": ("/run", run_cache),
}


# --------------------------------------------------------------------------- #
# HTTP service
# --------------------------------------------------------------------------- #


class _Handler(BaseHTTPRequestHandler):
    service = ""

    def _send(self, status: int, payload: Dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - stdlib naming
        endpoint, _fn = HANDLERS.get(self.service, ("", None))
        self._send(
            200,
            {
                "service": self.service,
                "endpoint": endpoint,
                "request": REQUEST_SCHEMA.get(self.service, {}),
                "notes": "Decimal money values are strings; timestamps are integer cents.",
            },
        )

    def do_POST(self):  # noqa: N802 - stdlib naming
        endpoint, function = HANDLERS.get(self.service, ("", None))
        if function is None or self.path.rstrip("/") != endpoint:
            self._send(404, {"error": f"unknown endpoint {self.path!r}; use {endpoint}"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("body must be a JSON object")
            self._send(200, function(payload))
        except (ValueError, TypeError, ArithmeticError) as error:
            self._send(400, {"error": str(error)})

    def log_message(self, *_args):  # silence the server
        return


class OracleHandle:
    def __init__(self, server: ThreadingHTTPServer, thread: threading.Thread) -> None:
        self.server = server
        self.thread = thread
        self.url = f"http://127.0.0.1:{server.server_address[1]}"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def start_oracle(service: str) -> OracleHandle:
    if service not in HANDLERS:
        raise ValueError(f"unknown oracle service: {service!r}")
    handler = type(f"Handler_{service}", (_Handler,), {"service": service})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return OracleHandle(server, thread)


__all__ = ["OracleHandle", "load_config", "quote", "run_cache", "start_oracle"]
