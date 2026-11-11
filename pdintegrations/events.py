"""Build and deliver PagerDuty Events API v2 events (stdlib only).

Replaces the queueing/retry role of the old pdagent daemon: events that cannot
be delivered right now (network error, HTTP 429/5xx) are written to a spool
directory and re-sent, in order, by the next invocation (or by `pd-flush`).

Environment overrides:
  PDINTEG_EVENTS_URL  Events endpoint (e.g. https://events.eu.pagerduty.com/v2/enqueue)
  PDINTEG_SPOOL_DIR   Spool directory (default /var/spool/pdagent-integrations)
  PDINTEG_TIMEOUT     HTTP timeout in seconds (default 10)
"""

import hashlib
import json
import logging
import os
import time
import urllib.error
import urllib.request
import uuid
from contextlib import contextmanager

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX
    fcntl = None

DEFAULT_URL = "https://events.pagerduty.com/v2/enqueue"
DEFAULT_SPOOL_DIR = "/var/spool/pdagent-integrations"
DEFAULT_TIMEOUT = 10
MAX_SUMMARY = 1024
MAX_DEDUP_KEY = 255
EVENT_ACTIONS = ("trigger", "acknowledge", "resolve")
SEVERITIES = ("critical", "error", "warning", "info")

# Results of send_event / submit
SENT = "sent"
RETRY = "retry"      # transient failure, safe to try again later
DROPPED = "dropped"  # permanent failure (e.g. invalid routing key / payload)
SPOOLED = "spooled"  # submit(): stored for later delivery
FAILED = "failed"    # submit(): could neither send nor spool

logger = logging.getLogger("pdintegrations")


def normalize_dedup_key(key):
    """Keep dedup keys within the API limit while staying deterministic, so a
    resolve computed from the same inputs still matches its trigger."""
    key = str(key)
    if len(key) <= MAX_DEDUP_KEY:
        return key
    digest = hashlib.sha1(key.encode("utf-8")).hexdigest()
    return key[:MAX_DEDUP_KEY - len(digest) - 1] + "-" + digest


def build_event(routing_key, action, dedup_key, summary=None, source=None,
                severity="error", details=None, client=None, client_url=None):
    if action not in EVENT_ACTIONS:
        raise ValueError("event_action must be one of %s" % (EVENT_ACTIONS,))
    if severity not in SEVERITIES:
        severity = "error"
    event = {
        "routing_key": routing_key,
        "event_action": action,
        "dedup_key": normalize_dedup_key(dedup_key),
    }
    if client:
        event["client"] = client
    if client_url:
        event["client_url"] = client_url
    if action == "trigger":
        event["payload"] = {
            "summary": (summary or "(no summary)")[:MAX_SUMMARY],
            "source": source or "unknown",
            "severity": severity,
            "custom_details": details or {},
        }
    return event


def _settings():
    return (
        os.environ.get("PDINTEG_EVENTS_URL", DEFAULT_URL),
        os.environ.get("PDINTEG_SPOOL_DIR", DEFAULT_SPOOL_DIR),
        float(os.environ.get("PDINTEG_TIMEOUT", DEFAULT_TIMEOUT)),
    )


def send_event(event, url=None, timeout=None):
    """POST one event. Returns SENT, RETRY or DROPPED."""
    default_url, _, default_timeout = _settings()
    req = urllib.request.Request(
        url or default_url,
        data=json.dumps(event).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout or default_timeout):
            return SENT
    except urllib.error.HTTPError as e:
        if e.code == 429 or e.code >= 500:
            logger.warning("PagerDuty returned HTTP %s; will retry", e.code)
            return RETRY
        logger.error("PagerDuty rejected the event (HTTP %s); dropping", e.code)
        return DROPPED
    except (urllib.error.URLError, OSError) as e:
        logger.warning("Could not reach PagerDuty (%s); will retry", e)
        return RETRY


def _spool_files(spool_dir):
    try:
        return sorted(n for n in os.listdir(spool_dir) if n.endswith(".json"))
    except OSError:
        return []


def _spool(event, spool_dir):
    try:
        os.makedirs(spool_dir, exist_ok=True)
        name = "%020d-%s.json" % (time.time_ns(), uuid.uuid4().hex)
        tmp = os.path.join(spool_dir, name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(event, f)
        os.rename(tmp, os.path.join(spool_dir, name))
        return True
    except OSError as e:
        logger.error("Could not spool event in %s: %s", spool_dir, e)
        return False


@contextmanager
def _flush_lock(spool_dir):
    """Yield True if we hold the flush lock (so only one process drains the
    spool at a time and ordering is kept), else False."""
    if fcntl is None:
        yield True
        return
    try:
        os.makedirs(spool_dir, exist_ok=True)
        fh = open(os.path.join(spool_dir, ".lock"), "w")
    except OSError:
        yield True  # spool unusable anyway; don't block sending
        return
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        fh.close()


def _flush_locked(spool_dir, url, timeout):
    """Send spooled events oldest-first. Returns True if the spool is empty
    afterwards, False if it stopped on a transient failure."""
    for name in _spool_files(spool_dir):
        path = os.path.join(spool_dir, name)
        try:
            with open(path) as f:
                event = json.load(f)
        except (OSError, ValueError) as e:
            logger.error("Unreadable spooled event %s (%s); setting aside", name, e)
            try:
                os.rename(path, path + ".bad")
            except OSError:
                pass
            continue
        result = send_event(event, url, timeout)
        if result == RETRY:
            return False
        try:
            os.remove(path)
        except OSError:
            pass
    return True


def flush(spool_dir=None, url=None, timeout=None):
    """Drain the spool. Returns True if it is now empty."""
    _, default_spool, _ = _settings()
    spool_dir = spool_dir or default_spool
    with _flush_lock(spool_dir) as locked:
        if not locked:
            return False
        return _flush_locked(spool_dir, url, timeout)


def submit(event, spool_dir=None, url=None, timeout=None):
    """Deliver an event, preserving order with anything already spooled.

    Returns SENT, SPOOLED, DROPPED or FAILED.
    """
    _, default_spool, _ = _settings()
    spool_dir = spool_dir or default_spool
    with _flush_lock(spool_dir) as locked:
        if not locked:
            # Someone else is draining the spool; queue behind them.
            return SPOOLED if _spool(event, spool_dir) else FAILED
        if not _flush_locked(spool_dir, url, timeout):
            return SPOOLED if _spool(event, spool_dir) else FAILED
        result = send_event(event, url, timeout)
        if result == RETRY:
            return SPOOLED if _spool(event, spool_dir) else FAILED
        return result


def report(result, dedup_key):
    """Print a user-facing line and return a process exit code."""
    if result == SENT:
        print("Event processed. Incident Key:", dedup_key)
        return 0
    if result == SPOOLED:
        print("PagerDuty unreachable; event spooled for retry. Incident Key:",
              dedup_key)
        return 0
    import sys
    print("Event NOT delivered (%s). Incident Key: %s" % (result, dedup_key),
          file=sys.stderr)
    return 1


def main_flush():
    logging.basicConfig(format="%(message)s")
    return 0 if flush() else 1
