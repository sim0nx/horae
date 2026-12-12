# Access

Whoever has no account sees the login page and nothing else: no calendar, no name, not even whether something exists.
Every request to `/dav/` without valid credentials gets the same answer. There are no public calendars and no secret
links to calendars. The only possible exception is [described below](#busy-times-without-an-account) and off by
default.

## Accounts

Users sign in to the web interface with a password, optionally with a second factor (TOTP, security keys, recovery
codes), or through single sign-on. Administrators may require the second factor for everybody. Repeated failures slow
sign-ins down, but never lock an account for good.

Service accounts are for programs. They have keys but no password and cannot sign in to the web interface.

## App passwords

Applications send a password with every request and have no place for a second factor. They therefore get their own
password, created in the web interface (API keys in the profile). It can be limited to reading, can expire, and is
withdrawn without touching anything else. It is shown once and only its hash is stored.

## Roles

| Permission | Allows |
|---|---|
| `admin` | everything below, and the security settings |
| `user.manage` | accounts, groups, roles, service accounts |
| `resource.manage` | rooms and resources |
| `collection.manage` | settings and sharing of every calendar and address book, not their content |
| `audit.read` | the audit log |

The roles `admin`, `resource-manager` and `user` exist from the start; more can be added.

Administrators do not see calendars that nobody shared with them. They can change the sharing, which is written to the
audit log. `dav.admin_content_access` changes this for the whole server.

## Sharing

A calendar or address book is shared with a person, a group, or everybody with an account:

| Level | Allows |
|---|---|
| Only free or busy | seeing when the owner is busy, nothing else |
| Read | reading |
| Read and write | also adding, changing and deleting entries |
| Manage and share | also settings and sharing |

**Share everything** gives the same access to all calendars and address books of a person, also future ones.

Entries marked private or confidential are shown to others only as "Busy". Applications that read the full access
control list (RFC 3744) see and set the single privileges; a combination that is none of the levels is shown as "Custom".

## Busy times without an account

An administrator can allow this with `dav.public_free_busy`. Then the **owner** of a calendar, and nobody else, finds
the switch "Anybody with a secret address can see when I am busy" on its page. It is off until the owner confirms a
warning.

- The address shows the times that are taken, from yesterday to 90 days ahead, as "busy" and nothing more: no titles,
  places, people, notes, no name of the owner or the calendar.
- It gives no access to the calendar and does not make it findable. The address holds a random secret, is shown once and
  can be replaced or switched off at any time.
- Whoever has the address can pass it on. It also ends up in the access log of the server.
- It stops working when the account is blocked or the administrator takes the permission back.

## Groups

Members of a group get its access. A group can have calendars and address books of its own, which all members can change.
They are created together with the group, later on the page **Groups** by an administrator, or under **Manage and share** by a
member. Members find them on their devices at once and can hide them there. Groups are not invited to meetings: they have no
address.

## Rooms and resources

A room is invited like a person. It accepts everything, accepts when it is free, or leaves the answer to the people who
manage it. Its calendar shows everybody when it is taken, not by whom.
