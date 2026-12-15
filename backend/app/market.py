import httpx
from .models import Pair

async def discover_solana_pairs(limit: int = 30) -> list[Pair]:
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get("https://api.dexscreener.com/token-profiles/latest/v1")
        response.raise_for_status()
        profiles = response.json()
        addresses = [p.get("tokenAddress") for p in profiles if p.get("chainId") == "solana" and p.get("tokenAddress")][:limit]
        results: list[Pair] = []
        for address in addresses:
            r = await client.get(f"https://api.dexscreener.com/token-pairs/v1/solana/{address}")
            if r.status_code != 200: continue
            for item in r.json()[:2]:
                try:
                    price = float(item.get("priceUsd") or 0)
                    liq = float((item.get("liquidity") or {}).get("usd") or 0)
                    vol = float((item.get("volume") or {}).get("h24") or 0)
                    change = float((item.get("priceChange") or {}).get("h1") or 0)
                    flags = []
                    if liq < 10000: flags.append("low liquidity")
                    if vol < 5000: flags.append("low volume")
                    if change > 25: flags.append("rapid 1h pump")
                    score = max(0, min(100, 50 + min(liq/1000, 20) + min(vol/2000, 20) - len(flags)*15))
                    results.append(Pair(address=item.get("baseToken", {}).get("address", address), symbol=item.get("baseToken", {}).get("symbol", "?"), name=item.get("baseToken", {}).get("name", "Unknown"), price_usd=price, liquidity_usd=liq, volume_24h_usd=vol, change_1h_pct=change, pair_url=item.get("url"), score=score, risk_flags=flags))
                except (TypeError, ValueError):
                    continue
        return results
