from datetime import timedelta
from temporalio import workflow
from temporalio.common import RetryPolicy

from alerts import format_alerts

NWS_API_BASE = "https://api.weather.gov"

retry_policy = RetryPolicy(
    maximum_attempts=0,  # infinite retries
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(minutes=1),
    backoff_coefficient=2.0,
)


@workflow.defn
class GetAlertsWorkflow:
    @workflow.run
    async def run(self, state: str) -> str:
        url = f"{NWS_API_BASE}/alerts/active/area/{state}"
        data = await workflow.execute_activity(
            "make_nws_request",
            url,
            schedule_to_close_timeout=timedelta(seconds=40),
            retry_policy=retry_policy,
        )
        return format_alerts(data)
