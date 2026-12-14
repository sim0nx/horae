# Standards

## Implemented

| Standard | What |
|---|---|
| RFC 4918 | WebDAV class 1, 2 and 3, with locks |
| RFC 3744, 5397 | access control lists and `current-user-principal` |
| RFC 4791 | CalDAV: collections, `calendar-query`, `calendar-multiget`, `free-busy-query`, expansion of recurring events |
| RFC 6638 | scheduling: inbox, outbox, automatic delivery and answers between users of this server |
| RFC 7953 | availability: working hours (`VAVAILABILITY`) in calendars and in `CALDAV:calendar-availability` of the inbox, counted in free/busy |
| RFC 6352 | CardDAV: `addressbook-query`, `addressbook-multiget` |
| RFC 6578 | `sync-collection` |
| RFC 5689 | extended `MKCOL` |
| RFC 5842 | `BIND` and `UNBIND`, for shared collections |
| RFC 5995 | `POST` to add members |
| RFC 7240, 8144 | `Prefer: return=minimal` and `return=representation` |
| RFC 7809 | `CALDAV:timezone-id` |
| RFC 6764 | `/.well-known/caldav` and `/.well-known/carddav` |
| RFC 5545, 5546, 6868 | iCalendar, iTIP, parameter encoding |
| RFC 2426, 6350 | vCard 3.0 and 4.0 |
| in common use | `getctag`, calendar colour and order |

What a client stores is returned byte for byte, with one exception: if an event uses a well-known time zone without
defining it, horae adds the definition RFC 5545 demands (and then returns no `ETag`, as RFC 4791 §5.3.4 asks).

## How it is tested

Besides its own tests, every change is tested end to end with [python-caldav](https://github.com/python-caldav/caldav)
and [vdirsyncer](https://github.com/pimutils/vdirsyncer) (contacts), and checked with [caldav-server-tester](https://github.com/python-caldav/caldav-server-tester); `tests/conformance.py` explains
every point where the latter reports something else than full support. The WebDAV suite litmus cannot be used: it needs
plain folders with arbitrary files, which a calendar server must refuse.

## Deliberately different

- `PROPFIND` with `Depth: infinity` is refused (RFC 4918 §9.1 allows this).
- Every request needs an account, also `OPTIONS`. `DAV:all` and `DAV:unauthenticated` are refused in access control
  lists (`DAV:allowed-principal`).
- Plain collections cannot be created: a collection is a calendar or an address book.
- Access is only ever granted, never denied; `invert` is refused, as `DAV:grant-only` and `DAV:no-invert` announce.
- Private entries are shown to others as "Busy" instead of being hidden.

## Limits

To keep one event from slowing the server down for everybody, some valid but unusual things are refused, with the
precondition `CALDAV:max-instances` or `valid-calendar-data`: series with more than 288 instances a day, with more than
100,000 past instances, or that never take place; and time zone definitions whose rules are not yearly or monthly. An
invitation that would fill the calendar of its recipient (more than 16 times a day, for example) is not delivered; the
sender sees the schedule status 5.1.

Every owner has a [limit](configuration.md) of collections, objects and stored data; beyond it requests are answered with 507
and `DAV:quota-not-exceeded` (RFC 4331 §6). An inbox keeps the latest 1,000 messages.

At most 100 `AVAILABLE` parts are stored in one availability, and at most 50 availabilities count in one free/busy answer.

An answer holds at most 100 MB of calendar or address data; the rest is reported with 507, as for too many results. Invitations
of more than 128 KB are not delivered, and an answer to an invitation counts only for dates the meeting really has.

## Not implemented

- Invitations by e-mail (iMIP, RFC 6047) and between servers. Attendees without an account on this server get the
  schedule status 5.3 and no message.
- Attachments managed by the server (RFC 8607); inline attachments and links work.
- WebDAV-Push, jCal and jCard, time zones by reference (RFC 7808).
- Subscriptions to calendars elsewhere, LDAP, the `calendar-proxy` extension.
- Tasks are synchronised between applications but not shown in the web interface.
