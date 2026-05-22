import os
import random
from typing import Any, Dict

import httpx

FAIL_PROB = float(os.getenv("FAIL_PROB", "0.30"))


async def make_nws_request(url: str) -> Dict[str, Any]:
    """Activity that fetches NWS alerts; optionally injects transient failures."""
    if random.random() < FAIL_PROB:
        raise RuntimeError("Injected transient failure (simulated)")

    async with httpx.AsyncClient(timeout=40.0) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.json()
