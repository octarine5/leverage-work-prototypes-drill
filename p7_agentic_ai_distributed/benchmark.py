import asyncio
import time
from typing import Awaitable, Callable, Dict, List

from rich.console import Console
from rich.table import Table

from baseline import get_alerts_baseline
from mcp_durable_tool import get_alerts_durable

console = Console()
STATES = ["CA", "WA", "NY", "TX"]


async def run_many(
    fn: Callable[[str], Awaitable[str]], n: int, label: str, concurrency: int = 8
) -> Dict[str, float]:
    """Run fn n times over states with a concurrency cap."""
    start = time.time()
    ok = 0
    sem = asyncio.Semaphore(concurrency)

    async def runner(i: int) -> None:
        nonlocal ok
        state = STATES[i % len(STATES)]
        async with sem:
            try:
                await fn(state)
                ok += 1
            except Exception as exc:  # noqa: BLE001
                console.log(f"[yellow]{label} failed for {state}: {exc}")

    await asyncio.gather(*(runner(i) for i in range(n)))
    return {
        "total_s": time.time() - start,
        "ok": ok,
        "n": n,
        "ok_rate": ok / n if n else 0.0,
    }


async def main() -> None:
    n = 50
    console.print("[bold]Benchmark: completion under injected transient failures[/bold]")
    console.print(
        "Note: Durable version needs Temporal server + worker running. "
        "Activity failure injection controlled via FAIL_PROB env var."
    )

    base = await run_many(get_alerts_baseline, n, label="baseline")
    dura = await run_many(get_alerts_durable, n, label="durable")

    table = Table(title="Baseline vs Durable Tool (higher OK% is better)")
    table.add_column("Variant")
    table.add_column("OK", justify="right")
    table.add_column("N", justify="right")
    table.add_column("OK%", justify="right")
    table.add_column("Total(s)", justify="right")
    table.add_row(
        "Baseline",
        str(base["ok"]),
        str(base["n"]),
        f"{base['ok_rate']*100:0.1f}",
        f"{base['total_s']:0.2f}",
    )
    table.add_row(
        "DurableTool",
        str(dura["ok"]),
        str(dura["n"]),
        f"{dura['ok_rate']*100:0.1f}",
        f"{dura['total_s']:0.2f}",
    )
    console.print()
    console.print(table)
    console.print(
        "\nInterpretation: durable variant should keep completing under transient failures "
        "thanks to activity retries/backoff and workflow history replay."
    )


if __name__ == "__main__":
    asyncio.run(main())
