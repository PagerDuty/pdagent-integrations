"""Zabbix media-type script -> PagerDuty event.

Usage: pd-zabbix <integration key> <trigger|resolve> <message body>

The body MUST be in this format:

    name:{TRIGGER.NAME}
    id:{TRIGGER.ID}
    status:{TRIGGER.STATUS}
    hostname:{HOSTNAME}
    ip:{IPADDRESS}
    value:{TRIGGER.VALUE}
    event_id:{EVENT.ID}
    severity:{TRIGGER.SEVERITY}
"""

import logging
import sys

from pdintegrations import events

CLIENT = "pd-zabbix"

_SEVERITY = {
    "not classified": "info",
    "information": "info",
    "warning": "warning",
    "average": "warning",
    "high": "error",
    "disaster": "critical",
}


def parse_body(body_str):
    body = {}
    key = None
    for line in body_str.strip().split("\n"):
        keyval = line.strip().split(":", 1)
        if len(keyval) == 2:
            key, val = keyval
            body[key] = val
        elif key is not None:
            # Continuation of the previous line
            body[key] += keyval[0]
        else:
            body[keyval[0]] = keyval[0]
    return body


def build_event(service_key, message_type, details):
    # Zabbix sends a "trigger" with "NOTE: Escalation cancelled" if the host,
    # trigger or action gets disabled. Turn that into a resolve.
    # https://www.zabbix.com/documentation/3.2/manual/config/notifications/action/escalations
    if (message_type == "trigger" and "NOTE" in details
            and "Escalation cancelled" in details["NOTE"]):
        message_type = "resolve"
        details["NOTE"] += (
            " (converted from trigger to resolve by pdagent integration)")

    # De-dup key: trigger id + host name, unless Zabbix supplies one. Also
    # matches resolve messages to their trigger.
    incident_key = "%s-%s" % (details["id"], details["hostname"])
    if details.get("incident_key"):
        incident_key = details["incident_key"]

    description = "%s : %s for %s" % (
        details["name"], details["status"], details["hostname"])

    url = details.get("url", "")
    return events.build_event(
        routing_key=service_key,
        action=message_type,
        dedup_key=incident_key,
        summary=description,
        source=details["hostname"],
        severity=_SEVERITY.get(details.get("severity", "").strip().lower(),
                               "error"),
        details=details,
        client="Zabbix" if url else CLIENT,
        client_url=url,
    )


def main(argv=None):
    logging.basicConfig(format="%(message)s")
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 3:
        print("Usage: pd-zabbix <integration key> <trigger|resolve> <body>",
              file=sys.stderr)
        return 2
    service_key, message_type, body = argv
    try:
        event = build_event(service_key, message_type, parse_body(body))
    except (KeyError, ValueError) as e:
        print("Invalid Zabbix message (%s: %s)" % (e.__class__.__name__, e),
              file=sys.stderr)
        return 1
    return events.report(events.submit(event), event["dedup_key"])


if __name__ == "__main__":
    sys.exit(main())
