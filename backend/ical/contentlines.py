"""Lossless reading and writing of iCalendar and vCard content lines (RFC 5545 §3.1, RFC 6350 §3.2-3.3, RFC 6868).

Objects are stored and returned exactly as received. Where the server has to look into or rewrite one (filters,
partial retrieval, scheduling), it works on this tree: unknown properties and parameters survive unchanged.
"""

import dataclasses
import re
from collections.abc import Iterator

FOLD_OCTETS = 75
MAX_DEPTH = 8
_NAME = re.compile(r'^(?:([A-Za-z0-9-]+)\.)?([A-Za-z0-9-]+)')
_PARAM_NAME = re.compile(r'[A-Za-z0-9-]+')
_CONTROL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
# what XML cannot hold besides control characters; only refused for new objects, so that old ones stay readable
_NOT_XML = re.compile(r'[\ud800-\udfff\ufffe\uffff]')
_CARET = {'^n': '\n', '^^': '^', "^'": '"'}
_TEXT_ESCAPES = {'\\n': '\n', '\\N': '\n', '\\,': ',', r'\;': ';', '\\\\': '\\'}


class ContentLineError(ValueError):
  """The text is not a well-formed iCalendar or vCard stream."""


@dataclasses.dataclass(slots=True)
class Prop:
  """One property line.

  Attributes:
    name: Property name, upper case.
    value: Raw (still escaped) value.
    params: Parameter values by upper-case name, decoded.
    group: vCard property group.
  """

  name: str
  value: str
  params: dict[str, list[str]] = dataclasses.field(default_factory=dict)
  group: str | None = None

  def param(self, name: str) -> str | None:
    """First value of a parameter.

    Args:
      name: Upper-case parameter name.

    Returns:
      The value, if present.
    """
    return next(iter(self.params.get(name, ())), None)

  @property
  def text(self) -> str:
    """The value with TEXT escapes resolved.

    Returns:
      The unescaped value.
    """
    return unescape(self.value)


@dataclasses.dataclass(slots=True)
class Component:
  """A `BEGIN`/`END` block.

  Attributes:
    name: Component name, upper case.
    props: Its properties, in order.
    children: Nested components, in order.
  """

  name: str
  props: list[Prop] = dataclasses.field(default_factory=list)
  children: list['Component'] = dataclasses.field(default_factory=list)

  def get(self, name: str) -> Prop | None:
    """First property with a name.

    Args:
      name: Upper-case property name.

    Returns:
      The property, if present.
    """
    return next((prop for prop in self.props if prop.name == name), None)

  def all(self, name: str) -> list[Prop]:
    """Every property with a name.

    Args:
      name: Upper-case property name.

    Returns:
      The properties.
    """
    return [prop for prop in self.props if prop.name == name]

  def value(self, name: str, default: str = '') -> str:
    """Unescaped value of the first property with a name.

    Args:
      name: Upper-case property name.
      default: Returned if there is none.

    Returns:
      The value.
    """
    prop = self.get(name)
    return prop.text if prop is not None else default

  def set(self, name: str, value: str, params: dict[str, list[str]] | None = None) -> None:
    """Replace every property with a name by one.

    Args:
      name: Upper-case property name.
      value: Raw (escaped) value.
      params: Parameters.
    """
    index = next((index for index, prop in enumerate(self.props) if prop.name == name), len(self.props))
    self.remove(name)
    self.props.insert(index, Prop(name, value, params or {}))

  def remove(self, *names: str) -> None:
    """Drop properties.

    Args:
      *names: Upper-case property names.
    """
    self.props = [prop for prop in self.props if prop.name not in names]

  def copy(self) -> 'Component':
    """An independent copy.

    Returns:
      The copy.
    """
    props = [Prop(prop.name, prop.value, {name: list(values) for name, values in prop.params.items()}, prop.group) for prop in self.props]
    return Component(self.name, props, [child.copy() for child in self.children])


def unescape(value: str) -> str:
  """Resolve TEXT escapes (RFC 5545 §3.3.11).

  Args:
    value: The raw value.

  Returns:
    The plain text.
  """
  return re.sub(r'\\[nN,;\\]', lambda match: _TEXT_ESCAPES[match.group(0)], value)


def escape(text: str) -> str:
  """Escape plain text for a TEXT value.

  Args:
    text: The plain text.

  Returns:
    The raw value.
  """
  return text.replace('\\', '\\\\').replace(';', r'\;').replace(',', '\\,').replace('\r\n', '\\n').replace('\n', '\\n')


def check_characters(text: str) -> None:
  """Refuse characters that DAV answers cannot contain: the object would break them for everybody who gets it.

  Args:
    text: iCalendar or vCard data to be stored.

  Raises:
    ContentLineError: If there is one.
  """
  if _NOT_XML.search(text):
    raise ContentLineError('the data contains characters that are not allowed')


def _unfold(text: str) -> Iterator[str]:
  for line in re.sub(r'\r?\n[ \t]', '', text).replace('\r\n', '\n').split('\n'):
    if line.strip():
      yield line


def _parse_params(line: str, position: int) -> tuple[dict[str, list[str]], int]:
  params: dict[str, list[str]] = {}
  while position < len(line) and line[position] == ';':
    match = _PARAM_NAME.match(line, position + 1)
    if match is None:
      raise ContentLineError(f'invalid parameter in: {line[:60]}')
    name = match.group(0).upper()
    position = match.end()
    values: list[str] = []
    if position >= len(line) or line[position] != '=':
      # vCard 2.1 style `TEL;HOME:`; not valid in iCalendar or vCard 3/4
      raise ContentLineError(f'parameter {name} has no value')
    while position < len(line) and line[position] in '=,':
      position += 1
      if position < len(line) and line[position] == '"':
        end = line.find('"', position + 1)
        if end < 0:
          raise ContentLineError(f'unterminated quoted parameter {name}')
        values.append(line[position + 1 : end])
        position = end + 1
      else:
        end = position
        while end < len(line) and line[end] not in ',;:"':
          end += 1
        values.append(line[position:end])
        position = end
    params.setdefault(name, []).extend(re.sub(r"\^[n^']", lambda found: _CARET[found.group(0)], value) for value in values)
  return params, position


def parse_line(line: str) -> Prop:
  """Parse one unfolded content line.

  Args:
    line: The line.

  Returns:
    The property.

  Raises:
    ContentLineError: If it is malformed.
  """
  match = _NAME.match(line)
  if match is None:
    raise ContentLineError(f'invalid content line: {line[:60]}')
  params, position = _parse_params(line, match.end())
  if position >= len(line) or line[position] != ':':
    raise ContentLineError(f'invalid content line: {line[:60]}')
  return Prop(match.group(2).upper(), line[position + 1 :], params, match.group(1))


def parse(text: str) -> list[Component]:
  """Parse a stream of components.

  Args:
    text: iCalendar or vCard data.

  Returns:
    The top-level components.

  Raises:
    ContentLineError: If the stream is malformed.
  """
  if _CONTROL.search(text):
    raise ContentLineError('control characters are not allowed')
  roots: list[Component] = []
  stack: list[Component] = []
  for line in _unfold(text.removeprefix('\ufeff')):
    prop = parse_line(line)
    if prop.name == 'BEGIN':
      component = Component(prop.value.strip().upper())
      (stack[-1].children if stack else roots).append(component)
      stack.append(component)
      if len(stack) > MAX_DEPTH:
        raise ContentLineError('components are nested too deeply')
    elif prop.name == 'END':
      if not stack or stack[-1].name != prop.value.strip().upper():
        raise ContentLineError(f'unexpected END:{prop.value[:40]}')
      stack.pop()
    elif stack:
      stack[-1].props.append(prop)
    else:
      raise ContentLineError(f'property {prop.name} outside of a component')
  if stack:
    raise ContentLineError(f'missing END:{stack[-1].name}')
  return roots


def _fold(line: str) -> str:
  data = line.encode()
  if len(data) <= FOLD_OCTETS:
    return line
  parts = []
  start, limit = 0, FOLD_OCTETS
  while start < len(data):
    end = min(start + limit, len(data))
    while end < len(data) and data[end] & 0xC0 == 0x80:  # never split a UTF-8 sequence
      end -= 1
    parts.append(data[start:end].decode())
    start, limit = end, FOLD_OCTETS - 1
  return '\r\n '.join(parts)


def _format_param(value: str) -> str:
  value = value.replace('^', '^^').replace('\n', '^n').replace('"', "^'")
  return f'"{value}"' if any(char in value for char in ',;:') else value


def format_prop(prop: Prop) -> str:
  """Write one property as a folded content line.

  Args:
    prop: The property.

  Returns:
    The line without its final line break.
  """
  params = ''.join(f';{name}={",".join(_format_param(value) for value in values)}' for name, values in prop.params.items())
  group = f'{prop.group}.' if prop.group is not None else ''
  line = f'{group}{prop.name}{params}:{prop.value}'
  if '\n' in line or '\r' in line:  # would start another property; a line break in a text is written as \\n
    line = line.replace('\r', '').replace('\n', '')
  return _fold(line)


def serialize(component: Component) -> str:
  """Write a component.

  Args:
    component: The component.

  Returns:
    Folded lines with CRLF line breaks.
  """
  lines = [f'BEGIN:{component.name}', *(format_prop(prop) for prop in component.props)]
  body = '\r\n'.join(lines) + '\r\n' + ''.join(serialize(child) for child in component.children)
  return f'{body}END:{component.name}\r\n'
