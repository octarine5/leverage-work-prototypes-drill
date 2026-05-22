import asyncio

from temporalio.client import Client
from temporalio.worker import Worker

from activities import make_nws_request
from workflows import GetAlertsWorkflow


async def main() -> None:
    client = await Client.connect("localhost:7233")
    worker = Worker(
        client,
        task_queue="weather-task-queue",
        workflows=[GetAlertsWorkflow],
        activities=[make_nws_request],
    )
    print("Worker started on task queue 'weather-task-queue'. Press Ctrl+C to exit.")
    await worker.run()


if __name__ == "__main__":
    asyncio.run(main())
