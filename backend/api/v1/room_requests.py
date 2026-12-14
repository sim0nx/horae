"""Requests to rooms and resources that wait for one of their managers (outside the room's hours, `outside_hours = ask`)."""

import datetime as dt
import uuid

import fastapi
import pydantic

from backend.api import state as app_state
from backend.api.v1.access import CurrentCaller
from backend.api.v1.schemas import Strict
from backend.auth.principal import CurrentPrincipal
from backend.db.engine import DbSession
from backend.services import room_requests

router = fastapi.APIRouter(prefix='/room-requests', tags=['rooms'])


class RoomRequestOut(pydantic.BaseModel):
  """A request a room has not answered.

  Attributes:
    id: The room's copy of the meeting.
    room_id: The room.
    room_name: Its name.
    summary: What for.
    start: The next instance.
    end: Its end.
    organizer: Address of the organizer.
    organizer_name: Their name, if the request carries one.
    recurring: Whether the meeting repeats.
  """

  id: uuid.UUID
  room_id: uuid.UUID
  room_name: str
  summary: str
  start: dt.datetime
  end: dt.datetime
  organizer: str
  organizer_name: str
  recurring: bool


class RoomAnswer(Strict):
  """An answer for the room.

  Attributes:
    accept: Accept, or decline.
  """

  accept: bool


@router.get('')
async def list_requests(session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal) -> list[RoomRequestOut]:
  """Requests waiting in the rooms the caller may answer for, the next first.

  Args:
    session: The database session.
    caller: The caller.
    principal: The caller's account.

  Returns:
    The requests.
  """
  found = await room_requests.pending(session, caller, principal)
  return [
    RoomRequestOut(
      id=item.item_id,
      room_id=item.room_id,
      room_name=item.room_name,
      summary=item.summary,
      start=item.start,
      end=item.end,
      organizer=item.organizer,
      organizer_name=item.organizer_name,
      recurring=item.recurring,
    )
    for item in found
  ]


@router.post('/{item_id}/answer', status_code=204)
async def answer_request(
  item_id: uuid.UUID, body: RoomAnswer, request: fastapi.Request, *, session: DbSession, caller: CurrentCaller, principal: CurrentPrincipal
) -> None:
  """Accept or decline a request for the room; the organizer receives the answer, naming who gave it.

  Args:
    item_id: The room's copy of the meeting.
    body: The answer.
    request: The current request.
    session: The database session.
    caller: The caller.
    principal: The caller's account.
  """
  request.state.audit_target = ('event', str(item_id), '')
  await room_requests.answer(session, caller, principal, item_id, accept=body.accept, settings=app_state.settings(request).dav)
