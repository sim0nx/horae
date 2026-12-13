# horae

A strictly standards-based CalDAV and CardDAV server with a web interface for users and administrators. Python 3.13,
FastAPI, Vue.

- Calendars, tasks and contacts for every application that speaks CalDAV or CardDAV, with sync, scheduling, sharing and
  access control lists; see [the list of standards](docs/standards.md).
- People, groups, rooms that answer invitations, import and export.
- Takes over users, calendars, contacts and sharing from [DAViCal](docs/davical.md).
- Private by design: without an account there is a login page and nothing else.
- A web interface with calendar, contacts and administration; local accounts with second factors, single sign-on (OpenID
  Connect), app passwords, service accounts and an audit log.

Documentation for operators and users: [`docs/`](docs/index.md). Deployment samples: `deploy/` and `Dockerfile`.

## Development

```bash
uv sync
uv run prek install
uv run pytest
```

The tests use SQLite, and PostgreSQL 18 too if it is there:

```bash
docker compose up -d --wait testdb
export HORAE_TEST_DATABASE_URL=postgresql://horae:horae@127.0.0.1:5433/horae
uv run pytest
uv run pytest -m e2e
uv run python -m tests.conformance
```

`-m e2e` uses the real server through python-caldav and vdirsyncer, and `tests.conformance` checks it with caldav-server-tester.

To run it, copy `config.yaml_sample` to `config.yaml` and set `security.master_key` (from `uv run horae master-key
generate`), `session.cookie_secure: false` and `webauthn.rp_id: localhost`. Then, in two terminals:

```bash
./debug_backend.sh
./debug_frontend.sh
```

The backend is on <http://127.0.0.1:8000>, the web interface with hot reload on <http://localhost:5173>. Create the first
administrator, which prints a one-time password:

```bash
uv run horae create-admin --email admin@example.org --full-name Admin
```

The backend serves the committed build in `frontend/dist`: rebuild it after changing the frontend
(`frontend/scripts/npm.sh run build`). More in [`frontend/README.md`](frontend/README.md).

## Licence

[GNU Affero General Public License, version 3](LICENSE) (`AGPL-3.0-only`). Whoever lets other people use a changed version
over a network has to offer them its source.
