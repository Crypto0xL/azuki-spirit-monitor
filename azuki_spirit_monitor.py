#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import json
import os
import sys
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import requests

OPENSEA_BASE = "https://api.opensea.io/api/v2"
COLLECTION_SLUG = "azuki"
AZUKI_CONTRACT = "0xed5af388653567af2f388e6224dc7c4b3241c544"

SPIRIT_TRAITS = [{"traitType": "Type", "value": "Spirit"}]
WATCH_TOKEN_IDS = ["9904", "1850"]

THRESHOLD = Decimal(os.getenv("PRICE_THRESHOLD_ETH", "100"))
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL_SECONDS", "60"))

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
OPENSEA_API_KEY = os.getenv("OPENSEA_API_KEY", "").strip()

STATE_FILE = Path(__file__).with_name("azuki_alerted.json")


def headers() -> Dict[str, str]:
    if not OPENSEA_API_KEY:
        raise RuntimeError("OPENSEA_API_KEY is not configured.")
    return {"x-api-key": OPENSEA_API_KEY, "accept": "application/json"}


def load_alerted() -> set[str]:
    if not STATE_FILE.exists():
        return set()
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return set(data if isinstance(data, list) else [])
    except Exception:
        return set()


def save_alerted(alerted: set[str]) -> None:
    STATE_FILE.write_text(
        json.dumps(list(alerted)[-5000:], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def send_telegram(text: str) -> None:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("\n[ALERT - Telegram not configured]\n" + text + "\n")
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "disable_web_page_preview": False,
        },
        timeout=20,
    )
    r.raise_for_status()


def extract_price_eth(listing: Dict[str, Any]) -> Optional[Decimal]:
    current = (listing.get("price") or {}).get("current") or {}
    currency = str(current.get("currency", "")).upper()
    if currency and currency not in {"ETH", "WETH"}:
        return None

    raw = current.get("value")
    decimals = current.get("decimals", 18)
    if raw is None:
        return None

    try:
        raw_d = Decimal(str(raw))
        dec_i = int(decimals)
        if isinstance(raw, str) and "." in raw and raw_d < Decimal("1000000"):
            return raw_d
        return raw_d / (Decimal(10) ** dec_i)
    except (InvalidOperation, ValueError, TypeError):
        return None


def extract_token_id(listing: Dict[str, Any]) -> Optional[str]:
    for key in ("token_id", "identifier"):
        value = listing.get(key)
        if value is not None:
            return str(value)

    protocol = listing.get("protocol_data") or {}
    params = protocol.get("parameters") or {}
    for item in params.get("offer", []) or []:
        identifier = item.get("identifierOrCriteria")
        if identifier is not None:
            try:
                return str(int(identifier))
            except Exception:
                return str(identifier)
    return None


def listing_identity(
    listing: Dict[str, Any], token_id: Optional[str], price: Decimal
) -> str:
    order_hash = listing.get("order_hash") or listing.get("orderHash")
    if order_hash:
        return str(order_hash)

    protocol = listing.get("protocol_data") or {}
    params = protocol.get("parameters") or {}
    return f"{token_id or 'unknown'}:{price}:{params.get('offerer','')}:{params.get('salt','')}"


def opensea_url(token_id: str) -> str:
    return f"https://opensea.io/assets/ethereum/{AZUKI_CONTRACT}/{token_id}"


def fetch_spirit_listings(limit: int = 50) -> list[Dict[str, Any]]:
    url = f"{OPENSEA_BASE}/listings/collection/{COLLECTION_SLUG}/best"
    params = {
        "limit": limit,
        "include_private_listings": "false",
        "traits": json.dumps(SPIRIT_TRAITS, separators=(",", ":")),
    }
    r = requests.get(url, params=params, headers=headers(), timeout=30)
    r.raise_for_status()
    data = r.json()
    listings = data.get("listings", [])
    return listings if isinstance(listings, list) else []


def fetch_best_listing_for_token(token_id: str) -> Optional[Dict[str, Any]]:
    url = (
        f"{OPENSEA_BASE}/listings/collection/"
        f"{COLLECTION_SLUG}/nfts/{token_id}/best"
    )
    r = requests.get(
        url,
        params={"include_private_listings": "false"},
        headers=headers(),
        timeout=30,
    )

    if r.status_code == 404:
        return None

    r.raise_for_status()
    data = r.json()

    if isinstance(data, dict):
        if isinstance(data.get("listing"), dict):
            return data["listing"]
        if isinstance(data.get("order"), dict):
            return data["order"]
        if "price" in data or "protocol_data" in data or "order_hash" in data:
            return data

    return None


def alert_listing(
    listing: Dict[str, Any],
    token_id: str,
    label: str,
    alerted: set[str],
) -> bool:
    price = extract_price_eth(listing)
    if price is None or price >= THRESHOLD:
        return False

    identity = listing_identity(listing, token_id, price)
    if identity in alerted:
        return False

    send_telegram(
        "🚨 AZUKI 低价挂单提醒！\n\n"
        f"监控：{label}\n"
        f"NFT：Azuki #{token_id}\n"
        f"挂售价：{price.normalize()} ETH\n"
        f"提醒线：< {THRESHOLD.normalize()} ETH\n\n"
        f"OpenSea：{opensea_url(token_id)}\n\n"
        "⚠️ 下单前请重新核对 NFT、价格、卖家与交易签名。"
    )

    alerted.add(identity)
    save_alerted(alerted)
    return True


def check_spirits(alerted: set[str]) -> Tuple[Optional[Decimal], int]:
    listings = fetch_spirit_listings(limit=50)
    lowest: Optional[Decimal] = None
    triggered = 0

    for listing in listings:
        price = extract_price_eth(listing)
        if price is None:
            continue

        if lowest is None or price < lowest:
            lowest = price

        if price >= THRESHOLD:
            continue

        token_id = extract_token_id(listing)
        if not token_id:
            continue

        identity = listing_identity(listing, token_id, price)
        if identity in alerted:
            continue

        send_telegram(
            "🚨 AZUKI SPIRIT 低价挂单！\n\n"
            f"NFT：Azuki #{token_id}\n"
            f"挂售价：{price.normalize()} ETH\n"
            f"提醒线：< {THRESHOLD.normalize()} ETH\n\n"
            f"OpenSea：{opensea_url(token_id)}\n\n"
            "⚠️ 下单前请重新核对 NFT、价格、卖家与交易签名。"
        )

        alerted.add(identity)
        save_alerted(alerted)
        triggered += 1

    return lowest, triggered


def check_specific_tokens(
    alerted: set[str],
) -> Tuple[int, Dict[str, Optional[Decimal]]]:
    triggered = 0
    prices: Dict[str, Optional[Decimal]] = {}

    for token_id in WATCH_TOKEN_IDS:
        listing = fetch_best_listing_for_token(token_id)

        if listing is None:
            prices[token_id] = None
            continue

        price = extract_price_eth(listing)
        prices[token_id] = price

        if price is None:
            continue

        if alert_listing(
            listing,
            token_id,
            f"重点监控 Azuki #{token_id}",
            alerted,
        ):
            triggered += 1

    return triggered, prices


def main() -> None:
    print("=" * 64)
    print("Azuki Listing Monitor")
    print(f"Threshold : < {THRESHOLD} ETH")
    print(f"Interval  : {CHECK_INTERVAL} seconds")
    print("Spirit    : Type = Spirit")
    print(f"Watch IDs : {', '.join('#' + x for x in WATCH_TOKEN_IDS)}")
    print("=" * 64)

    alerted = load_alerted()
    consecutive_errors = 0

    while True:
        try:
            spirit_lowest, spirit_alerts = check_spirits(alerted)
            token_alerts, token_prices = check_specific_tokens(alerted)
            consecutive_errors = 0

            spirit_text = (
                f"{spirit_lowest.normalize()} ETH"
                if spirit_lowest is not None else "none"
            )
            watched_text = " | ".join(
                f"#{token_id}: "
                + (f"{price.normalize()} ETH" if price is not None else "not listed")
                for token_id, price in token_prices.items()
            )

            print(
                f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                f"Spirit lowest: {spirit_text} | "
                f"{watched_text} | "
                f"new alerts: {spirit_alerts + token_alerts}"
            )

        except KeyboardInterrupt:
            print("\nStopped.")
            return
        except Exception as e:
            consecutive_errors += 1
            print(f"[ERROR] {type(e).__name__}: {e}", file=sys.stderr)
            if consecutive_errors >= 3:
                time.sleep(min(CHECK_INTERVAL * 3, 300))
                continue

        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()
