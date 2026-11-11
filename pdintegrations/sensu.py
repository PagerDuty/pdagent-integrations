"""Sensu handler (check result JSON on stdin) -> PagerDuty event."""

import argparse
import json
import logging
import sys

from pdintegrations import events

CLIENT = "pd-sensu"

_ACTIONS = {"resolve": "resolve", "create": "trigger"}
_STATUS_SEVERITY = {1: "warning", 2: "critical"}


def build_event(integration_key, check_result, given_incident_key=None):
    """Build an event from a Sensu check result.

    https://sensuapp.org/docs/latest/reference/checks.html#check-results
    """
    details = json.loads(check_result)
    action = _ACTIONS.get(details.get("action"), "trigger")

    if given_incident_key is not None:
        incident_key = given_incident_key
    elif "client" in details and "check" in details:
        incident_key = "%s/%s" % (details["client"]["name"],
                                  details["check"]["name"])
    else:
        incident_key = details["id"]

    check = details.get("check", {})
    return events.build_event(
        routing_key=integration_key,
        action=action,
        dedup_key=incident_key,
        summary="%s : %s" % (incident_key, check.get("output", "")),
        source=details.get("client", {}).get("name", "sensu"),
        severity=_STATUS_SEVERITY.get(check.get("status"), "error"),
        details=details,
        client=CLIENT,
    )


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Send an event from Sensu to PagerDuty.")
    parser.add_argument("-k", "--integration-key", dest="integration_key",
                        required=True,
                        help="Events API v2 integration (routing) key")
    parser.add_argument("-i", "--incident-key", dest="incident_key",
                        default=None,
                        help="Specifies a custom incident key for deduplication")
    return parser.parse_args(argv)


def main(argv=None, stdin=None):
    logging.basicConfig(format="%(message)s")
    args = parse_args(argv)
    body = (stdin or sys.stdin).read()
    try:
        event = build_event(args.integration_key, body, args.incident_key)
    except (ValueError, KeyError) as e:
        print("Invalid Sensu check result (length %d): %s: %s"
              % (len(body), e.__class__.__name__, e), file=sys.stderr)
        return 1
    return events.report(events.submit(event), event["dedup_key"])


if __name__ == "__main__":
    sys.exit(main())
