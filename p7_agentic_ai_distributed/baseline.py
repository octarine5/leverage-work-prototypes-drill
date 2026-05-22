import httpx

from alerts import format_alerts

NWS_API_BASE = "https://api.weather.gov"


async def get_alerts_baseline(state: str) -> str:
    """Naive tool: direct HTTP with no built-in retries/backoff."""
    url = f"{NWS_API_BASE}/alerts/active/area/{state}"
    async with httpx.AsyncClient(timeout=40.0) as client:
        response = await client.get(url)
        response.raise_for_status()
        data = response.json()
    return format_alerts(data)
