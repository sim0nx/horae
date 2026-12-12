# Operations

## Commands

| Command | Does |
|---|---|
| `horae create-admin --email … --full-name …` | creates an administrator and prints a one-time password |
| `horae master-key generate` | prints a new master key |
| `horae import-davical …` | takes over a DAViCal installation, see [Coming from DAViCal](davical.md) |
| `horae prune` | deletes old audit events and sync history, expired sessions and locks; run it daily (`horae-prune.timer`) |

## Backup

Back up the database and, separately, the master key.

- PostgreSQL: `pg_dump`.
- SQLite: `sqlite3 data/horae.db ".backup backup.db"`. Do not copy the file of a running server.

Without the master key the calendars and contacts are intact, but users must set up their TOTP second factor again.

Users can export single calendars and address books as `.ics` and `.vcf` files.

## Monitoring

`/healthz` answers 200 as long as the server works. The access log goes to the standard output (journal).

## Testing with PostgreSQL

`docker-compose.yml` in the project folder starts an empty PostgreSQL 18 for the tests; see its first lines. It is not
meant for real data.

## Audit log

Changes made through the web interface and its API are recorded with who, when and from where, and shown under **Audit
log**. The content of calendars is not. Events are kept for `prune.audit_days`.
