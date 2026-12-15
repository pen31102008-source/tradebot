import asyncio
import time
from datetime import datetime, timezone

import httpx
from .models import Pair
from .config import settings

_RUGCHECK_CACHE: dict[str, tuple[float, dict]] = {}
_RUGCHECK_TTL_SECONDS = 600


def _number(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _base_score(pair: Pair) -> float:
    liquidity = min(pair.liquidity_usd / 20000, 1) * 20
    volume = min(pair.volume_24h_usd / 100000, 1) * 15
    age = min((pair.token_age_hours or 0) / 24, 1) * 10
    change = pair.change_24h_pct
    if -10 <= change <= 30:
        momentum = 10
    elif -30 <= change < -10 or 30 < change <= 60:
        momentum = 5
    else:
        momentum = 0
    return liquidity + volume + age + momentum


def _apply_rugcheck(pair: Pair, report: dict) -> None:
    raw_score = report.get("score_normalised")
    pair.rugcheck_score = int(raw_score) if raw_score is not None else None
    if pair.rugcheck_score is not None:
        pair.score += max(0, 100 - min(100, pair.rugcheck_score)) * 0.25
    else:
        pair.score += 12.5
        pair.risk_flags.append("RugCheck risk score unavailable")
    risks = report.get("risks") or []
    for risk in risks:
        if not isinstance(risk, dict):
            continue
        name = str(risk.get("name") or "RugCheck risk")
        level = str(risk.get("level") or "").lower()
        pair.risk_flags.append(f"RugCheck: {name}")
        if level in {"danger", "critical"}:
            pair.risk_blocked = True
            pair.score -= 18
        elif level == "warn":
            pair.score -= 5

    holders = report.get("topHolders") or []
    if isinstance(holders, list) and holders:
        shares = sorted((_number(h.get("pct")) for h in holders if isinstance(h, dict)), reverse=True)
        pair.top10_holder_pct = sum(shares[:10])
        pair.holder_data_available = True
        pair.score += max(0, 10 - pair.top10_holder_pct * 0.1)
        if pair.top10_holder_pct >= 70:
            pair.score -= 20
            pair.risk_flags.append("top 10 holders control at least 70%")
        elif pair.top10_holder_pct >= 50:
            pair.score -= 14
            pair.risk_flags.append("high top 10 holder concentration")
        elif pair.top10_holder_pct >= 35:
            pair.score -= 7
            pair.risk_flags.append("moderate holder concentration")

    lp_locked = report.get("lpLockedPct")
    if lp_locked is not None:
        pair.lp_locked_pct = _number(lp_locked)
        pair.score += max(0, min(10, pair.lp_locked_pct * 0.1))
        if pair.lp_locked_pct < 20:
            pair.score -= 12
            pair.risk_flags.append("less than 20% of LP reported locked")
        elif pair.lp_locked_pct < 50:
            pair.score -= 6
            pair.risk_flags.append("less than 50% of LP reported locked")

    if not pair.holder_data_available:
        pair.score -= 5
        pair.risk_flags.append("holder concentration unknown")
    if pair.lp_locked_pct is None:
        pair.score -= 5
        pair.risk_flags.append("LP lock data unknown")

    token = report.get("token") or {}
    has_mint_authority = "mintAuthority" in report or "mintAuthority" in token
    has_freeze_authority = "freezeAuthority" in report or "freezeAuthority" in token
    mint_authority = report.get("mintAuthority", token.get("mintAuthority"))
    freeze_authority = report.get("freezeAuthority", token.get("freezeAuthority"))
    pair.mint_authority_active = bool(mint_authority) if has_mint_authority else None
    pair.freeze_authority_active = bool(freeze_authority) if has_freeze_authority else None
    if pair.mint_authority_active is True:
        pair.risk_blocked = True
        pair.score -= 15
        pair.risk_flags.append("mint authority is active")
    elif pair.mint_authority_active is None:
        pair.score -= 5
        pair.risk_flags.append("mint authority status unknown")
    if pair.freeze_authority_active is True:
        pair.risk_blocked = True
        pair.score -= 15
        pair.risk_flags.append("freeze authority is active")
    elif pair.freeze_authority_active is None:
        pair.score -= 5
        pair.risk_flags.append("freeze authority status unknown")


async def _rugcheck_report(client: httpx.AsyncClient, address: str) -> dict | None:
    now = time.time()
    cached = _RUGCHECK_CACHE.get(address)
    if cached and now - cached[0] < _RUGCHECK_TTL_SECONDS:
        return cached[1]
    try:
        response = await client.get(
            f"https://api.rugcheck.xyz/v1/tokens/{address}/report",
            params={"cacheOnly": "true"},
        )
        if response.status_code != 200:
            response = await client.get(f"https://api.rugcheck.xyz/v1/tokens/{address}/report/summary", params={"cacheOnly": "true"})
            if response.status_code != 200:
                return None
        report = response.json()
        if not isinstance(report, dict):
            return None
        _RUGCHECK_CACHE[address] = (now, report)
        return report
    except (httpx.HTTPError, ValueError):
        return None


async def discover_solana_pairs(limit: int = 30) -> list[Pair]:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get("https://api.dexscreener.com/token-profiles/latest/v1")
        response.raise_for_status()
        profiles = response.json()
        addresses = [p.get("tokenAddress") for p in profiles if p.get("chainId") == "solana" and p.get("tokenAddress")][:limit]
        results: list[Pair] = []
        for address in addresses:
            r = await client.get(f"https://api.dexscreener.com/token-pairs/v1/solana/{address}")
            if r.status_code != 200:
                continue
            for item in r.json()[:2]:
                try:
                    price = _number(item.get("priceUsd"))
                    liq = _number((item.get("liquidity") or {}).get("usd"))
                    vol = _number((item.get("volume") or {}).get("h24"))
                    changes = item.get("priceChange") or {}
                    change_1h = _number(changes.get("h1"))
                    change_24h = _number(changes.get("h24"))
                    created = item.get("pairCreatedAt")
                    age_hours = max(0, (datetime.now(timezone.utc).timestamp() * 1000 - _number(created)) / 3600000) if created else None
                    pair = Pair(
                        address=item.get("baseToken", {}).get("address", address),
                        symbol=item.get("baseToken", {}).get("symbol", "?"),
                        name=item.get("baseToken", {}).get("name", "Unknown"),
                        price_usd=price,
                        liquidity_usd=liq,
                        volume_24h_usd=vol,
                        change_1h_pct=change_1h,
                        change_24h_pct=change_24h,
                        token_age_hours=round(age_hours, 2) if age_hours is not None else None,
                        pair_url=item.get("url"),
                    )
                    pair.score = _base_score(pair)
                    if liq < 10000:
                        pair.risk_flags.append("low liquidity")
                    if vol < 5000:
                        pair.risk_flags.append("low volume")
                    if change_1h > 25 or change_24h > 100:
                        pair.risk_blocked = True
                        pair.risk_flags.append("rapid price pump")
                        pair.score -= 10
                    if change_24h < -50:
                        pair.risk_blocked = True
                        pair.risk_flags.append("severe 24h price drop")
                        pair.score -= 10
                    results.append(pair)
                except (TypeError, ValueError):
                    continue

        # Enrich only the most liquid candidates to respect the free provider's rate limits.
        candidates = sorted(results, key=lambda p: p.liquidity_usd, reverse=True)[:12]
        if settings.rugcheck_enabled:
            checked = set()
            for pair in candidates:
                checked.add(pair.address)
                report = await _rugcheck_report(client, pair.address)
                if report is None:
                    pair.score -= 5
                    pair.risk_flags.append("RugCheck data unavailable")
                    continue
                _apply_rugcheck(pair, report)
            for pair in results:
                if pair.address not in checked:
                    pair.score -= 5
                    pair.risk_flags.append("RugCheck not checked")
        else:
            for pair in results:
                pair.score -= 10
                pair.risk_flags.append("RugCheck enrichment disabled")
        for pair in results:
            pair.score = round(max(0, min(100, pair.score)), 1)
            pair.score_details = {
                "liquidity": round(min(pair.liquidity_usd / 20000, 1) * 20, 1),
                "volume": round(min(pair.volume_24h_usd / 100000, 1) * 15, 1),
                "age": round(min((pair.token_age_hours or 0) / 24, 1) * 10, 1),
                "rugcheck_risk": pair.rugcheck_score,
                "top10_holder_pct": pair.top10_holder_pct,
                "lp_locked_pct": pair.lp_locked_pct,
            }
        return sorted(results, key=lambda p: p.score, reverse=True)
