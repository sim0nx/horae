"""Helpers of the DAV tests: a client speaking WebDAV, and calendar and contact data."""

import dataclasses
from collections.abc import Iterable

import httpx2
from lxml import etree

NS = {
  'D': 'DAV:',
  'C': 'urn:ietf:params:xml:ns:caldav',
  'A': 'urn:ietf:params:xml:ns:carddav',
  'CS': 'http://calendarserver.org/ns/',
  'I': 'http://apple.com/ns/ical/',
}
_XMLNS = ' '.join(f'xmlns:{prefix}="{uri}"' for prefix, uri in NS.items())


def xml(text: str) -> bytes:
  """A request body; the namespaces D, C, A, CS and I are declared on its root element."""
  name_end = min(index for index in (text.find(' '), text.find('>'), text.find('/>')) if index > 0)
  return f'<?xml version="1.0" encoding="utf-8"?>{text[:name_end]} {_XMLNS}{text[name_end:]}'.encode()


def event(uid: str, *, start: str = '20260302T090000Z', end: str = '20260302T100000Z', summary: str = 'Meeting', **props: str) -> str:
  """A calendar object with one VEVENT; keyword arguments become properties (`_` = `-`)."""
  lines = [f'{name.upper().replace("_", "-")}:{value}' for name, value in props.items()]
  return calendar('BEGIN:VEVENT', f'UID:{uid}', 'DTSTAMP:20260101T000000Z', f'DTSTART:{start}', f'DTEND:{end}', f'SUMMARY:{summary}', *lines, 'END:VEVENT')


def calendar(*lines: str) -> str:
  """A VCALENDAR around some lines, folded where needed."""
  content = ['BEGIN:VCALENDAR', 'VERSION:2.0', 'PRODID:-//test//EN', *lines, 'END:VCALENDAR']
  return ''.join(f'{folded}\r\n' for line in content for folded in _fold(line))


def _fold(line: str) -> Iterable[str]:
  yield line[:70]
  for index in range(70, len(line), 70):
    yield f' {line[index : index + 70]}'


def card(uid: str, name: str, *lines: str, version: str = '3.0') -> str:
  """A vCard."""
  return ''.join(f'{line}\r\n' for line in ['BEGIN:VCARD', f'VERSION:{version}', f'UID:{uid}', f'FN:{name}', f'N:{name};;;;', *lines, 'END:VCARD'])


@dataclasses.dataclass(frozen=True, slots=True)
class Answer:
  """A response with its XML body, if it has one."""

  status: int
  headers: httpx2.Headers
  text: str

  @property
  def root(self) -> etree._Element:
    return etree.fromstring(self.text.encode())

  def find(self, path: str) -> list[etree._Element]:
    """Elements by XPath with the usual prefixes."""
    found = self.root.xpath(path, namespaces=NS)
    assert isinstance(found, list)
    return [item for item in found if isinstance(item, etree._Element)]

  def texts(self, path: str) -> list[str]:
    """Text of the elements found by an XPath."""
    return [(item.text or '').strip() for item in self.find(path)]

  @property
  def hrefs(self) -> list[str]:
    """URLs of the responses of a multistatus."""
    return self.texts('/D:multistatus/D:response/D:href')

  @property
  def condition(self) -> str:
    """Local name of the violated precondition."""
    return str(etree.QName(self.find('/D:error/*[1]')[0]).localname)


@dataclasses.dataclass(frozen=True, slots=True)
class Dav:
  """A DAV client of one account (or anonymous)."""

  client: httpx2.AsyncClient
  token: str | None = None

  async def request(self, method: str, url: str, body: str | bytes = b'', **headers: str) -> Answer:
    """Send a request; `_` in header names stands for `-`, XML bodies are completed by `xml`."""
    sent = {name.replace('_', '-'): value for name, value in headers.items()}
    if self.token is not None:
      sent['Authorization'] = f'Bearer {self.token}'
    content = xml(body) if isinstance(body, str) and body.startswith('<') else body
    response = await self.client.request(method, url, content=content, headers=sent)
    return Answer(response.status_code, response.headers, response.text)

  async def put(self, url: str, data: str, **headers: str) -> Answer:
    return await self.request('PUT', url, data.encode(), **({'Content_Type': 'text/vcard' if 'BEGIN:VCARD' in data else 'text/calendar'} | headers))

  async def get(self, url: str, **headers: str) -> Answer:
    return await self.request('GET', url, **headers)

  async def propfind(self, url: str, *props: str, depth: str = '0', **headers: str) -> Answer:
    body = f'<D:propfind><D:prop>{"".join(f"<{name}/>" for name in props)}</D:prop></D:propfind>' if props else b''
    return await self.request('PROPFIND', url, body, Depth=depth, **headers)

  async def proppatch(self, url: str, *, set_: str = '', remove: str = '') -> Answer:
    body = f'<D:set><D:prop>{set_}</D:prop></D:set>' * bool(set_) + f'<D:remove><D:prop>{remove}</D:prop></D:remove>' * bool(remove)
    return await self.request('PROPPATCH', url, f'<D:propertyupdate>{body}</D:propertyupdate>')

  async def report(self, url: str, body: str, depth: str = '1', **headers: str) -> Answer:
    return await self.request('REPORT', url, body, Depth=depth, **headers)

  async def sync(self, url: str, token: str = '') -> tuple[dict[str, str], str]:
    """`sync-collection`: the status of every changed member (by its last URL segment), and the new token."""
    body = f'<D:sync-collection><D:sync-token>{token}</D:sync-token><D:sync-level>1</D:sync-level><D:prop><D:getetag/></D:prop></D:sync-collection>'
    answer = await self.report(url, body, depth='0')
    assert answer.status == 207, answer.text
    changes = {}
    for response in answer.find('/D:multistatus/D:response'):
      status = response.xpath('string(D:status)', namespaces=NS) or response.xpath('string(D:propstat/D:status)', namespaces=NS)
      changes[str(response.xpath('string(D:href)', namespaces=NS)).rpartition('/')[2]] = str(status).split()[1]
    return changes, answer.texts('/D:multistatus/D:sync-token')[0]
