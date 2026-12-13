"""XML of WebDAV requests and responses (lxml, without DTDs, entities or network access)."""

import dataclasses
import re
from collections.abc import AsyncIterable, AsyncIterator, Iterable

from lxml import etree

from backend.dav.privileges import CALDAV_NS, DAV_NS

CARDDAV_NS = 'urn:ietf:params:xml:ns:carddav'
CALSERVER_NS = 'http://calendarserver.org/ns/'
APPLE_NS = 'http://apple.com/ns/ical/'
NSMAP = {'D': DAV_NS, 'C': CALDAV_NS, 'A': CARDDAV_NS, 'CS': CALSERVER_NS, 'I': APPLE_NS}
MEDIA_TYPE = 'application/xml; charset=utf-8'
MAX_DEPTH = 50

# what XML 1.0 §2.2 allows; names come from the JSON API and from single sign-on too
_NOT_XML = re.compile('[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')

Element = etree._Element  # noqa: SLF001  # lxml has no public name for the element type


class XmlError(ValueError):
  """The request body is not the expected XML."""


def dav(name: str) -> str:
  """Clark name in the `DAV:` namespace.

  Args:
    name: Local name.

  Returns:
    The qualified name.
  """
  return f'{{{DAV_NS}}}{name}'


def cal(name: str) -> str:
  """Clark name in the CalDAV namespace.

  Args:
    name: Local name.

  Returns:
    The qualified name.
  """
  return f'{{{CALDAV_NS}}}{name}'


def card(name: str) -> str:
  """Clark name in the CardDAV namespace.

  Args:
    name: Local name.

  Returns:
    The qualified name.
  """
  return f'{{{CARDDAV_NS}}}{name}'


def calserver(name: str) -> str:
  """Clark name in the calendarserver.org namespace.

  Args:
    name: Local name.

  Returns:
    The qualified name.
  """
  return f'{{{CALSERVER_NS}}}{name}'


def apple(name: str) -> str:
  """Clark name in Apple's iCal namespace.

  Args:
    name: Local name.

  Returns:
    The qualified name.
  """
  return f'{{{APPLE_NS}}}{name}'


def element(tag: str, *children: Element, text: str | None = None, **attributes: str) -> Element:
  """Create an element.

  Args:
    tag: Clark name.
    *children: Child elements.
    text: Text content.
    **attributes: Attributes (`_` in names becomes `-`).

  Returns:
    The element.
  """
  node = etree.Element(tag, {name.replace('_', '-'): value for name, value in attributes.items()}, nsmap=NSMAP)
  if text is not None:
    node.text = _NOT_XML.sub('\ufffd', text)  # one bad character must not make the whole answer fail
  for child in children:
    node.append(child)
  return node


def href(value: str) -> Element:
  """A `DAV:href`.

  Args:
    value: The (already percent-encoded) URL.

  Returns:
    The element.
  """
  return element(dav('href'), text=value)


def parse(body: bytes) -> Element:
  """Parse a request body.

  Args:
    body: The body.

  Returns:
    The root element, without comments and processing instructions.

  Raises:
    XmlError: If it is malformed or has a document type declaration.
  """
  parser = etree.XMLParser(
    resolve_entities=False, load_dtd=False, no_network=True, dtd_validation=False, huge_tree=False, remove_comments=True, remove_pis=True
  )
  try:
    root = etree.fromstring(body, parser)
  except etree.XMLSyntaxError as exc:
    raise XmlError(f'malformed XML: {exc.msg}') from exc
  if root.getroottree().docinfo.doctype:
    raise XmlError('document type declarations are not allowed')
  return root


def parse_fragment(text: str) -> Element:
  """Read back an element stored with `to_text`.

  Args:
    text: The serialised element.

  Returns:
    The element.
  """
  return parse(text.encode())


def to_text(node: Element) -> str:
  """Serialise an element for storage.

  Args:
    node: The element.

  Returns:
    Self-contained XML.
  """
  return etree.tostring(node, encoding='unicode', with_tail=False)


def to_bytes(node: Element) -> bytes:
  """Serialise a response document.

  Args:
    node: The root element.

  Returns:
    The document with an XML declaration.
  """
  return etree.tostring(node, encoding='utf-8', xml_declaration=True)


def children(node: Element, tag: str) -> list[Element]:
  """Direct children with a name.

  Args:
    node: The parent.
    tag: Clark name.

  Returns:
    The children.
  """
  return [child for child in node if child.tag == tag]


def child(node: Element, tag: str) -> Element | None:
  """First direct child with a name.

  Args:
    node: The parent.
    tag: Clark name.

  Returns:
    The child, if any.
  """
  return next(iter(children(node, tag)), None)


def name_of(node: Element) -> str:
  """Clark name of an element.

  Args:
    node: The element.

  Returns:
    The name.
  """
  return str(node.tag)


def text_of(node: Element | None) -> str:
  """Text content without surrounding whitespace.

  Args:
    node: The element, or None.

  Returns:
    The text, '' if there is none.
  """
  return (node.text or '').strip() if node is not None else ''


@dataclasses.dataclass(slots=True)
class PropStat:
  """Properties of one resource by status.

  Attributes:
    found: Properties with a value (200).
    failed: Property names by error status.
    conditions: Precondition element per error status (`DAV:error`).
  """

  found: list[Element] = dataclasses.field(default_factory=list)
  failed: dict[int, list[str]] = dataclasses.field(default_factory=dict)
  conditions: dict[int, str] = dataclasses.field(default_factory=dict)


STATUS_LINES = {
  200: 'HTTP/1.1 200 OK',
  401: 'HTTP/1.1 401 Unauthorized',
  403: 'HTTP/1.1 403 Forbidden',
  404: 'HTTP/1.1 404 Not Found',
  409: 'HTTP/1.1 409 Conflict',
  423: 'HTTP/1.1 423 Locked',
  424: 'HTTP/1.1 424 Failed Dependency',
  500: 'HTTP/1.1 500 Internal Server Error',
  507: 'HTTP/1.1 507 Insufficient Storage',
}


def status(code: int) -> Element:
  """A `DAV:status`.

  Args:
    code: HTTP status code.

  Returns:
    The element.
  """
  return element(dav('status'), text=STATUS_LINES[code])


def response(url: str, stats: PropStat, *, minimal: bool = False) -> Element:
  """A `DAV:response` with properties.

  Args:
    url: The resource.
    stats: Its properties.
    minimal: Leave out properties that were not found (`Prefer: return=minimal`, RFC 8144).

  Returns:
    The element.
  """
  node = element(dav('response'), href(url))
  failed = {code: names for code, names in stats.failed.items() if not (minimal and code == 404)}
  if stats.found or not failed:
    node.append(element(dav('propstat'), element(dav('prop'), *stats.found), status(200)))
  for code, names in failed.items():
    propstat = element(dav('propstat'), element(dav('prop'), *(element(name) for name in names)), status(code))
    if code in stats.conditions:
      propstat.append(element(dav('error'), element(stats.conditions[code])))
    node.append(propstat)
  return node


def status_response(url: str, code: int, *conditions: str) -> Element:
  """A `DAV:response` with only a status (e.g. removed members).

  Args:
    url: The resource.
    code: Its status.
    *conditions: Violated preconditions.

  Returns:
    The element.
  """
  node = element(dav('response'), href(url), status(code))
  if conditions:
    node.append(element(dav('error'), *(element(name) for name in conditions)))
  return node


def multistatus(responses: Iterable[Element], *extra: Element) -> Element:
  """A `DAV:multistatus`.

  Args:
    responses: The responses.
    *extra: Further elements (e.g. `DAV:sync-token`).

  Returns:
    The element.
  """
  return element(dav('multistatus'), *responses, *extra)


_DECLARATION = b"<?xml version='1.0' encoding='utf-8'?>\n"
_CLOSE = b'</D:multistatus>'


async def streamed_multistatus(parts: AsyncIterable[list[Element]]) -> AsyncIterator[bytes]:
  """A `DAV:multistatus` serialised part by part, as the parts arrive: never the whole document in memory.

  Each part is serialised inside a multistatus of its own whose tags are then cut off, so the namespaces are declared
  once at the top, as in a document serialised whole (lxml's incremental writer repeats them on every response).

  Args:
    parts: Lists of `DAV:response` elements.

  Yields:
    The document, bit by bit.
  """
  empty = etree.tostring(multistatus([]), encoding='utf-8')  # <D:multistatus xmlns:...="..."/>
  yield _DECLARATION + empty.removesuffix(b'/>') + b'>'
  async for nodes in parts:
    if nodes:
      text = etree.tostring(multistatus(nodes), encoding='utf-8')
      # the start tag holds only the fixed namespace URIs, so its first '>' ends it
      yield text[text.index(b'>') + 1 : -len(_CLOSE)]
  yield _CLOSE
