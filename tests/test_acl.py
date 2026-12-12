"""Access control: privileges, ACL, groups, principals (RFC 3744)."""

import pytest
from lxml import etree
from sqlalchemy.ext.asyncio import AsyncSession

from backend.services import groups, users
from tests.dav import Dav, event

pytestmark = pytest.mark.anyio

CALENDAR = '/dav/calendars/alice/default/'


def ace(principal: str, *privileges: str) -> str:
  granted = ''.join(f'<D:privilege><{name}/></D:privilege>' for name in privileges)
  return f'<D:ace><D:principal>{principal}</D:principal><D:grant>{granted}</D:grant></D:ace>'


def bob_gets(*privileges: str) -> str:
  return f'<D:acl>{ace("<D:href>/dav/principals/bob/</D:href>", *privileges)}</D:acl>'


async def test_nobody_sees_foreign_calendars_without_a_grant(alice: Dav, bob: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))

  for method, url in (('GET', f'{CALENDAR}a.ics'), ('DELETE', f'{CALENDAR}a.ics'), ('PROPFIND', CALENDAR), ('PROPFIND', '/dav/calendars/alice/')):
    answer = await bob.request(method, url, Depth='0' if method == 'PROPFIND' else 'infinity')
    assert (answer.status, answer.condition) == (403, 'need-privileges'), url
  assert (await bob.put(f'{CALENDAR}b.ics', event('b'))).status == 403
  assert (await bob.request('ACL', CALENDAR, bob_gets('D:all'))).status == 403


async def test_each_privilege_allows_only_its_operation(alice: Dav, bob: Dav) -> None:
  await alice.put(f'{CALENDAR}a.ics', event('a'))
  assert (await alice.request('ACL', CALENDAR, bob_gets('D:read', 'D:read-current-user-privilege-set', 'D:bind'))).status == 200

  assert (await bob.get(f'{CALENDAR}a.ics')).status == 200
  assert (await bob.put(f'{CALENDAR}b.ics', event('b'))).status == 201
  assert (await bob.put(f'{CALENDAR}a.ics', event('a', summary='New'))).status == 403  # needs write-content
  assert (await bob.request('DELETE', f'{CALENDAR}a.ics')).status == 403  # needs unbind
  assert (await bob.proppatch(CALENDAR, set_='<D:displayname>X</D:displayname>')).status == 403

  own = await bob.propfind(CALENDAR, 'D:current-user-privilege-set')
  names = {str(etree.QName(node).localname) for node in own.find('//D:current-user-privilege-set/D:privilege/*')}
  assert names == {'read', 'read-free-busy', 'bind', 'read-current-user-privilege-set'}


async def test_acl_replaces_the_grants(alice: Dav, bob: Dav) -> None:
  await alice.request('ACL', CALENDAR, bob_gets('D:read', 'D:write'))
  shown = await alice.propfind(CALENDAR, 'D:acl')
  assert shown.texts('//D:ace[not(D:protected) and not(D:inherited)]/D:principal/D:href') == ['/dav/principals/bob/']

  await alice.request('ACL', CALENDAR, '<D:acl></D:acl>')

  assert (await bob.propfind(CALENDAR)).status == 403


@pytest.mark.parametrize(
  ('body', 'condition'),
  [
    ('<D:acl><D:ace><D:principal><D:all/></D:principal><D:deny><D:privilege><D:read/></D:privilege></D:deny></D:ace></D:acl>', 'grant-only'),
    (f'<D:acl>{ace("<D:href>/dav/principals/nobody/</D:href>", "D:read")}</D:acl>', 'recognized-principal'),
    (f'<D:acl>{ace("<D:all/>", "D:fly")}</D:acl>', 'not-supported-privilege'),
    (f'<D:acl>{ace("<D:unauthenticated/>", "D:read")}</D:acl>', 'allowed-principal'),
    (
      ('<D:acl><D:ace><D:invert><D:principal><D:all/></D:principal></D:invert><D:grant><D:privilege><D:read/></D:privilege></D:grant></D:ace></D:acl>'),
      'no-invert',
    ),
  ],
)
async def test_unsupported_acls_are_refused(alice: Dav, body: str, condition: str) -> None:
  answer = await alice.request('ACL', CALENDAR, body)

  assert (answer.status, answer.condition) == (403, condition)


async def test_grants_on_a_principal_cover_everything_it_owns(alice: Dav, bob: Dav) -> None:
  assert (await alice.request('ACL', '/dav/principals/alice/', bob_gets('D:read'))).status == 200
  await alice.request('MKCALENDAR', '/dav/calendars/alice/later/')

  assert (await bob.propfind('/dav/calendars/alice/later/')).status == 207
  assert '/dav/calendars/alice/later/' in (await bob.propfind('/dav/calendars/alice/', 'D:resourcetype', depth='1')).hrefs


async def test_members_share_the_calendars_of_their_group(alice: Dav, bob: Dav, db: AsyncSession) -> None:
  group = await groups.create_group(db, name='team', description='')
  member = await users.find_user_by_email(db, 'alice@example.org')
  assert member is not None
  await groups.add_member(db, group, user_id=member.id)
  await db.commit()

  assert (await alice.request('MKCALENDAR', '/dav/calendars/team/shared/')).status == 201
  assert (await alice.put('/dav/calendars/team/shared/a.ics', event('a'))).status == 201
  assert (await bob.propfind('/dav/calendars/team/shared/')).status == 403
  membership = await alice.propfind('/dav/principals/alice/', 'D:group-membership')
  assert membership.texts('//D:group-membership/D:href') == ['/dav/principals/team/']

  await alice.put('/dav/calendars/alice/default/b.ics', event('b'))
  await alice.request('ACL', CALENDAR, f'<D:acl>{ace("<D:href>/dav/principals/team/</D:href>", "D:read")}</D:acl>')
  await groups.add_member(db, group, user_id=(await _user(db, 'bob@example.org')))
  await db.commit()
  assert (await bob.get('/dav/calendars/alice/default/b.ics')).status == 200  # through the group


async def _user(db: AsyncSession, email: str):
  found = await users.find_user_by_email(db, email)
  assert found is not None
  return found.id


async def test_principal_search(alice: Dav, bob: Dav, anonymous: Dav) -> None:
  assert bob.token is not None
  body = (
    '<D:principal-property-search><D:property-search><D:prop><D:displayname/></D:prop><D:match>BO</D:match></D:property-search>'
    '<D:prop><D:displayname/><C:calendar-user-type/></D:prop></D:principal-property-search>'
  )
  answer = await alice.report('/dav/principals/', body, depth='0')
  assert answer.hrefs == ['/dav/principals/bob/']
  assert answer.texts('//C:calendar-user-type') == ['INDIVIDUAL']
  assert (await anonymous.report('/dav/principals/', body, depth='0')).status == 401

  searchable = await alice.report('/dav/principals/', '<D:principal-search-property-set/>', depth='0')
  assert searchable.status == 200
  assert searchable.find('//D:principal-search-property/D:prop/D:displayname')


async def test_expand_property_and_principal_match(alice: Dav) -> None:
  body = '<D:expand-property><D:property name="owner"><D:property name="displayname"/></D:property></D:expand-property>'
  expanded = await alice.report(CALENDAR, body, depth='0')
  assert expanded.texts('//D:owner/D:response/D:propstat/D:prop/D:displayname') == ['Alice']

  match = await alice.report('/dav/principals/', '<D:principal-match><D:self/></D:principal-match>', depth='0')
  assert match.hrefs == ['/dav/principals/alice/']


async def test_a_reader_cannot_change_properties_through_their_own_link(alice: Dav, bob: Dav) -> None:
  """The link to a shared calendar lies in the reader's home; only name and colour there are their own."""
  assert (await alice.proppatch(CALENDAR, set_='<X:note xmlns:X="urn:x">of the owner</X:note>')).status == 207
  assert (await alice.request('ACL', CALENDAR, bob_gets('D:read'))).status == 200
  bind = f'<D:bind><D:segment>alice</D:segment><D:href>{CALENDAR}</D:href></D:bind>'
  assert (await bob.request('BIND', '/dav/calendars/bob/', bind)).status == 201
  link = '/dav/calendars/bob/alice/'

  assert 'HTTP/1.1 200' in (await bob.proppatch(link, set_='<D:displayname>Mine</D:displayname>')).text
  for change in (
    {'set_': '<X:note xmlns:X="urn:x">of the reader</X:note>'},
    {'remove': '<X:note xmlns:X="urn:x"/>'},
    {'set_': '<X:new xmlns:X="urn:x">x</X:new>'},
  ):
    assert 'HTTP/1.1 403' in (await bob.proppatch(link, **change)).text

  assert 'of the owner' in (await alice.propfind(CALENDAR, 'X:note xmlns:X="urn:x"')).text
