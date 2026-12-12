"""CardDAV: address books, validation, queries, vCard versions (RFC 6352)."""

import pytest

from tests.dav import Dav, card

pytestmark = pytest.mark.anyio

CONTACTS = '/dav/addressbooks/alice/default/'


def query(filters: str, *, test: str = 'anyof', data: str = '', limit: str = '') -> str:
  return (
    f'<A:addressbook-query><D:prop><D:getetag/><A:address-data{data}</D:prop><A:filter test="{test}">{filters}</A:filter>{limit}</A:addressbook-query>'
  ).replace('<A:address-data<', '<A:address-data/><')


def contains(prop: str, text: str, match_type: str = 'contains') -> str:
  return f'<A:prop-filter name="{prop}"><A:text-match match-type="{match_type}">{text}</A:text-match></A:prop-filter>'


async def test_cards_are_stored_exactly_and_found(alice: Dav) -> None:
  ann = card('ann', 'Ann', 'EMAIL;TYPE=work:ann@example.org', 'item1.TEL:+352 1', 'item1.X-ABLabel:Boat')
  assert (await alice.put(f'{CONTACTS}ann.vcf', ann)).status == 201
  await alice.put(f'{CONTACTS}ben.vcf', card('ben', 'Ben', 'EMAIL:ben@example.com'))
  assert (await alice.get(f'{CONTACTS}ann.vcf')).text == ann

  found = await alice.report(CONTACTS, query(contains('EMAIL', 'EXAMPLE.ORG')))
  assert found.hrefs == [f'{CONTACTS}ann.vcf']
  assert (await alice.report(CONTACTS, query(contains('FN', 'b', 'starts-with')))).hrefs == [f'{CONTACTS}ben.vcf']
  both = contains('FN', 'ann') + contains('EMAIL', 'example.com')
  assert len((await alice.report(CONTACTS, query(both))).hrefs) == 2
  assert (await alice.report(CONTACTS, query(both, test='allof'))).hrefs == []


async def test_a_limited_query_says_that_it_is_truncated(alice: Dav) -> None:
  for name in ('ann', 'ben'):
    await alice.put(f'{CONTACTS}{name}.vcf', card(name, name))

  answer = await alice.report(CONTACTS, query('', limit='<A:limit><A:nresults>1</A:nresults></A:limit>'))

  assert answer.hrefs == [f'{CONTACTS}ann.vcf', CONTACTS]
  assert answer.find('//D:error/D:number-of-matches-within-limits')


async def test_address_data_is_converted_and_reduced_on_request(alice: Dav) -> None:
  await alice.put(f'{CONTACTS}ann.vcf', card('ann', 'Ann', 'EMAIL:ann@example.org', 'NOTE:x'))
  body = (
    '<A:addressbook-multiget><D:prop><A:address-data content-type="text/vcard" version="{}"><A:prop name="VERSION"/><A:prop name="FN"/></A:address-data></D:prop>'
    f'<D:href>{CONTACTS}ann.vcf</D:href></A:addressbook-multiget>'
  )
  data = (await alice.report(CONTACTS, body.format('4.0'))).texts('//A:address-data')[0]

  assert data.splitlines() == ['BEGIN:VCARD', 'VERSION:4.0', 'FN:Ann', 'END:VCARD']
  assert (await alice.report(CONTACTS, body.format('2.1'))).condition == 'supported-address-data'


@pytest.mark.parametrize(
  'data',
  [
    'BEGIN:VCARD\r\nVERSION:3.0\r\nFN:No uid\r\nEND:VCARD\r\n',
    'BEGIN:VCARD\r\nVERSION:2.1\r\nUID:a\r\nFN:Old\r\nEND:VCARD\r\n',
    'BEGIN:VCARD\r\nVERSION:3.0\r\nUID:a\r\nEND:VCARD\r\n',
    'nonsense BEGIN:VCARD',
  ],
)
async def test_invalid_cards_are_refused(alice: Dav, data: str) -> None:
  answer = await alice.put(f'{CONTACTS}a.vcf', data)

  assert (answer.status, answer.condition) == (403, 'valid-address-data')


async def test_the_uid_is_unique(alice: Dav) -> None:
  await alice.put(f'{CONTACTS}a.vcf', card('a', 'Ann'))

  answer = await alice.put(f'{CONTACTS}b.vcf', card('a', 'Ann'))

  assert (answer.status, answer.condition) == (409, 'no-uid-conflict')


async def test_an_address_book_as_one_file(alice: Dav) -> None:
  for name in ('ann', 'ben'):
    await alice.put(f'{CONTACTS}{name}.vcf', card(name, name))

  answer = await alice.get(CONTACTS)

  assert answer.headers['content-type'].startswith('text/vcard')
  assert answer.text.count('BEGIN:VCARD') == 2
