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

`user.manage` is a powerful permission. Whoever has it cannot touch accounts with permissions they lack themselves, but they
can reach the calendars and contacts of ordinary users: by setting a new password and signing in, or by joining a group that
something is shared with. Both are in the audit log. Give it only to people who may see this data.

## Sensitive changes

Creating an app password, linking a single sign-on account, and changing the password or the second factors need a
confirmation, so that a browser left open or a stolen session is not enough. It can be given with whatever the account has: the
password, a code of the authenticator app, a security key, or a new sign-in at the single sign-on provider. It holds for five
minutes, in this browser session only.

When an administrator resets a password, the sessions of the user end. For an account that was taken over, tick "Also revoke all
app passwords": otherwise devices that are set up already keep working.

A second factor can be required for everybody under **Settings**. Single sign-on counts as one.

The roles `admin`, `resource-manager` and `user` exist from the start; more can be added.

Administrators do not see calendars that nobody shared with them. They can change the sharing, which is written to the
audit log. `dav.admin_content_access` changes this for the whole server.

## Sharing

A calendar or address book is shared with a person, a group, or everybody with an account:

| Level | Allows |
|---|---|
| Only free or busy | seeing when the owner is busy, nothing else; only for calendars |
| Read | reading |
| Read and write | also adding, changing and deleting entries |
| Manage and share | also settings and sharing |

**Share everything** gives the same access to all calendars and address books of a person, also future ones. With "Only free or busy" it covers the calendars, not the
address books.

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

A room can have hours (under Rooms and resources, or as `CALDAV:calendar-availability` of its inbox, RFC 7953). Outside
them it is shown as unavailable. A room that accepts when it is free answers a request for a free time outside its hours
as it is set up: it asks its managers, accepts as within its hours, or declines. A time that is booked is always
declined. No standard says what a room should answer (RFC 7953 §6 leaves it open), so this is horae's choice.

Its managers are the people and groups with write access to the room; without any, those who manage rooms and
resources. They find waiting requests under **Room requests** and, when [mail](configuration.md#outgoing-mail) is set
up, get an e-mail with a link to it. Until somebody answers, the organizer sees the room as not answered yet; the answer
reaches the organizer naming who gave it (`SENT-BY`).

People can set working hours too, in their profile. Others then see the time outside them as unavailable, but
invitations still arrive at any time, and nobody answers them but the person.
