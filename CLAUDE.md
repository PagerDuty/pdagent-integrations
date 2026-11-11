# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this repo is

Monitoring-tool integrations (Nagios, Sensu, Zabbix; Icinga2 via `conf.d/`) shipped as the `pdagent-integrations` deb/rpm package. They send events to the PagerDuty **Events API v2**.

This used to be an add-on to the separate `pdagent` package/daemon. That agent is abandoned and doesn't run on modern Linux (e.g. RHEL 9), so the integrations no longer depend on it.

## Architecture

- `pdintegrations/` holds the logic (stdlib only, Python 3.9+): `events.py` builds and delivers events; `nagios.py`, `sensu.py`, `zabbix.py` translate each tool's input (CLI args/macros for Nagios, stdin JSON for Sensu, a fixed `key:value` body for Zabbix) into an event.
- `bin/pd-nagios`, `bin/pd-sensu`, `bin/pd-zabbix`, `bin/pd-flush` are thin wrappers that put `<root>/` on `sys.path` and call the module's `main()`. Installed under `/usr/share/pdagent-integrations/{bin,pdintegrations}`.
- Delivery replaces the old pdagent queue: `events.submit()` POSTs to `https://events.pagerduty.com/v2/enqueue`; on network errors/HTTP 429/5xx the event is written to a spool dir (`/var/spool/pdagent-integrations`, mode 1777) and re-sent in order by the next run or by `pd-flush` (schedule it, e.g. a systemd timer or cron). A flock keeps one process draining the spool so order is preserved. HTTP 4xx drops the event and exits non-zero.
- Env overrides: `PDINTEG_EVENTS_URL` (e.g. the EU endpoint), `PDINTEG_SPOOL_DIR`, `PDINTEG_TIMEOUT`.
- The `-k` key must be an **Events API v2 integration (routing) key**, not an old pdagent/Nagios (v1) service key. CLI flags and the dedup-key formats (`event_source=service;host_name=..;service_desc=..` etc.) are unchanged so existing Nagios/Zabbix/Sensu configs keep working apart from the key.
- This is one-way (tool -> PagerDuty). PagerDuty -> tool (ack/resolve back into Nagios) is not implemented here; it needs PagerDuty webhooks plus a receiver on the customer side.
- Packaging: `build-linux/make_package.sh` (via `make_deb.sh` / `make_rpm.sh`) uses fpm inside Docker; versions/build args come from `build-linux/make_common.env`. The Docker base images (Ubuntu 16.04 / CentOS 7, ruby 2.3 fpm) are EOL and still need modernising. `build-linux/howto.md` is stale (scons/Vagrant).

## Commands

- Unit tests (stdlib `unittest`, no install needed): `make test`, or one test: `python3 -m unittest unit_tests.test_events.SpoolTest.test_dropped_not_spooled`. CI runs them on Python 3.9-3.13 (3.9 is the RHEL 9 default, so avoid newer syntax).
- Build packages (requires Docker, and GPG homes at `build-linux/gpg-deb` and `build-linux/gpg-rpm`, which are gitignored): `make build` (or `make ubuntu` / `make centos`). Output goes to `target/`.
- `pdagenttestinteg/` + `make test-integration-*` are the **old** container integration tests. They install `pdagent` and diff files in its outqueue, so they no longer match the code and need rewriting (e.g. against a local mock Events API via `PDINTEG_EVENTS_URL`).
- Manual testing against real Nagios/Sensu/Zabbix: see `nagios-testing.txt`, `sensu-tesing.txt` (sic, filename is misspelled), `zabbix-testing.txt`.

## Release

The version is bumped in a dedicated commit (e.g. "Bumping version to 1.6.2"). Release steps follow the pdagent project.
