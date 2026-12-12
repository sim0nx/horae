"""Errors of the DAV layer: an HTTP status plus the violated precondition (RFC 4918 §16)."""

from backend.dav.xml import Element, cal, card, dav, element


class DavError(Exception):
  """Raised to refuse a request; DAV answers with `DAV:error`, the JSON API with problem details.

  Args:
    status: HTTP status code.
    message: What is wrong, for people.
    condition: Clark name of the violated precondition.
    content: Children of the precondition element.
    headers: Extra response headers.
  """

  def __init__(
    self, status: int, message: str, condition: str | None = None, *, content: tuple[Element, ...] = (), headers: dict[str, str] | None = None
  ) -> None:
    super().__init__(message)
    self.status = status
    self.message = message
    self.condition = condition
    self.content = content
    self.headers = headers or {}

  def body(self) -> Element | None:
    """The `DAV:error` document.

    Returns:
      The element, or None without a precondition.
    """
    if self.condition is None:
      return None
    return element(dav('error'), element(self.condition, *self.content), element(dav('responsedescription'), text=str(self)))


def not_found() -> DavError:
  """404.

  Returns:
    The error.
  """
  return DavError(404, 'not found')


def need_privileges(url: str, *privileges: str) -> DavError:
  """403 with `DAV:need-privileges` (RFC 3744 §7.1.1).

  Args:
    url: The resource.
    *privileges: Clark names of the missing privileges.

  Returns:
    The error.
  """
  resources = tuple(element(dav('resource'), element(dav('href'), text=url), element(dav('privilege'), element(privilege))) for privilege in privileges)
  return DavError(403, 'permission denied', dav('need-privileges'), content=resources)


def calendar_condition(name: str, message: str, status: int = 403) -> DavError:
  """A violated CalDAV precondition.

  Args:
    name: Local name in the CalDAV namespace.
    message: What is wrong.
    status: HTTP status.

  Returns:
    The error.
  """
  return DavError(status, message, cal(name))


def card_condition(name: str, message: str, status: int = 403) -> DavError:
  """A violated CardDAV precondition.

  Args:
    name: Local name in the CardDAV namespace.
    message: What is wrong.
    status: HTTP status.

  Returns:
    The error.
  """
  return DavError(status, message, card(name))
