"""POST to the scheduling outbox: free/busy time of several people (RFC 6638 §5)."""

from typing import TYPE_CHECKING

from backend.dav.context import Context, document
from backend.dav.errors import DavError, calendar_condition
from backend.dav.privileges import Privilege
from backend.dav.resources import Resource
from backend.dav.xml import Element, cal, element, href
from backend.db.base import utcnow
from backend.ical import calendar as ical
from backend.ical import contentlines, freebusy, itip, times
from backend.ical.contentlines import Component, ContentLineError
from backend.services import access, principals
from backend.services import freebusy as freebusy_service

if TYPE_CHECKING:
  import fastapi


def _request_of(ctx: Context) -> Component:
  if (ctx.header('content-type') or 'text/calendar').partition(';')[0].strip().lower() != 'text/calendar':
    raise calendar_condition('supported-calendar-data', 'expected text/calendar')
  try:
    roots = contentlines.parse(ctx.body.decode('utf-8'))
  except (UnicodeDecodeError, ContentLineError) as exc:
    raise calendar_condition('valid-calendar-data', str(exc)) from exc
  if len(roots) != 1 or roots[0].name != 'VCALENDAR':
    raise calendar_condition('valid-calendar-data', 'expected one VCALENDAR')
  found = [item for item in roots[0].children if item.name == 'VFREEBUSY']
  if len(found) != 1 or roots[0].value('METHOD').upper() != 'REQUEST':
    raise calendar_condition('valid-scheduling-message', 'expected a VFREEBUSY with METHOD:REQUEST')
  return found[0]


async def free_busy(ctx: Context, outbox: Resource) -> 'fastapi.Response':
  """Answer a free/busy request.

  Args:
    ctx: The request.
    outbox: The outbox it was posted to.

  Returns:
    A `CALDAV:schedule-response` with the answer of every attendee.

  Raises:
    DavError: With the violated precondition.
  """
  await ctx.require(outbox, Privilege.SEND_FREEBUSY)
  request = _request_of(ctx)
  sender = outbox.need_collection().owner
  organizer = request.get('ORGANIZER')
  if organizer is None or itip.normalize_address(organizer.value) != f'mailto:{sender.email}':
    raise calendar_condition('organizer-allowed', 'ORGANIZER must be the owner of the outbox')
  try:
    start, end = times.parse_utc(request.value('DTSTART')), times.parse_utc(request.value('DTEND'))
  except ValueError as exc:
    raise calendar_condition('valid-scheduling-message', 'DTSTART and DTEND must be UTC times') from exc
  attendees = request.all('ATTENDEE')
  if not start < end or not 0 < len(attendees) <= ctx.settings.dav.max_attendees:
    raise calendar_condition('valid-scheduling-message', 'the request needs a time window and attendees')

  answers = []
  for attendee in attendees:
    status, text = '3.7;Invalid calendar user', None
    principal = await principals.by_address(ctx.session, itip.normalize_address(attendee.value))
    if principal is not None:
      # what the principal granted; that everybody may look principals up must not count
      mask = await access.privileges_on_owner(ctx.session, ctx.caller, principal)
      if mask & (Privilege.QUERY_FREEBUSY | Privilege.READ_FREE_BUSY):
        try:
          periods = await freebusy_service.busy_of(
            ctx.session, principal, start, end, exclude_uid=request.value('X-CALENDARSERVER-MASK-UID') or None, limit=ctx.settings.dav.max_instances
          )
        except ical.TooManyInstancesError as exc:
          raise DavError(403, str(exc), cal('max-instances')) from exc
        props = [prop for prop in (request.get('UID'), organizer, attendee) if prop is not None]
        text = freebusy.to_vcalendar(periods, start, end, now=utcnow(), props=props, method='REPLY')
        status = '2.0;Success'
      else:
        status = '3.8;No authority'
    parts: list[Element] = [element(cal('recipient'), href(attendee.value)), element(cal('request-status'), text=status)]
    if text is not None:
      parts.append(element(cal('calendar-data'), text=text.replace('\r\n', '\n')))
    answers.append(element(cal('response'), *parts))
  return document(element(cal('schedule-response'), *answers), 200)
