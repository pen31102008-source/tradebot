import asyncio
import math
import time
from datetime import datetime, timezone

import httpx

from .config import settings
from .models import Pair

_RUGCHECK_CACHE: dict[str, tuple[float, dict]] = {}
_RUGCHECK_TTL_SECONDS = 600
_DEXSCREENER_CONCURRENCY = 6


def _number(value, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _token_side(pair_data: dict, mint_address: str) -> dict | None:
    """Return the base/quote token matching the requested mint, never the other side."""
    base = pair_data.get("baseToken")
    quote = pair_data.get("quoteToken")
    if isinstance(base, dict) and base.get("address") == mint_address:
        return base
    if isinstance(quote, dict) and quote.get("address") == mint_address:
        return quote
    return None


def _token_price_data(pair_data: dict, mint_address: str) -> tuple[float, float, float, bool]:
    """Return USD price, 1h/24h changes and whether price momentum is available."""
    base = pair_data.get("baseToken") or {}
    quote = pair_data.get("quoteToken") or {}
    if isinstance(base, dict) and base.get("address") == mint_address:
        changes = pair_data.get("priceChange") or {}
        momentum_available = changes.get("h1") is not None and changes.get("h24") is not None
        return (
            _number(pair_data.get("priceUsd")),
            _number(changes.get("h1")),
            _number(changes.get("h24")),
            momentum_available,
        )
    if isinstance(quote, dict) and quote.get("address") == mint_address:
        base_price_usd = _number(pair_data.get("priceUsd"))
        base_price_in_quote = _number(pair_data.get("priceNative"))
        quote_price_usd = base_price_usd / base_price_in_quote if base_price_in_quote > 0 else 0.0
        return quote_price_usd, 0.0, 0.0, False
    return 0.0, 0.0, 0.0, False


def _collect_solana_addresses(profiles: list, limit: int, extra_addresses: list[str] | None = None) -> list[str]:
    profile_addresses = list(dict.fromkeys(
        profile.get("tokenAddress")
        for profile in profiles
        if isinstance(profile, dict)
        and profile.get("chainId") == "solana"
        and isinstance(profile.get("tokenAddress"), str)
        and profile.get("tokenAddress")
    ))[:max(1, limit)]
    addresses = list(profile_addresses)
    seen = set(addresses)
    for address in (extra_addresses or [])[:100]:
        if isinstance(address, str) and address and address not in seen:
            addresses.append(address)
            seen.add(address)
    return addresses


def paper_eligibility_reasons(pair: Pair) -> list[str]:
    reasons = []
    if pair.liquidity_usd < 10000:
        reasons.append("Низкая ликвидность")
    if pair.volume_24h_usd < 5000:
        reasons.append("Низкий объём за 24 ч")
    if pair.score < 55:
        reasons.append("Score ниже 55")
    if pair.risk_blocked:
        reasons.append("Заблокирован риск-фильтром")
    if pair.price_usd <= 0:
        reasons.append("Нет корректной цены")
    if pair.rugcheck_score is None:
        reasons.append("Нет оценки RugCheck")
    if not pair.holder_data_available:
        reasons.append("Нет данных о держателях")
    if pair.mint_authority_active is not False:
        reasons.append("Mint authority активен или неизвестен")
    if pair.freeze_authority_active is not False:
        reasons.append("Freeze authority активен или неизвестен")
    if pair.lp_locked_pct is None:
        reasons.append("Нет данных о блокировке LP")
    return reasons



def paper_entry_reasons(pair: Pair) -> list[str]:
    """Conservative entry gate; missing momentum/flow data is a rejection, not a pass."""
    reasons = paper_eligibility_reasons(pair)
    age = getattr(pair, "token_age_hours", None)
    if age is None or age < 2:
        reasons.append("Токен слишком новый или возраст неизвестен")
    change_1h = _number(getattr(pair, "change_1h_pct", None), -999)
    change_24h = _number(getattr(pair, "change_24h_pct", None), -999)
    if not 0.5 <= change_1h <= 12:
        reasons.append("Нет умеренного положительного импульса за 1 ч")
    if not -5 <= change_24h <= 45:
        reasons.append("Суточный импульс слабый или перегретый")
    buys_1h = getattr(pair, "buys_1h", None)
    sells_1h = getattr(pair, "sells_1h", None)
    if buys_1h is None or sells_1h is None or buys_1h < 5 or buys_1h <= sells_1h:
        reasons.append("Покупки за 1 ч не подтверждают спрос")
    if pair.liquidity_usd < 20000:
        reasons.append("Для входа нужна ликвидность от $20 000")
    if pair.volume_24h_usd < 10000:
        reasons.append("Для входа нужен суточный объём от $10 000")
    if pair.liquidity_usd > 0 and pair.volume_24h_usd / pair.liquidity_usd < 0.25:
        reasons.append("Недостаточный оборот относительно ликвидности")
    if pair.score < 65:
        reasons.append("Итоговый score ниже 65")
    return list(dict.fromkeys(reasons))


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
    raw_score = report.get("score_normalised", report.get("score_normalized"))
    parsed_score = _number(raw_score, -1) if raw_score is not None else -1
    pair.rugcheck_score = int(parsed_score) if 0 <= parsed_score <= 100 else None
    if pair.rugcheck_score is not None:
        pair.score += max(0, 100 - pair.rugcheck_score) * 0.25
        if pair.rugcheck_score >= 60:
            pair.risk_blocked = True
            pair.risk_flags.append("RugCheck normalized risk score is high")
    else:
        pair.score += 12.5
        pair.risk_flags.append("RugCheck risk score unavailable")

    risks = report.get("risks") or []
    if isinstance(risks, list):
        for risk in risks:
            if not isinstance(risk, dict):
                continue
            name = str(risk.get("name") or "RugCheck risk")
            level = str(risk.get("level") or "").lower()
            pair.risk_flags.append(f"RugCheck: {name}")
            if level in {"danger", "critical", "high"}:
                pair.risk_blocked = True
                pair.score -= 18
            elif level in {"warn", "warning", "medium"}:
                pair.score -= 5

    holders = report.get("topHolders") or []
    if isinstance(holders, list) and holders:
        shares = [
            max(0.0, min(100.0, _number(holder.get("pct"), -1)))
            for holder in holders
            if isinstance(holder, dict) and holder.get("pct") is not None
        ]
        if shares:
            pair.top10_holder_pct = sum(sorted(shares, reverse=True)[:10])
            pair.holder_data_available = True
            pair.score += max(0, 10 - pair.top10_holder_pct * 0.1)
        if pair.top10_holder_pct is not None and pair.top10_holder_pct >= 70:
            pair.risk_blocked = True
            pair.score -= 20
            pair.risk_flags.append("top 10 holders control at least 70%")
        elif pair.top10_holder_pct is not None and pair.top10_holder_pct >= 50:
            pair.score -= 14
            pair.risk_flags.append("high top 10 holder concentration")
        elif pair.top10_holder_pct is not None and pair.top10_holder_pct >= 35:
            pair.score -= 7
            pair.risk_flags.append("moderate holder concentration")

    lp_locked = report.get("lpLockedPct")
    if lp_locked is not None:
        parsed_lp_locked = _number(lp_locked, -1)
        pair.lp_locked_pct = max(0.0, min(100.0, parsed_lp_locked)) if parsed_lp_locked >= 0 else None
        if pair.lp_locked_pct is not None:
            pair.score += max(0, min(10, pair.lp_locked_pct * 0.1))
            if pair.lp_locked_pct < 20:
                pair.risk_blocked = True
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
    if not isinstance(token, dict):
        token = {}
    mint_authority = report.get("mintAuthority") if "mintAuthority" in report else token.get("mintAuthority")
    freeze_authority = report.get("freezeAuthority") if "freezeAuthority" in report else token.get("freezeAuthority")
    has_mint_authority = "mintAuthority" in report or "mintAuthority" in token
    has_freeze_authority = "freezeAuthority" in report or "freezeAuthority" in token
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

    full_report: dict | None = None
    summary_report: dict | None = None
    try:
        response = await client.get(
            f"https://api.rugcheck.xyz/v1/tokens/{address}/report",
            params={"cacheOnly": "true"},
        )
        if response.status_code == 200:
            payload = response.json()
            if isinstance(payload, dict):
                full_report = payload
    except (httpx.HTTPError, ValueError):
        pass

    try:
        response = await client.get(
            f"https://api.rugcheck.xyz/v1/tokens/{address}/report/summary",
            params={"cacheOnly": "true"},
        )
        if response.status_code == 200:
            payload = response.json()
            if isinstance(payload, dict):
                summary_report = payload
    except (httpx.HTTPError, ValueError):
        pass

    if full_report is None and summary_report is None:
        return None

    # The full report carries holder and authority details; the summary is the
    # documented source for normalized risk score and LP-lock percentage.
    merged = dict(full_report or {})
    for key, value in (summary_report or {}).items():
        if key not in merged or merged[key] is None or merged[key] == []:
            merged[key] = value
    _RUGCHECK_CACHE[address] = (now, merged)
    return merged


async def _fetch_token_pairs(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    address: str,
) -> list[tuple[str, dict]]:
    async with semaphore:
        try:
            response = await client.get(f"https://api.dexscreener.com/token-pairs/v1/solana/{address}")
            if response.status_code != 200:
                return []
            payload = response.json()
            if not isinstance(payload, list):
                return []
            return [(address, item) for item in payload if isinstance(item, dict)]
        except (httpx.HTTPError, ValueError):
            return []


async def discover_solana_pairs(limit: int = 30, extra_addresses: list[str] | None = None) -> list[Pair]:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get("https://api.dexscreener.com/token-profiles/latest/v1")
        response.raise_for_status()
        profiles = response.json()
        if not isinstance(profiles, list):
            raise ValueError("DexScreener token profile response is not a list")

        addresses = _collect_solana_addresses(profiles, limit, extra_addresses)

        semaphore = asyncio.Semaphore(_DEXSCREENER_CONCURRENCY)
        batches = await asyncio.gather(
            *(_fetch_token_pairs(client, semaphore, address) for address in addresses)
        )

        best_by_address: dict[str, tuple[int, Pair]] = {}
        now_ms = datetime.now(timezone.utc).timestamp() * 1000
        for batch in batches:
            for requested_address, item in batch:
                token = _token_side(item, requested_address)
                if token is None:
                    continue
                try:
                    price, change_1h, change_24h, momentum_available = _token_price_data(item, requested_address)
                    is_base_side = (item.get("baseToken") or {}).get("address") == requested_address
                    liquidity = _number((item.get("liquidity") or {}).get("usd"))
                    volume = _number((item.get("volume") or {}).get("h24"))
                    created = _number(item.get("pairCreatedAt"), -1)
                    age_hours = max(0, (now_ms - created) / 3600000) if created > 0 else None

                    pair = Pair(
                        address=requested_address,
                        symbol=str(token.get("symbol") or "?")[:32],
                        name=str(token.get("name") or "Unknown")[:128],
                        price_usd=price,
                        liquidity_usd=liquidity,
                        volume_24h_usd=volume,
                        change_1h_pct=change_1h,
                        change_24h_pct=change_24h,
                        buys_1h=int(_number(((item.get("txns") or {}).get("h1") or {}).get("buys"))),
                        sells_1h=int(_number(((item.get("txns") or {}).get("h1") or {}).get("sells"))),
                        buys_24h=int(_number(((item.get("txns") or {}).get("h24") or {}).get("buys"))),
                        sells_24h=int(_number(((item.get("txns") or {}).get("h24") or {}).get("sells"))),
                        token_age_hours=round(age_hours, 2) if age_hours is not None else None,
                        pair_url=item.get("url"),
                    )
                    pair.score = _base_score(pair)
                    if not momentum_available:
                        pair.risk_blocked = True
                        pair.risk_flags.append("price momentum data unavailable")
                    if liquidity < 10000:
                        pair.risk_flags.append("low liquidity")
                    if volume < 5000:
                        pair.risk_flags.append("low volume")
                    if change_1h > 25 or change_24h > 100:
                        pair.risk_blocked = True
                        pair.risk_flags.append("rapid price pump")
                        pair.score -= 10
                    if change_24h < -50:
                        pair.risk_blocked = True
                        pair.risk_flags.append("severe 24h price drop")
                        pair.score -= 10

                    priority = 1 if is_base_side else 0
                    previous = best_by_address.get(requested_address)
                    if (
                        previous is None
                        or priority > previous[0]
                        or (priority == previous[0] and pair.liquidity_usd > previous[1].liquidity_usd)
                    ):
                        best_by_address[requested_address] = (priority, pair)
                except (TypeError, ValueError, AttributeError):
                    continue

        results = [selected[1] for selected in best_by_address.values()]
        candidates = sorted(results, key=lambda pair: pair.liquidity_usd, reverse=True)[:12]
        if settings.rugcheck_enabled:
            checked_addresses: set[str] = set()
            for pair in candidates:
                report = await _rugcheck_report(client, pair.address)
                if report is None:
                    pair.score -= 5
                    pair.risk_flags.append("RugCheck data unavailable")
                    continue
                checked_addresses.add(pair.address)
                _apply_rugcheck(pair, report)
            for pair in results:
                if pair.address not in checked_addresses:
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
        return sorted(results, key=lambda pair: pair.score, reverse=True)
