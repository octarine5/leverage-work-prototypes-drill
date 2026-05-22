from typing import Optional

from temporalio.client import Client, WorkflowHandle

_temporal_client: Optional[Client] = None


async def get_temporal_client() -> Client:
    """Connect once to the Temporal server (localhost:7233)."""
    global _temporal_client
    if _temporal_client is None:
        _temporal_client = await Client.connect("localhost:7233")
    return _temporal_client


async def get_alerts_durable(state: str) -> str:
    """Durable tool: StartWorkflow first, then await the result."""
    client = await get_temporal_client()
    handle: WorkflowHandle = await client.start_workflow(
        "GetAlertsWorkflow",
        state,
        id=f"alerts-{state.lower()}",
        task_queue="weather-task-queue",
    )
    return await handle.result()
