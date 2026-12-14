# Configuration

Settings come from `config.yaml` in the project folder (or the file named by `HORAE_CONFIG_FILE`) and from the
environment, which wins. `config.yaml_sample` lists all of them with their defaults.

In the environment a setting is `HORAE_<SECTION>__<KEY>`, with two underscores between section and key. Lists are
comma-separated:

```bash
HORAE_SERVER__PUBLIC_URL=https://horae.example.org
HORAE_SERVER__TRUSTED_PROXIES=127.0.0.1,10.0.0.5
```

An unknown key inside a section stops the start, so typing mistakes do not go unnoticed. Only `security.master_key` is
required.

## Database

SQLite is the default and fine for small installations. For many users or several workers use PostgreSQL:
`database.url: postgresql://horae:<password>@db.example.org/horae`. The driver comes with the extra `postgresql`
(`uv sync --extra postgresql`); the container image has it. horae is tested with PostgreSQL 18.

## The DAV server

| Setting | Meaning |
|---|---|
| `dav.allow_account_password` | Applications may use the account password. Off by default: they use [app passwords](access.md#app-passwords). Never accepted for accounts with a second factor. |
| `dav.auto_schedule` | Invitations and answers are delivered between people, rooms and resources on this server. |
| `dav.admin_content_access` | Administrators see and change everything in every calendar, as in DAViCal. Off by default. |
| `dav.public_free_busy` | Owners may switch on a secret address that shows the [busy times](access.md#busy-times-without-an-account) of a calendar without an account. Off by default. |
| `dav.default_calendar`, `dav.default_addressbook` | What new accounts start with; empty for nothing. |
| `dav.sync_history_days` | How long deletions are remembered. A client that was away longer loads everything again. |
| `dav.max_collections`, `dav.max_objects`, `dav.max_storage_mb` | Limits per owner: calendars and address books (and as many shared ones), entries, and their size. What others write into a shared calendar counts for its owner. When a limit is reached, changing and deleting still work, and invitations are no longer delivered. The DAViCal import is not limited. |
| `dav.max_messages_per_day` | Invitations and answers one person can send to another within a day. |
| `dav.max_*` (others) | Limits of single objects and requests, also reported to clients. |

## Outgoing mail

Mail is set up in the web interface, under Settings, by an administrator: server, port, the connection (STARTTLS, TLS from
the start, or none), whether the certificate is checked, an optional user and password, and the sender. A button sends a
test mail to the administrator. The password is stored encrypted with the master key and never shown again; it is never
sent over an unencrypted connection. Changing the settings needs a fresh confirmation and is recorded in the audit log.

For now horae mails only the managers of a room about requests that wait for them. Links in mail are built from
`server.public_url`, never from the address a request came in on; without it no mail is sent, and the settings page says
so. Mail waits in the database and is sent in the background, with retries for a day.

## Single sign-on

`oidc` connects an OpenID Connect provider. Register the redirect address
`https://horae.example.org/api/v1/auth/oidc/callback` there. Which groups get which roles is set in the web interface
under Settings.

To [confirm sensitive changes](access.md#sensitive-changes), horae asks the provider for a new sign-in and checks the claim
`auth_time` in the ID token. The standard requires it, but some providers only send it after it is switched on. Without it users
cannot confirm by single sign-on; those who have no password, authenticator app or security key then cannot create app
passwords.

Applications on phones and computers cannot use single sign-on; they use app passwords.
