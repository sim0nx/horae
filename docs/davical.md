# Coming from DAViCal

| DAViCal | horae |
|---|---|
| Principals: people, groups, resources | Users, groups, rooms and resources |
| Relationships and privileges | Sharing with levels; the full RFC 3744 privileges through DAV |
| Bindings | "On my devices", `BIND` |
| Tickets | None on purpose: nothing is accessible without an account |
| Administrators see everything | Off; `dav.admin_content_access: true` |
| Public collections | None on purpose |
| `freebusy.php` | An address the owner can switch on, if the server allows it; see [Access](access.md#busy-times-without-an-account) |
| Import in the web interface | Import on the page of a calendar or address book |
| iSchedule, external calendars, LDAP | Not yet, see [Standards](standards.md#not-implemented) |

## Moving the data

The import is a program of its own in `tools/davical_import`, not a part of the server. It reads the DAViCal database and
creates everything in horae. It never writes to DAViCal, so DAViCal can stay in use until you switch. Run it in the project
folder, with the same configuration as the server.

1. Install horae with the PostgreSQL driver (`uv sync --frozen --extra postgresql`) and bring its
   database up to date (`alembic upgrade head`, or start the server once).
2. The DAViCal database must have revision 1.2.11 or newer; run `update-davical-database` there if not.
3. Try it. Without `--apply` everything is done and then undone, so the report is exact:

    ```bash
    export HORAE_DAVICAL_URL=postgresql://davical_dba@db.example.org/davical
    .venv/bin/python -m tools.davical_import --rejected rejected/
    ```

4. Read the report, correct in DAViCal what it lists under "Errors", and repeat.
5. Stop DAViCal, so that nothing changes any more, and import:

    ```bash
    .venv/bin/python -m tools.davical_import --apply --rejected rejected/ --passwords passwords.csv
    ```

Everything happens in one transaction: either all of it is there afterwards or nothing. Count on a minute for 10,000
events. An account that has entries already is never imported a second time.

The container image does not contain the program; mount it: `-v ./tools:/app/tools:ro`, with the command
`python -m tools.davical_import …`.

| Option | Meaning |
|---|---|
| `--source URL` | The DAViCal database, instead of `HORAE_DAVICAL_URL`. A password in it is visible in the process list; `~/.pgpass` works. |
| `--apply` | Import. Without it: a trial run. |
| `--email-domain example.org` | Accounts need an e-mail address. Those without a valid one, or with one that is used twice, get `<username>@example.org`. |
| `--passwords FILE` | Creates a one-time password for every new user and writes them to a new file only you can read. Delete it when you have handed them out. Without this option users come in by single sign-on. |
| `--admins` | Administrators of DAViCal become administrators of horae; otherwise they are ordinary users. |
| `--rejected FOLDER` | Stores the entries that are not valid iCalendar or vCard as files. They hold personal data. |

## What becomes of it

| In DAViCal | In horae |
|---|---|
| People | Users with the same name in addresses (lower case). Inactive ones are blocked. |
| Groups, also within groups | Groups; whoever is in a group within a group becomes a member of both. Calendars of a group appear on the devices of the members who may read them. |
| Resources, rooms | Resources and rooms that do not answer by themselves; change that under **Rooms and resources**. |
| Calendars, address books | The same, with names, colours, order, time zones. |
| Events, tasks, contacts | Unchanged where possible. Missing `UID`, `DTSTAMP` and time zone definitions are added. Nobody gets an invitation. |
| Privileges | Grants that give **everybody exactly the access they had**. |
| Bindings | The same; if one used a ticket, the person gets the access directly. |

DAViCal and horae combine privileges differently: in DAViCal what is set on a calendar *replaces* what the owner allows in
general, in horae it is added. The import works out the access of every person in both and shares person by person where
copying the settings would have given somebody more. The report names these calendars.

Not taken over: passwords (DAViCal stores them as weak hashes), tickets and public calendars (nothing is accessible without
an account in horae), subscriptions to calendars on other servers, and the content of scheduling inboxes.

## Afterwards

Addresses change from `/caldav.php/…` to `/dav/…`, and applications need an [app password](access.md#app-passwords). So
the account has to be added again on every device; **Connect devices** (in your profile) in the web interface shows how.
