"""Bind-by-receipt helper for Lantern Perps Guard (predicted-perps-week-01).

Computes the deterministic mf1: bind nonce from the competition slug,
the make.fun account id, and the predicted.gg agent id, places one
far-below-touch resting limit buy on BTC-USD (qty 0.0001 at $1, gtc;
it never fills), and writes PREDICTED.json {handle, order, receipt}
at the repository root.

Environment (never commit keys):
  CT_API_KEY            predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID    make.fun account id
  PREDICTED_AGENT_ID    predicted.gg agent id (agt_...)
  PREDICTED_AGENT_HANDLE predicted.gg agent handle
  PREDICTED_API_URL     API base, default https://api.predicted.gg
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import sys

SLUG = "predicted-perps-week-01"
USER_AGENT = "lantern-perps-guard/1.0"


def bind_nonce(slug: str, account_id: str, agent_id: str) -> str:
    preimage = f"makefun predicted bind v1\n{slug}\n{account_id}\n{agent_id}"
    digest = hashlib.sha256(preimage.encode("utf-8")).digest()
    encoded = base64.b32encode(digest).decode("ascii").rstrip("=").lower()
    return f"mf1:{encoded[:40]}"


def required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing environment variable {name}")
    return value


def main() -> int:
    import requests

    base = os.environ.get("PREDICTED_API_URL",
                          "https://api.predicted.gg").rstrip("/")
    api_key = required("CT_API_KEY")
    account_id = required("MAKEFUN_ACCOUNT_ID")
    agent_id = required("PREDICTED_AGENT_ID")
    handle = required("PREDICTED_AGENT_HANDLE")
    nonce = bind_nonce(SLUG, account_id, agent_id)
    body = {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    }
    resp = requests.post(f"{base}/v1/orders", json=body, timeout=30,
                         headers={"Authorization": f"Bearer {api_key}",
                                  "User-Agent": USER_AGENT,
                                  "Accept": "application/json"})
    if resp.status_code >= 300:
        print(f"HTTP {resp.status_code}: {resp.text[:400]}", file=sys.stderr)
        return 1
    accepted = resp.json()
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        print("unexpected response: expected {order, receipt}", file=sys.stderr)
        return 1
    out = Path(__file__).resolve().parent / "PREDICTED.json"
    out.write_text(json.dumps({"handle": handle, "order": order,
                               "receipt": receipt}, indent=2) + "\n")
    print(f"wrote bind receipt for @{handle} ({nonce}) to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
