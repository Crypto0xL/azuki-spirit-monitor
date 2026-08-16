#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Azuki Spirit Listing Monitor
- Monitors OpenSea Azuki listings with trait Type=Spirit
- Alerts via Telegram when listing price is below threshold
- Deduplicates alerts so the same order is not repeatedly sent

Environment variables:
  OPENSEA_API_KEY        Optional. If omitted, script tries to request an instant free-tier key.
  TELEGRAM_BOT_TOKEN     Required for Telegram alerts.
  TELEGRAM_CHAT_ID       Required for Telegram alerts.
  PRICE_THRESHOLD_ETH    Optional, default 25
  CHECK_INTERVAL_SECONDS Optional, default 60
"""

import json
import os
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

import requests

OPENSEA_BASE = "https://api.opensea.io/api/v2"
COLLECTION_SLUG = "azuki"
TRAITS = [{"traitType": "Type", "value": "Spirit"}]

THRESHOLD = Decimal(os.getenv("PRICE_THRESHOLD_ETH", "25"))
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL_SECONDS", "60"))

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
OPENSEA_API_KEY = os.getenv("OPENSEA_API_KEY", "").strip()

STATE_FILE = Path(__file__).with_name("azuki_spirit_alerted.json")


def get_opensea_api_key() -> str:
    """Use configured key, otherwise request an instant free-tier OpenSea key."""
    global OPENSEA_API_KEY
    if OPENSEA_API_KEY:
        return OPENSEA_API_KEY

    print("[INFO] OPENSEA_API_KEY not set. Requesting an instant free-tier key...")
    r = requests.post(f"{OPENSEA_BASE}/auth/keys", timeout=20)
    r.raise_for_status()
    data = r.json()
    key = data.get("api_key")
    if not key:
        raise RuntimeError(f"OpenSea did not return api_key: {data}")
    OPENSEA_API_KEY = key
    print("[OK] Got temporary/free-tier OpenSea API key.")
    return key


def load_alerted() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return set(data if isinstance(data, list) else [])
    except Exception:
        return set()


def save_alerted(alerted: set[str]) -> None:
    # Keep state bounded.
    items = list(alerted)[-5000:]
    STATE_FILE.write_text(
        json.dumps(items, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def send_telegram(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("\n[ALERT - Telegram not configured]\n" + text + "\n")
        return

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "disable_web_page_preview": False,
    }
    r = requests.post(url, json=payload, timeout=20)
    r.raise_for_status()


def fetch_best_spirit_listings(limit: int = 50) -> list[Dict[str, Any]]:
    """
    OpenSea's 'best listings by collection' endpoint is sorted by price ascending
    and supports trait filtering.
    """
    api_key = get_opensea_api_key()
    url = f"{OPENSEA_BASE}/listings/collection/{COLLECTION_SLUG}/best"
    params = {
        "limit": limit,
        "include_private_listings": "false",
        "traits": json.dumps(TRAITS, separators=(",", ":")),
    }
    headers = {
        "x-api-key": api_key,
        "accept": "application/json",
    }

    r = requests.get(url, params=params, headers=headers, timeout=30)

    # If an instant key expires/becomes invalid, clear and retry next cycle.
    if r.status_code in (401, 403):
        global OPENSEA_API_KEY
        if not os.getenv("OPENSEA_API_KEY", "").strip():
            OPENSEA_API_KEY = ""

    r.raise_for_status()
    data = r.json()
    listings = data.get("listings", [])
    if not isinstance(listings, list):
        raise RuntimeError(f"Unexpected OpenSea response: {data}")
    return listings


def extract_price_eth(listing: Dict[str, Any]) -> Optional[Decimal]:
    """
    OpenSea v2 listing responses expose:
      price.current.value
      price.current.decimals
      price.current.currency

    Handles ETH/WETH-style 18-decimal values. If OpenSea returns a decimal-like
    human value instead, this function handles that too.
    """
    current = (listing.get("price") or {}).get("current") or {}
    currency = str(current.get("currency", "")).upper()

    # Ignore non-ETH-like payment currencies for this ETH threshold.
    if currency and currency not in {"ETH", "WETH"}:
        return None

    raw = current.get("value")
    decimals = current.get("decimals", 18)

    if raw is None:
        return None

    try:
        raw_d = Decimal(str(raw))
        dec_i = int(decimals)

        # API value is normally base units. For safety, if value already contains
        # a decimal point and is small, treat it as human-readable ETH.
        if isinstance(raw, str) and "." in raw and raw_d < Decimal("1000000"):
            return raw_d

        return raw_d / (Decimal(10) ** dec_i)
    except (InvalidOperation, ValueError, TypeError):
        return None


def extract_token_id(listing: Dict[str, Any]) -> Optional[str]:
    """
    Tries common OpenSea/Seaport response locations for token id.
    """
    # Some API responses may expose NFT info directly.
    for key in ("token_id", "identifier"):
        value = listing.get(key)
        if value is not None:
            return str(value)

    protocol = listing.get("protocol_data") or {}
    params = protocol.get("parameters") or {}

    # Seaport listing: the offered NFT is generally in offer[].
    for item in params.get("offer", []) or []:
        identifier = item.get("identifierOrCriteria")
        if identifier is not None:
            try:
                return str(int(identifier))
            except Exception:
                return str(identifier)

    return None


def listing_identity(listing: Dict[str, Any], token_id: Optional[str], price: Decimal) -> str:
    order_hash = listing.get("order_hash") or listing.get("orderHash")
    if order_hash:
        return str(order_hash)

    protocol = listing.get("protocol_data") or {}
    params = protocol.get("parameters") or {}
    salt = params.get("salt", "")
    maker = params.get("offerer", "")
    return f"{token_id or 'unknown'}:{price}:{maker}:{salt}"


def opensea_url(token_id: Optional[str]) -> str:
    if token_id:
        # Official Azuki contract on Ethereum.
        return f"https://opensea.io/assets/ethereum/0xed5af388653567af2f388e6224dc7c4b3241c544/{token_id}"
    return (
        "https://opensea.io/collection/azuki"
        "?search[traits][0][traitType]=Type&search[traits][0][values][0]=Spirit"
    )


def check_once(alerted: set[str]) -> Tuple[Optional[Decimal], int]:
    listings = fetch_best_spirit_listings(limit=50)
    lowest: Optional[Decimal] = None
    triggered = 0

    for listing in listings:
        price = extract_price_eth(listing)
        if price is None:
            continue

        if lowest is None or price < lowest:
            lowest = price

        # Because endpoint is sorted ascending, still scan all returned results,
        # but only alert those strictly below the configured threshold.
        if price >= THRESHOLD:
            continue

        token_id = extract_token_id(listing)
        identity = listing_identity(listing, token_id, price)

        if identity in alerted:
            continue

        title = f"Azuki #{token_id}" if token_id else "Azuki Spirit"
        link = opensea_url(token_id)

        message = (
            "🚨 AZUKI SPIRIT 低价挂单！\n\n"
            f"NFT：{title}\n"
            f"挂售价：{price.normalize()} ETH\n"
            f"提醒线：< {THRESHOLD.normalize()} ETH\n\n"
            f"OpenSea：{link}\n\n"
            "⚠️ 下单前请重新核对 NFT、价格、卖家与交易签名。"
        )

        send_telegram(message)
        alerted.add(identity)
        save_alerted(alerted)
        triggered += 1

    return lowest, triggered


def main() -> None:
    print("=" * 60)
    print("Azuki Spirit Listing Monitor")
    print(f"Threshold : < {THRESHOLD} ETH")
    print(f"Interval  : {CHECK_INTERVAL} seconds")
    print("Trait     : Type = Spirit")
    print("=" * 60)

    alerted = load_alerted()

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(
            "[WARN] Telegram is not configured. Alerts will only print in the terminal.\n"
            "Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID for phone notifications."
        )

    consecutive_errors = 0

    while True:
        try:
            lowest, triggered = check_once(alerted)
            consecutive_errors = 0

            if lowest is None:
                print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] No usable Spirit listing found.")
            else:
                print(
                    f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                    f"Spirit lowest: {lowest.normalize()} ETH | "
                    f"new alerts: {triggered}"
                )

        except KeyboardInterrupt:
            print("\nStopped.")
            return
        except Exception as e:
            consecutive_errors += 1
            print(f"[ERROR] {type(e).__name__}: {e}", file=sys.stderr)

            # Back off on repeated API/network errors.
            if consecutive_errors >= 3:
                time.sleep(min(CHECK_INTERVAL * 3, 300))
                continue

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
