"""Screen one pasted Grafana-format sample, not an authenticated webhook."""
import json

from .fixtures import ALERT_ENVIRONMENT, ALERT_RULE, CASES, Proposal, propose

MAX_ALERT_BYTES = 16_384


class MalformedAlert(ValueError):
    """The pasted data is not unambiguous UTF-8 JSON."""


def unique_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise MalformedAlert("Repeated JSON key")
        value[key] = item
    return value


def invalid_constant(_value):
    raise MalformedAlert("Invalid JSON constant")


def parse_import(raw: bytearray) -> Proposal:
    try:
        payload = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object, parse_constant=invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise MalformedAlert("Paste a valid UTF-8 JSON alert without duplicate keys") from exc
    if not isinstance(payload, dict) or payload.get("status") != "firing":
        raise ValueError("Import a notification with status firing")
    truncated = payload.get("truncatedAlerts", 0)
    alerts = payload.get("alerts")
    if type(truncated) is not int or truncated != 0 or not isinstance(alerts, list) or len(alerts) != 1:
        raise ValueError("Import exactly one untruncated demo alert")
    alert = alerts[0]
    if not isinstance(alert, dict) or alert.get("status") != "firing":
        raise ValueError("The alert itself must have status firing")
    labels = alert.get("labels")
    if (not isinstance(labels, dict) or labels.get("alertname") != ALERT_RULE
            or labels.get("environment") != ALERT_ENVIRONMENT):
        raise ValueError("This console accepts only the PatchTrial demo alert rule and environment")
    for case in CASES.values():
        if case.id == "control" or (labels.get("activation_id"), labels.get("customer_id")) != (case.activation_id, case.customer_id):
            continue
        fingerprint = alert.get("fingerprint")
        if not isinstance(fingerprint, str):
            raise ValueError("The demo alert must include a fingerprint")
        return propose(case.id, alert_fingerprint=fingerprint)
    raise ValueError("Activation and customer labels must match a supported failed demo case")


def example_notification():
    case = CASES["nova"]
    return {
        "status": "firing",
        "truncatedAlerts": 0,
        "alerts": [{
            "status": "firing", "fingerprint": "8a75bb49fa8629d1",
            "labels": {"alertname": ALERT_RULE, "environment": ALERT_ENVIRONMENT,
                       "activation_id": case.activation_id, "customer_id": case.customer_id},
            "annotations": {"summary": "Synthetic notification: a demo workspace is missing after activation."},
        }],
    }
