"""Takes over the users, groups, resources, calendars, address books and sharing of a DAViCal installation.

- `source`: reads the DAViCal database (PostgreSQL), never writes to it.
- `access`: translates who may do what; the two servers combine grants differently.
- `convert`: creates everything in horae, in one transaction.

Written from the table structure and the documented behaviour of DAViCal; it contains no DAViCal code (GPL-2.0).
"""
