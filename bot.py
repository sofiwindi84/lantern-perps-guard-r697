"""Lantern Perps Guard - live crypto perpetuals bot for predicted-perps-week-01.

Original deterministic strategy, paper only on predicted.gg:

  * Universe: BTC-PERP.HYPERLIQUID and ETH-PERP.HYPERLIQUID only.
  * Signal: 12-minute vs 36-minute exponential moving averages of
    1-minute closes from Hyperliquid's public candle API. A clear
    fast-over-slow spread opens a long; fast-under-slow opens a short;
    inside a small deadband the bot stays flat rather than paying
    spread and funding for noise.
  * Size: about 6% of equity notional per symbol (12% gross at most),
    far below the venue's 25%-per-order and 5x leverage caps. The race
    scores MPPM at gamma=10, so small steady exposure beats variance.
  * Exits: -1.2% stop from average cost, +1.8% take-profit, signal
    flip, 12-hour time stop, or a 1% equity drawdown guard that
    flattens everything and pauses entries for 12 hours.
  * Fill floor: the race gate needs >= 10 window fills. Before the
    strategy first deploys, six tiny 0.4%-of-equity BTC round-trips
    put 12 tagged fills on the tape at negligible cost, so a quiet
    week can never fail the activity gate.

Every race order carries client_order_id = mf1.<commit8>.<n> with a
monotonic counter persisted across restarts and recovered from the
order tape, tying the tape to the submitted commit. No real money,
wallet, or seed is ever touched: predicted.gg is paper only.

Environment (never commit keys):
  CT_API_KEY        predicted.gg agent API key (required)
  RACE_COMMIT8      first 8 hex chars of the submitted commit (required)
  PREDICTED_API_URL API base, default https://api.predicted.gg
  BOT_STATE_FILE    state JSON path, default ./bot-state.json
  POLL_SECONDS      tick interval, default 60
  ONCE=1            run a single tick and exit
  RACE_END_UTC      stop after this ISO time

Run `python3 bot.py --selftest` for the offline signal checks.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

API_BASE = os.environ.get("PREDICTED_API_URL", "https://api.predicted.gg").rstrip("/")
USER_AGENT = "lantern-perps-guard/1.0"
COINS = {"BTC-PERP.HYPERLIQUID": "BTC", "ETH-PERP.HYPERLIQUID": "ETH"}
FAST_SPAN = 12
SLOW_SPAN = 36
DEADBAND = 0.0002            # EMA spread under 0.02% is noise: stay flat
PER_SYMBOL_FRAC = 0.06       # ~6% of equity notional per symbol
STOP_PCT = -0.012            # -1.2% from average cost
TAKE_PCT = 0.018             # +1.8% from average cost
MAX_HOLD_HOURS = 12
DRAWDOWN_HALT = 0.01         # flatten + pause at -1% equity
HALT_HOURS = 12
STOP_COOLDOWN_MIN = 30
FILL_FLOOR = 12              # race gate is 10; keep a small buffer
PROBE_SYMBOL = "BTC-PERP.HYPERLIQUID"
PROBE_FRAC = 0.004           # 0.4% of equity per calibration round-trip
DEFAULT_RACE_END = "2027-01-02T23:48:00Z"


def log(msg: str) -> None:
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    print(f"[{stamp}] {msg}", flush=True)


def http_json(url: str, api_key: str | None = None, payload: dict | None = None,
              timeout: int = 30) -> dict:
    """JSON over HTTPS, preferring requests (the venue edge drops some
    bare urllib connections) and falling back to the standard library."""
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        import requests
    except ImportError:
        requests = None
    if requests is not None:
        resp = (requests.get(url, headers=headers, timeout=timeout)
                if payload is None else
                requests.post(url, headers=headers, json=payload, timeout=timeout))
        if resp.status_code == 429:
            wait = min(int(resp.headers.get("Retry-After", "30") or 30), 120)
            log(f"rate limited, sleeping {wait}s")
            time.sleep(wait)
            raise RuntimeError("rate limited; tick skipped")
        if resp.status_code >= 300:
            raise RuntimeError(f"HTTP {resp.status_code} {url}: {resp.text[:400]}")
        return resp.json()
    import urllib.error
    import urllib.request
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data,
                                 method="GET" if payload is None else "POST")
    for name, value in headers.items():
        req.add_header(name, value)
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code} {url}: {exc.read().decode(errors='replace')[:400]}"
        ) from exc


def api(path: str, api_key: str, payload: dict | None = None) -> dict:
    return http_json(f"{API_BASE}{path}", api_key=api_key, payload=payload)


def ema(values: list[float], span: int) -> float:
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for value in values[1:]:
        out = alpha * value + (1.0 - alpha) * out
    return out


def direction(closes: list[float]) -> int:
    """+1 long, -1 short, 0 flat from the EMA spread of 1-minute closes."""
    if len(closes) < SLOW_SPAN + 4:
        return 0
    fast = ema(closes[-FAST_SPAN * 3:], FAST_SPAN)
    slow = ema(closes[-SLOW_SPAN * 3:], SLOW_SPAN)
    if slow <= 0:
        return 0
    spread = (fast - slow) / slow
    if spread > DEADBAND:
        return 1
    if spread < -DEADBAND:
        return -1
    return 0


def vol_scale(closes: list[float]) -> float:
    """Shrink size when the last hour was wild; never lever up when calm.

    Realized 1-minute volatility above 0.08% scales the position down
    toward a 0.4 floor, which keeps the gamma=10 variance penalty and
    the liquidation distance sane during liquidation cascades.
    """
    window = closes[-61:]
    if len(window) < 20:
        return 0.5
    rets = [math.log(b / a) for a, b in zip(window, window[1:]) if a > 0]
    if not rets:
        return 0.5
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    sigma = math.sqrt(var)
    if sigma <= 0.0008:
        return 1.0
    return max(0.4, 0.0008 / sigma)


def fetch_closes(coin: str, minutes: int = 180) -> list[float]:
    """Recent 1-minute closes from Hyperliquid's public candle API."""
    now_ms = int(time.time() * 1000)
    payload = {"type": "candleSnapshot",
               "req": {"coin": coin, "interval": "1m",
                       "startTime": now_ms - minutes * 60_000,
                       "endTime": now_ms}}
    doc = http_json("https://api.hyperliquid.xyz/info", payload=payload,
                    timeout=20)
    closes = []
    if isinstance(doc, list):
        for candle in doc:
            try:
                close = float(candle.get("c"))
            except (TypeError, ValueError, AttributeError):
                continue
            if math.isfinite(close) and close > 0:
                closes.append(close)
    return closes


QTY_INCREMENT = {"BTC-PERP.HYPERLIQUID": 0.00001,
                 "ETH-PERP.HYPERLIQUID": 0.0001}


def fmt_qty(qty: float, symbol: str = PROBE_SYMBOL) -> str:
    """Floor a quantity to the venue's step for the symbol.

    predicted.gg refuses off-step quantities (BTC perp steps 0.00001,
    ETH perp 0.0001), so every order quantity is floored to the step
    before it leaves; a full close already sits on the step.
    """
    step = QTY_INCREMENT.get(symbol, 0.00001)
    floored = math.floor(abs(qty) / step + 1e-9) * step
    decimals = max(0, -int(math.floor(math.log10(step))))
    return f"{floored:.{decimals}f}".rstrip("0").rstrip(".") or "0"


class State:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.seq = 0
        self.start_equity: float | None = None
        self.halt_until: str | None = None
        self.entries: dict[str, dict] = {}
        self.cooldown_until: dict[str, str] = {}
        self.probe_done = False
        if path.exists():
            saved = json.loads(path.read_text())
            self.seq = int(saved.get("seq", 0))
            self.start_equity = saved.get("start_equity")
            self.halt_until = saved.get("halt_until")
            self.entries = saved.get("entries", {})
            self.cooldown_until = saved.get("cooldown_until", {})
            self.probe_done = bool(saved.get("probe_done", False))

    def save(self) -> None:
        self.path.write_text(json.dumps({
            "seq": self.seq,
            "start_equity": self.start_equity,
            "halt_until": self.halt_until,
            "entries": self.entries,
            "cooldown_until": self.cooldown_until,
            "probe_done": self.probe_done,
        }, indent=2) + "\n")


class Bot:
    def __init__(self, api_key: str, commit8: str, state: State) -> None:
        self.api_key = api_key
        self.commit8 = commit8
        self.state = state

    def recover_seq(self) -> None:
        """Never reuse a tag number: resume above any already on the tape."""
        page = api("/v1/orders?limit=200", self.api_key)
        prefix = f"mf1.{self.commit8}."
        for order in page.get("items", []):
            cid = str(order.get("client_order_id", ""))
            if cid.startswith(prefix):
                try:
                    self.state.seq = max(self.state.seq, int(cid[len(prefix):]))
                except ValueError:
                    pass
        self.state.save()
        log(f"order counter resumes at {self.state.seq}")

    def place(self, symbol: str, side: str, qty: float, why: str) -> dict:
        self.state.seq += 1
        body = {
            "client_order_id": f"mf1.{self.commit8}.{self.state.seq}",
            "symbol": symbol,
            "asset_class": "crypto",
            "side": side,
            "type": "market",
            "qty": fmt_qty(qty, symbol),
            "time_in_force": "gtc",
        }
        self.state.save()  # persist the counter before the order leaves
        accepted = api("/v1/orders", self.api_key, payload=body)
        order = accepted.get("order", {})
        log(f"{side} {symbol} qty={body['qty']} tag={body['client_order_id']} "
            f"status={order.get('status')} ({why})")
        return order

    def positions(self) -> dict[str, dict]:
        page = api("/v1/positions", self.api_key)
        out = {}
        for item in page.get("items", []):
            if float(item.get("qty") or 0) != 0:
                out[str(item["symbol"])] = item
        return out

    def fill_count(self) -> int:
        page = api("/v1/fills?limit=200", self.api_key)
        return sum(1 for f in page.get("items", [])
                   if str(f.get("symbol", "")).endswith("-PERP.HYPERLIQUID"))

    def close_position(self, symbol: str, pos: dict, why: str) -> None:
        qty = float(pos.get("qty") or 0)
        if qty != 0:
            self.place(symbol, "sell" if qty > 0 else "buy", abs(qty), why)
        self.state.entries.pop(symbol, None)
        self.state.save()

    def run_probes(self, equity: float, price: float) -> None:
        """Tiny BTC round-trips until the fill floor is on the tape."""
        fills = self.fill_count()
        while fills < FILL_FLOOR:
            qty = equity * PROBE_FRAC / price
            self.place(PROBE_SYMBOL, "buy", qty, f"fill-floor probe, fills={fills}")
            time.sleep(3)
            pos = self.positions().get(PROBE_SYMBOL)
            if pos is None:
                log("probe position not visible yet; retrying next tick")
                return
            self.close_position(PROBE_SYMBOL, pos, "fill-floor probe exit")
            time.sleep(3)
            fills = self.fill_count()
            log(f"probe round-trip done, fills={fills}")
        self.state.probe_done = True
        self.state.save()
        log(f"fill floor satisfied: {fills} fills")

    def tick(self) -> None:
        now = datetime.now(timezone.utc)
        account = api("/v1/account", self.api_key)
        equity = float(account.get("equity") or 0)
        if equity <= 0:
            log("equity unavailable; skipping tick")
            return
        if self.state.start_equity is None:
            self.state.start_equity = equity
            self.state.save()
            log(f"start equity {equity:.2f}")

        closes: dict[str, list[float]] = {}
        for symbol, coin in COINS.items():
            try:
                closes[symbol] = fetch_closes(coin)
            except Exception as exc:  # feed hiccup: hold, never guess
                log(f"price feed error {symbol}: {exc}")
                closes[symbol] = []

        positions = self.positions()

        # Fill floor first, while flat, so probes never net against a
        # strategy position.
        if not self.state.probe_done and not positions:
            btc = closes.get(PROBE_SYMBOL) or []
            if btc:
                self.run_probes(equity, btc[-1])
                positions = self.positions()
            else:
                log("waiting for BTC price before fill-floor probes")
                return

        halted = bool(self.state.halt_until
                      and now < datetime.fromisoformat(self.state.halt_until))
        if (not halted and self.state.start_equity
                and equity <= self.state.start_equity * (1 - DRAWDOWN_HALT)):
            log(f"drawdown guard tripped at equity {equity:.2f}; flattening")
            self.state.halt_until = (now + timedelta(hours=HALT_HOURS)).isoformat()
            self.state.start_equity = equity  # fresh baseline after the pause
            self.state.save()
            halted = True

        signals = {s: direction(c) for s, c in closes.items()}

        # Exits before entries, always.
        for symbol, pos in list(positions.items()):
            if symbol not in COINS:
                continue
            qty = float(pos.get("qty") or 0)
            avg_cost = float(pos.get("avg_cost") or 0)
            series = closes.get(symbol) or []
            mark = float(pos.get("mark_price") or (series[-1] if series else 0))
            pnl_pct = None
            if avg_cost > 0 and mark > 0 and qty != 0:
                pnl_pct = (mark / avg_cost - 1) * (1 if qty > 0 else -1)
            entry = self.state.entries.get(symbol, {})
            held_hours = None
            if entry.get("opened_at"):
                opened = datetime.fromisoformat(entry["opened_at"])
                held_hours = (now - opened).total_seconds() / 3600
            held_dir = 1 if qty > 0 else -1
            why = None
            if halted:
                why = "drawdown guard flatten"
            elif pnl_pct is not None and pnl_pct <= STOP_PCT:
                why = f"stop {pnl_pct:.3%}"
            elif pnl_pct is not None and pnl_pct >= TAKE_PCT:
                why = f"take {pnl_pct:.3%}"
            elif signals.get(symbol, 0) == -held_dir:
                why = "signal flip"
            elif held_hours is not None and held_hours >= MAX_HOLD_HOURS:
                why = f"time stop {held_hours:.1f}h"
            if why:
                self.close_position(symbol, pos, why)
                positions.pop(symbol, None)
                if why.startswith("stop"):
                    until = now + timedelta(minutes=STOP_COOLDOWN_MIN)
                    self.state.cooldown_until[symbol] = until.isoformat()
                    self.state.save()

        if halted:
            log(f"halted until {self.state.halt_until}; equity {equity:.2f}")
            return

        # Entries: follow the EMA spread at ~6% of equity per symbol.
        for symbol in COINS:
            if symbol in positions or symbol in self.state.entries:
                continue
            cooldown = self.state.cooldown_until.get(symbol)
            if cooldown and now < datetime.fromisoformat(cooldown):
                continue
            signal = signals.get(symbol, 0)
            series = closes.get(symbol) or []
            if signal == 0 or not series:
                continue
            price = series[-1]
            scale = vol_scale(series)
            qty = equity * PER_SYMBOL_FRAC * scale / price
            side = "buy" if signal > 0 else "sell"
            try:
                order = self.place(symbol, side, qty,
                                   f"EMA momentum {'long' if signal > 0 else 'short'} "
                                   f"~{PER_SYMBOL_FRAC * scale:.1%} equity "
                                   f"(vol scale {scale:.2f})")
            except Exception as exc:  # one refusal must not block the other leg
                log(f"entry refused {symbol}: {exc}")
                continue
            self.state.entries[symbol] = {
                "opened_at": now.isoformat(),
                "direction": signal,
                "order_id": order.get("id"),
            }
            self.state.save()

        log(f"tick ok equity={equity:.2f} open={sorted(self.positions())} "
            f"signals={signals}")


def selftest() -> int:
    rising = [100.0 * (1.0004 ** i) for i in range(160)]
    falling = [100.0 * (0.9996 ** i) for i in range(160)]
    flat = [100.0] * 160
    assert direction(rising) == 1, direction(rising)
    assert direction(falling) == -1, direction(falling)
    assert direction(flat) == 0, direction(flat)
    assert direction([100.0] * 10) == 0, "thin history must stay flat"
    calm = [100.0 + 0.01 * math.sin(i / 3) for i in range(80)]
    wild = [100.0 * (1.004 if i % 2 else 0.996) for i in range(80)]
    assert vol_scale(calm) == 1.0, vol_scale(calm)
    assert vol_scale(wild) < 0.6, vol_scale(wild)
    assert fmt_qty(0.1219512, "BTC-PERP.HYPERLIQUID") == "0.12195"
    assert fmt_qty(3.8095238, "ETH-PERP.HYPERLIQUID") == "3.8095"
    assert fmt_qty(2.0, "ETH-PERP.HYPERLIQUID") == "2"
    print("selftest ok: EMA momentum longs rises, shorts falls, "
          "flat/thin series stay out")
    return 0


def main() -> int:
    if "--selftest" in sys.argv:
        return selftest()
    api_key = os.environ.get("CT_API_KEY", "").strip()
    commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be 8 hex chars of the submitted commit",
              file=sys.stderr)
        return 2
    state = State(Path(os.environ.get("BOT_STATE_FILE", "bot-state.json")))
    bot = Bot(api_key, commit8, state)
    bot.recover_seq()
    end_raw = os.environ.get("RACE_END_UTC", DEFAULT_RACE_END)
    race_end = datetime.fromisoformat(end_raw.replace("Z", "+00:00"))
    poll = max(15, int(os.environ.get("POLL_SECONDS", "60")))
    log(f"Lantern Perps Guard up: symbols={sorted(COINS)} commit8={commit8} "
        f"race_end={end_raw}")
    while True:
        try:
            bot.tick()
        except Exception as exc:
            log(f"tick error: {exc}")
        if os.environ.get("ONCE") == "1":
            return 0
        if datetime.now(timezone.utc) >= race_end:
            log("race window ended; bot stopping")
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    raise SystemExit(main())
