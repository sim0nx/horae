"""A small DAViCal database for the tests of the import: only the tables and columns the import reads.

`SCHEMA` was written for horae from the structure of DAViCal's tables; `ROWS` also fits the real schema.
"""

import psycopg

SCHEMA = """
CREATE TABLE awl_db_revision (schema_id int, schema_major int, schema_minor int, schema_patch int, schema_name text);
CREATE TABLE usr (user_no int PRIMARY KEY, active boolean, username text, password text, fullname text, email text);
CREATE TABLE roles (role_no int PRIMARY KEY, role_name text);
CREATE TABLE role_member (role_no int, user_no int);
CREATE TABLE timezones (our_tzno serial, tzid text UNIQUE, olson_name text, active boolean, vtimezone text);
CREATE TABLE principal (principal_id bigint PRIMARY KEY, type_id bigint, user_no bigint, displayname text, default_privileges bit(24));
CREATE TABLE group_member (group_id bigint, member_id bigint);
CREATE TABLE collection (
  user_no int, parent_container text, dav_name text UNIQUE, dav_etag text, dav_displayname text, is_calendar boolean, created timestamptz,
  modified timestamptz, public_events_only boolean NOT NULL DEFAULT false, publicly_readable boolean NOT NULL DEFAULT false,
  collection_id bigint PRIMARY KEY, default_privileges bit(24), is_addressbook boolean DEFAULT false, resourcetypes text,
  schedule_transp text DEFAULT 'opaque', timezone text, description text DEFAULT ''
);
CREATE TABLE caldav_data (
  user_no int, dav_name text, dav_etag text, created timestamptz, modified timestamptz, caldav_data text, caldav_type text, dav_id bigint UNIQUE,
  collection_id bigint
);
CREATE TABLE property (dav_name text, property_name text, property_value text);
CREATE TABLE grants (by_principal bigint, by_collection bigint, to_principal bigint, privileges bit(24), is_group boolean);
CREATE TABLE access_ticket (ticket_id text PRIMARY KEY, dav_owner_id bigint, privileges bit(24), target_collection_id bigint, expires timestamp);
CREATE TABLE freebusy_ticket (ticket_id text PRIMARY KEY, user_no int);
CREATE TABLE dav_binding (
  bind_id bigint PRIMARY KEY, bound_source_id bigint, access_ticket_id text, dav_owner_id bigint, parent_container text, dav_name text,
  dav_displayname text, external_url text, type text
);
INSERT INTO awl_db_revision VALUES (1, 1, 3, 5, 'Maj');
INSERT INTO roles VALUES (1, 'Admin'), (2, 'Group');
"""

PERSON, RESOURCE, GROUP = 1, 2, 3
READ, WRITE, FREE_BUSY, DELIVER, ALL = 4609, 198, 4608, 7168, 2**24 - 1
USERS = (
  # principal id, type, username, full name, e-mail, active
  (2001, PERSON, 'anna', 'Anna Example', 'Anna@example.org', True),
  (2002, PERSON, 'ben', 'Ben Example', 'ben@example.org', True),
  (2003, PERSON, 'Clara.Old', 'Clara Old', 'clara@example.org', False),
  (2004, PERSON, 'dora', 'Dora Example', 'dora@example.org', True),
  (2005, RESOURCE, 'beamer', 'Beamer', 'beamer@example.org', True),
  (2006, GROUP, 'office', 'The Office', '', True),
  (2007, GROUP, 'managers', 'Managers', '', True),
)
COLLECTIONS = (
  # id, owner, name, display name, calendar, address book, default privileges
  (3001, 'anna', 'home', 'Anna', True, False, None),
  (3002, 'anna', 'private', 'Anna private', True, False, None),
  (3003, 'anna', 'addresses', 'Contacts', False, True, None),
  (3004, 'anna', '.in', 'Inbox', False, False, None),
  (3005, 'ben', 'home', 'Ben', True, False, None),
  (3006, 'office', 'holidays', 'Holidays', True, False, READ),
  (3007, 'anna', 'late', 'Late', True, False, None),
)


def _event(uid: str, *lines: str, stamp: bool = True) -> str:
  content = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//old//EN', 'BEGIN:VEVENT', f'UID:{uid}', *(['DTSTAMP:20200101T000000Z'] if stamp else [])]
  return ''.join(f'{line}\r\n' for line in [*content, *lines, 'END:VEVENT', 'END:VCALENDAR'])


TIMES = ('DTSTART;TZID=Europe/Luxembourg:20260302T100000', 'DTEND;TZID=Europe/Luxembourg:20260302T110000')
MEETING = ('ORGANIZER:mailto:anna@example.org', 'ATTENDEE;PARTSTAT=ACCEPTED:mailto:anna@example.org', 'ATTENDEE;PARTSTAT=NEEDS-ACTION:mailto:ben@example.org')
ITEMS = (
  # id, collection, name, type, data
  (4001, 3001, 'plain.ics', 'VEVENT', _event('plain', 'DTSTART:20260302T100000Z', 'SUMMARY:Überprüfung')),
  (4002, 3001, 'zone.ics', 'VEVENT', _event('zone', *TIMES, 'SUMMARY:Local')),
  (4003, 3001, 'stampless.ics', 'VEVENT', _event('stampless', 'DTSTART:20260303T100000Z', 'SUMMARY:No stamp', stamp=False)),
  (4004, 3001, 'broken.ics', 'VEVENT', 'BEGIN:VCALENDAR\r\nnonsense'),
  (4005, 3001, 'meeting.ics', 'VEVENT', _event('meeting', *TIMES, *MEETING, 'SUMMARY:Meeting')),
  (4006, 3005, 'meeting.ics', 'VEVENT', _event('meeting', *TIMES, *MEETING, 'SUMMARY:Meeting')),
  (4007, 3002, 'secret%20plan.ics', 'VEVENT', _event('secret', 'DTSTART:20260304T100000Z', 'SUMMARY:Secret')),
  (4008, 3003, 'zoe.vcf', 'VCARD', 'BEGIN:VCARD\r\nVERSION:3.0\r\nUID:zoe\r\nFN:Zoë\r\nN:Zoë;;;;\r\nEND:VCARD\r\n'),
  (4009, 3003, 'nouid.vcf', 'VCARD', 'BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Max\r\nN:Max;;;;\r\nEND:VCARD\r\n'),
  (4010, 3006, 'newyear.ics', 'VEVENT', _event('newyear', 'DTSTART;VALUE=DATE:20270101', 'SUMMARY:New Year')),
)


def fill(connection: psycopg.Connection) -> None:
  """Insert the sample rows."""

  def insert(table: str, columns: str, rows: list[tuple[object, ...]]) -> None:
    marks = ', '.join('%s::int::bit(24)' if name.strip().endswith('privileges') else '%s' for name in columns.split(','))
    with connection.cursor() as cursor:
      cursor.executemany(f'INSERT INTO {table} ({columns}) VALUES ({marks})'.encode(), rows)  # noqa: S608  # constants of this module

  numbers = {username: principal - 1000 for principal, _, username, *_ in USERS}
  insert(
    'usr', 'user_no, active, username, password, fullname, email', [(p - 1000, active, u, '*x*{SSHA}y', name, mail) for p, _, u, name, mail, active in USERS]
  )
  # everybody may invite; Ben also shows everybody when he is busy
  defaults = {'ben': DELIVER | FREE_BUSY, 'office': 0}
  insert(
    'principal',
    'principal_id, type_id, user_no, displayname, default_privileges',
    [(p, kind, p - 1000, name, defaults.get(u, DELIVER)) for p, kind, u, name, *_ in USERS],
  )
  insert('role_member', 'role_no, user_no', [(1, numbers['anna'])])
  insert('timezones', 'tzid, olson_name, active', [('/freeassociation.sourceforge.net/Europe/Luxembourg', 'Europe/Luxembourg', True)])
  insert(
    'collection',
    'collection_id, user_no, parent_container, dav_name, dav_etag, dav_displayname, is_calendar, is_addressbook, default_privileges, created, resourcetypes',
    [
      (key, numbers[owner], f'/{owner}/', f'/{owner}/{name}/', '-1', display, calendar, book, default, f'2020-01-0{key - 3000}', '<DAV::collection/>')
      for key, owner, name, display, calendar, book, default in COLLECTIONS
    ],
  )
  connection.execute("UPDATE collection SET timezone = '/freeassociation.sourceforge.net/Europe/Luxembourg' WHERE collection_id = 3001")
  connection.execute("UPDATE collection SET schedule_transp = 'transparent' WHERE collection_id = 3002")
  connection.execute('UPDATE collection SET publicly_readable = true WHERE collection_id = 3006')
  paths = {key: (numbers[owner], f'/{owner}/{name}/') for key, owner, name, *_ in COLLECTIONS}
  insert(
    'caldav_data',
    'dav_id, collection_id, user_no, dav_name, dav_etag, created, modified, caldav_type, caldav_data',
    [(key, where, paths[where][0], paths[where][1] + name, 'x', '2020-02-01', '2021-02-01', kind, data) for key, where, name, kind, data in ITEMS],
  )
  apple = 'http://apple.com/ns/ical/:'
  insert(
    'property',
    'dav_name, property_name, property_value',
    [
      ('/anna/home/', f'{apple}calendar-color', '#FF0000FF'),
      ('/anna/home/', f'{apple}calendar-order', '3'),
      ('/anna/', 'urn:ietf:params:xml:ns:caldav:schedule-default-calendar-URL', '/caldav.php/anna/late/'),
    ],
  )
  # ben and dora are in the office, the managers (ben) are a group within it
  insert('group_member', 'group_id, member_id', [(2006, 2004), (2006, 2007), (2007, 2002)])
  insert(
    'grants',
    'by_principal, by_collection, to_principal, privileges',
    [
      (2001, None, 2006, READ),  # anna: the office reads everything ...
      (None, 3002, 2002, 0),  # ... but ben nothing of the private calendar
      (None, 3003, 2004, READ | WRITE),  # ... and dora may change the contacts
      (2002, None, 2001, ALL),  # ben: anna manages everything
    ],
  )
  insert('access_ticket', 'ticket_id, dav_owner_id, privileges, target_collection_id', [('t1', 2002, READ, 3005)])
  insert('freebusy_ticket', 'ticket_id, user_no', [('f1', 1001)])
  insert(
    'dav_binding',
    'bind_id, bound_source_id, access_ticket_id, dav_owner_id, parent_container, dav_name, dav_displayname, external_url',
    [
      (5001, 3001, None, 2004, '/dora/', '/dora/anna/', 'Boss', None),
      (5002, 3005, 't1', 2004, '/dora/', '/dora/ben/', None, None),
      (5003, None, None, 2004, '/dora/', '/dora/web/', 'Web', 'https://example.com/a.ics'),
    ],
  )
  connection.commit()
