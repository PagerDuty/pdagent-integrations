import io
import json
import unittest
from unittest import mock

from pdintegrations import events, nagios, sensu, zabbix


class NagiosTest(unittest.TestCase):
    def ev(self, event_type, ntype, **fields):
        return nagios.NagiosEvent("KEY", event_type, ntype, fields).to_event()

    def test_service_trigger(self):
        e = self.ev("PROBLEM", "service", HOSTNAME="service.test.local",
                    SERVICEDESC="service=test-service", SERVICESTATE="critical")
        self.assertEqual(e["event_action"], "trigger")
        self.assertEqual(
            e["dedup_key"],
            "event_source=service;host_name=service.test.local;"
            "service_desc=service=test-service")
        self.assertEqual(
            e["payload"]["summary"],
            "SERVICEDESC=service=test-service; SERVICESTATE=critical; "
            "HOSTNAME=service.test.local")
        self.assertEqual(e["payload"]["source"], "service.test.local")
        self.assertEqual(e["payload"]["severity"], "critical")
        self.assertEqual(e["payload"]["custom_details"]["pd_nagios_object"],
                         "service")

    def test_host_recovery_is_resolve_with_same_key(self):
        t = self.ev("PROBLEM", "host", HOSTNAME="h", HOSTSTATE="DOWN")
        r = self.ev("RECOVERY", "host", HOSTNAME="h", HOSTSTATE="UP")
        self.assertEqual(r["event_action"], "resolve")
        self.assertEqual(t["dedup_key"], r["dedup_key"])
        self.assertNotIn("payload", r)

    def test_acknowledgement(self):
        e = self.ev("ACKNOWLEDGEMENT", "host", HOSTNAME="h", HOSTSTATE="DOWN")
        self.assertEqual(e["event_action"], "acknowledge")

    def test_severity_mapping(self):
        for state, sev in [("WARNING", "warning"), ("UNKNOWN", "error"),
                           ("weird", "error")]:
            e = self.ev("PROBLEM", "service", HOSTNAME="h", SERVICEDESC="s",
                        SERVICESTATE=state)
            self.assertEqual(e["payload"]["severity"], sev)

    def test_custom_incident_key(self):
        e = nagios.NagiosEvent("K", "PROBLEM", "host",
                               {"HOSTNAME": "h", "HOSTSTATE": "DOWN"},
                               incident_key="mine").to_event()
        self.assertEqual(e["dedup_key"], "mine")

    def test_missing_fields(self):
        with self.assertRaises(ValueError):
            self.ev("PROBLEM", "service", HOSTNAME="h")

    def test_main_end_to_end(self):
        with mock.patch.object(events, "submit",
                               return_value=events.SENT) as sub:
            rc = nagios.main(["-k", "K", "-t", "PROBLEM", "-n", "host",
                              "-f", "HOSTNAME=h", "-f", "HOSTSTATE=DOWN"])
        self.assertEqual(rc, 0)
        self.assertEqual(sub.call_args[0][0]["routing_key"], "K")

    def test_main_missing_fields_exits_2_not_crash(self):
        with self.assertRaises(SystemExit) as cm:
            nagios.main(["-k", "K", "-t", "PROBLEM", "-n", "service",
                         "-f", "HOSTNAME=h"])
        self.assertEqual(cm.exception.code, 2)


class SensuTest(unittest.TestCase):
    RESULT = {
        "id": "abc", "action": "create",
        "client": {"name": "web1"},
        "check": {"name": "cpu", "output": "CPU high", "status": 2},
    }

    def test_create(self):
        e = sensu.build_event("K", json.dumps(self.RESULT))
        self.assertEqual(e["event_action"], "trigger")
        self.assertEqual(e["dedup_key"], "web1/cpu")
        self.assertEqual(e["payload"]["summary"], "web1/cpu : CPU high")
        self.assertEqual(e["payload"]["source"], "web1")
        self.assertEqual(e["payload"]["severity"], "critical")

    def test_resolve(self):
        r = dict(self.RESULT, action="resolve")
        self.assertEqual(
            sensu.build_event("K", json.dumps(r))["event_action"], "resolve")

    def test_unknown_action_is_trigger(self):
        r = dict(self.RESULT, action="flapping")
        self.assertEqual(
            sensu.build_event("K", json.dumps(r))["event_action"], "trigger")

    def test_custom_key_and_id_fallback(self):
        self.assertEqual(
            sensu.build_event("K", json.dumps(self.RESULT), "mine")["dedup_key"],
            "mine")
        bare = {"id": "abc", "action": "create",
                "check": {"name": "c", "output": "o"}}
        self.assertEqual(
            sensu.build_event("K", json.dumps(bare))["dedup_key"], "abc")

    def test_main_invalid_json(self):
        rc = sensu.main(["-k", "K"], stdin=io.StringIO("{not json"))
        self.assertEqual(rc, 1)


class ZabbixTest(unittest.TestCase):
    BODY = ("name:Disk full\nid:123\nstatus:PROBLEM\nhostname:db1\n"
            "ip:10.0.0.1\nvalue:1\nevent_id:9\nseverity:Disaster\n")

    def test_parse_body_with_continuation(self):
        b = zabbix.parse_body("name:a\nmore text\nid:1")
        self.assertEqual(b["name"], "amore text")
        self.assertEqual(b["id"], "1")

    def test_trigger(self):
        e = zabbix.build_event("K", "trigger", zabbix.parse_body(self.BODY))
        self.assertEqual(e["event_action"], "trigger")
        self.assertEqual(e["dedup_key"], "123-db1")
        self.assertEqual(e["payload"]["summary"], "Disk full : PROBLEM for db1")
        self.assertEqual(e["payload"]["source"], "db1")
        self.assertEqual(e["payload"]["severity"], "critical")
        self.assertEqual(e["client"], "pd-zabbix")

    def test_escalation_cancelled_becomes_resolve(self):
        body = zabbix.parse_body(
            self.BODY + "NOTE:Escalation cancelled: host disabled")
        e = zabbix.build_event("K", "trigger", body)
        self.assertEqual(e["event_action"], "resolve")
        self.assertEqual(e["dedup_key"], "123-db1")

    def test_incident_key_and_url(self):
        body = zabbix.parse_body(
            self.BODY + "incident_key:custom\nurl:http://z/x")
        e = zabbix.build_event("K", "trigger", body)
        self.assertEqual(e["dedup_key"], "custom")
        self.assertEqual(e["client"], "Zabbix")
        self.assertEqual(e["client_url"], "http://z/x")

    def test_main_bad_usage_and_bad_body(self):
        self.assertEqual(zabbix.main(["only-one"]), 2)
        self.assertEqual(zabbix.main(["K", "trigger", "name:x"]), 1)


if __name__ == "__main__":
    unittest.main()
