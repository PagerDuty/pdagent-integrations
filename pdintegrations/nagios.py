"""Nagios (and Icinga) notification -> PagerDuty event."""

import argparse
import logging
import sys

from pdintegrations import events

CLIENT = "pd-nagios"

_SEVERITY = {
    "critical": "critical",
    "down": "critical",
    "warning": "warning",
    "unknown": "error",
    "unreachable": "error",
    "ok": "info",
    "up": "info",
}


class NagiosEvent:
    HOST_NAME = "HOSTNAME"
    HOST_STATE = "HOSTSTATE"
    SERVICE_DESCRIPTION = "SERVICEDESC"
    SERVICE_STATE = "SERVICESTATE"

    REQUIRED_FIELDS = {
        "host": {HOST_NAME, HOST_STATE},
        "service": {HOST_NAME, SERVICE_DESCRIPTION, SERVICE_STATE},
    }

    def __init__(self, service_key, event_type, notification_type, details,
                 incident_key=None):
        self._service_key = service_key
        self._event_type = event_type
        self._notification_type = notification_type
        self._details = dict(details, pd_nagios_object=notification_type)
        self._given_incident_key = incident_key

    def to_event(self):
        self._check_required_fields()
        d = self._details
        state_field = (NagiosEvent.SERVICE_STATE
                       if self._notification_type == "service"
                       else NagiosEvent.HOST_STATE)
        return events.build_event(
            routing_key=self._service_key,
            action=self._pagerduty_event_type(),
            dedup_key=self.incident_key(),
            summary=self._event_description(),
            source=d[NagiosEvent.HOST_NAME],
            severity=_SEVERITY.get(d[state_field].lower(), "error"),
            details=d,
            client=CLIENT,
        )

    def _event_description(self):
        if self._notification_type == "service":
            fields = [NagiosEvent.SERVICE_DESCRIPTION,
                      NagiosEvent.SERVICE_STATE,
                      NagiosEvent.HOST_NAME]
        else:
            fields = [NagiosEvent.HOST_NAME, NagiosEvent.HOST_STATE]
        return "; ".join("{0}={1}".format(f, self._details[f]) for f in fields)

    def incident_key(self):
        if self._given_incident_key is not None:
            return self._given_incident_key
        d = self._details
        if self._notification_type == "service":
            return "event_source=service;host_name={0};service_desc={1}".format(
                d[NagiosEvent.HOST_NAME], d[NagiosEvent.SERVICE_DESCRIPTION])
        if self._notification_type == "host":
            return "event_source=host;host_name={0}".format(
                d[NagiosEvent.HOST_NAME])
        raise ValueError("notification_type must be one of 'service' or 'host'")

    def _check_required_fields(self):
        required = NagiosEvent.REQUIRED_FIELDS[self._notification_type]
        if not required.issubset(self._details):
            raise ValueError("Missing fields for type '{0}'.  {1} required".format(
                self._notification_type, ", ".join(sorted(required))))

    def _pagerduty_event_type(self):
        return {
            "PROBLEM": "trigger",
            "ACKNOWLEDGEMENT": "acknowledge",
            "RECOVERY": "resolve",
        }[self._event_type]


def build_arg_parser():
    parser = argparse.ArgumentParser(
        description="Send an event from Nagios to PagerDuty.")
    parser.add_argument("-k", "--service-key", dest="service_key",
                        required=True,
                        help="Events API v2 integration (routing) key")
    parser.add_argument("-t", "--event-type", dest="event_type", required=True,
                        help="Event type",
                        choices=["PROBLEM", "ACKNOWLEDGEMENT", "RECOVERY"])
    parser.add_argument("-i", "--incident-key", dest="incident_key",
                        help="Incident (dedup) key")
    parser.add_argument("-f", "--field", action="append", dest="fields",
                        help="Add given KEY=VALUE pair to the event details")
    parser.add_argument("-n", "--notification-type", dest="notification_type",
                        required=True,
                        help="Nagios notification type (host or service)",
                        choices=["service", "host"])
    return parser


def parse_fields(fields):
    if fields is None:
        return {}
    return dict(f.split("=", 1) for f in fields)


def main(argv=None):
    logging.basicConfig(format="%(message)s")
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    try:
        details = parse_fields(args.fields)
    except ValueError:
        parser.error("-f/--field values must be KEY=VALUE")
    nagios_event = NagiosEvent(args.service_key, args.event_type,
                               args.notification_type, details,
                               args.incident_key)
    try:
        event = nagios_event.to_event()
    except ValueError as e:
        parser.error(str(e))
    return events.report(events.submit(event), event["dedup_key"])


if __name__ == "__main__":
    sys.exit(main())
