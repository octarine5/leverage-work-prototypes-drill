from typing import Any, Dict, List


def format_alerts(data: Dict[str, Any]) -> str:
    """Format NWS alert JSON into a readable string."""
    if not data or "features" not in data:
        return "Unable to fetch alerts or no alerts found."
    features: List[Dict[str, Any]] = data.get("features", [])
    if not features:
        return "No active alerts for this state."

    alerts = []
    for feature in features:
        props = feature.get("properties") or {}
        headline = str(props.get("headline") or "").strip()
        desc = str(props.get("description") or "").strip()
        if headline and desc:
            alerts.append(f"{headline}\n{desc}")
        elif headline:
            alerts.append(headline)
        elif desc:
            alerts.append(desc)
    return "\n---\n".join(alerts) if alerts else "No active alerts for this state."
