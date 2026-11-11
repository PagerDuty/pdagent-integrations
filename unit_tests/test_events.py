import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

from pdintegrations import events


def http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(b""))


class BuildEventTest(unittest.TestCase):
    def test_trigger_has_payload(self):
        ev = events.build_event("K", "trigger", "dk", "sum", "host1",
                                "critical", {"a": 1}, client="c")
        self.assertEqual(ev["routing_key"], "K")
        self.assertEqual(ev["event_action"], "trigger")
        self.assertEqual(ev["dedup_key"], "dk")
        self.assertEqual(ev["client"], "c")
        self.assertEqual(ev["payload"], {
            "summary": "sum", "source": "host1", "severity": "critical",
            "custom_details": {"a": 1}})

    def test_resolve_has_no_payload(self):
        ev = events.build_event("K", "resolve", "dk")
        self.assertNotIn("payload", ev)

    def test_invalid_action(self):
        with self.assertRaises(ValueError):
            events.build_event("K", "explode", "dk")

    def test_bad_severity_falls_back(self):
        ev = events.build_event("K", "trigger", "dk", "s", "h", "bogus")
        self.assertEqual(ev["payload"]["severity"], "error")

    def test_summary_truncated(self):
        ev = events.build_event("K", "trigger", "dk", "x" * 5000, "h")
        self.assertEqual(len(ev["payload"]["summary"]), events.MAX_SUMMARY)

    def test_long_dedup_key_is_deterministic_and_bounded(self):
        k = "k" * 400
        a, b = events.normalize_dedup_key(k), events.normalize_dedup_key(k)
        self.assertEqual(a, b)
        self.assertLessEqual(len(a), events.MAX_DEDUP_KEY)
        self.assertNotEqual(a, events.normalize_dedup_key("k" * 399 + "z"))


class SendEventTest(unittest.TestCase):
    def _send(self, side_effect):
        with mock.patch("urllib.request.urlopen", side_effect=side_effect):
            return events.send_event({"x": 1})

    def test_success(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value = ok
        self.assertEqual(self._send([ok]), events.SENT)

    def test_transient_http(self):
        for code in (429, 500, 503):
            self.assertEqual(self._send(http_error(code)), events.RETRY)

    def test_permanent_http(self):
        for code in (400, 401, 403):
            self.assertEqual(self._send(http_error(code)), events.DROPPED)

    def test_network_error(self):
        self.assertEqual(self._send(urllib.error.URLError("down")),
                         events.RETRY)
        self.assertEqual(self._send(TimeoutError()), events.RETRY)


class SpoolTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = os.path.join(self.tmp.name, "spool")
        self.addCleanup(self.tmp.cleanup)

    def _load(self, name):
        with open(os.path.join(self.dir, name)) as f:
            return json.load(f)

    def spooled(self):
        return [self._load(n)
                for n in sorted(os.listdir(self.dir)) if n.endswith(".json")]

    def test_sent_directly(self):
        with mock.patch.object(events, "send_event", return_value=events.SENT):
            self.assertEqual(events.submit({"n": 1}, self.dir), events.SENT)
        self.assertEqual(self.spooled(), [])

    def test_spooled_on_transient_failure_then_flushed_in_order(self):
        with mock.patch.object(events, "send_event", return_value=events.RETRY):
            self.assertEqual(events.submit({"n": 1}, self.dir), events.SPOOLED)
            self.assertEqual(events.submit({"n": 2}, self.dir), events.SPOOLED)
        self.assertEqual(self.spooled(), [{"n": 1}, {"n": 2}])

        sent = []

        def ok(ev, url=None, timeout=None):
            sent.append(ev)
            return events.SENT

        with mock.patch.object(events, "send_event", side_effect=ok):
            self.assertEqual(events.submit({"n": 3}, self.dir), events.SENT)
        self.assertEqual(sent, [{"n": 1}, {"n": 2}, {"n": 3}])
        self.assertEqual(self.spooled(), [])

    def test_new_event_queues_behind_blocked_spool(self):
        with mock.patch.object(events, "send_event", return_value=events.RETRY):
            events.submit({"n": 1}, self.dir)
            self.assertEqual(events.submit({"n": 2}, self.dir), events.SPOOLED)
        self.assertEqual(self.spooled(), [{"n": 1}, {"n": 2}])

    def test_dropped_not_spooled(self):
        with mock.patch.object(events, "send_event",
                               return_value=events.DROPPED):
            self.assertEqual(events.submit({"n": 1}, self.dir), events.DROPPED)
        self.assertEqual(self.spooled(), [])

    def test_unreadable_spool_file_is_set_aside(self):
        os.makedirs(self.dir)
        with open(os.path.join(self.dir, "0001.json"), "w") as f:
            f.write("not json")
        with mock.patch.object(events, "send_event", return_value=events.SENT):
            self.assertTrue(events.flush(self.dir))
        self.assertTrue(os.path.exists(os.path.join(self.dir, "0001.json.bad")))

    def test_spool_unwritable_returns_failed(self):
        blocker = os.path.join(self.tmp.name, "file")
        open(blocker, "w").close()
        with mock.patch.object(events, "send_event", return_value=events.RETRY):
            self.assertEqual(
                events.submit({"n": 1}, os.path.join(blocker, "sub")),
                events.FAILED)


if __name__ == "__main__":
    unittest.main()
