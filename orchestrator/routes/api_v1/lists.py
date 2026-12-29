# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""``/api/v1/lists`` — the household's shared lists, held by Home Assistant (LUM-1198).

Every signed-in member sees every list and may add and tick. An error body carries a ``code``
and nothing else: never an address, an item or a list name.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated
from typing import TypeVar

from auth import get_user
from authz import require_user
from csrf import require_same_origin
from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Path
from fastapi import Request
from models.lists import HouseListOut
from models.lists import ListItemAddRequest
from models.lists import ListItemAddResponse
from models.lists import ListItemDoneRequest
from models.lists import ListItemDoneResponse
from models.lists import ListItemOut
from models.lists import ListsResponse
from rate_limit import RequestRateLimiter
from services.house import lists as house_lists
from services.house.errors import HouseBusy
from services.house.errors import HouseNotConnected
from services.house.errors import HouseReadError
from services.house.errors import HouseWriteError

router = APIRouter(
    prefix="/api/v1/lists",
    tags=["v1-lists"],
    dependencies=[Depends(require_user)],
)

_write_limiter = RequestRateLimiter(max_requests=60, window_seconds=60.0)

_ListId = Annotated[str, Path(pattern=r"^todo\.[a-z0-9_]+$", max_length=255)]
_T = TypeVar("_T")

_UNREACHABLE = (503, "home_assistant_unreachable")
_BUSY = (503, "house_busy")
_UNKNOWN = (504, "list_write_unknown")
_REFUSED = (409, "list_refused")
#: What a write that did not get through is called; ``timeout``/``unreachable`` may be there.
_WRITE_ERRORS = {
    "auth": _UNREACHABLE,
    "rejected": _REFUSED,
    "timeout": _UNKNOWN,
    "unreachable": _UNKNOWN,
    "busy": _BUSY,
    "deadline": _BUSY,
}


def _error(status: int, code: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code})


def _mapped(call: Callable[[], _T]) -> _T:
    try:
        return call()
    except HouseNotConnected:
        raise _error(409, "house_not_connected") from None
    except HouseReadError:
        raise _error(*_UNREACHABLE) from None
    except HouseBusy:
        raise _error(*_BUSY) from None
    except house_lists.ListNotFound:
        raise _error(404, "list_not_found") from None
    except house_lists.ListReadOnly:
        raise _error(409, "list_read_only") from None
    except house_lists.ItemGone:
        raise _error(404, "item_not_found") from None
    except HouseWriteError as exc:
        raise _error(*_WRITE_ERRORS[exc.code]) from None
    except house_lists.ListWriteStopped as stop:
        if stop.unclear is not None:
            raise _error(*_UNKNOWN) from None
        # Nothing was sent, so an ``unreachable`` here is not "may be there".
        sent_nothing = _UNREACHABLE if stop.code == "unreachable" else _WRITE_ERRORS[stop.code]
        raise _error(*sent_nothing) from None


def _limit_writes(request: Request) -> None:
    if not _write_limiter.check(get_user(request).user_id):
        raise _error(429, "rate_limited")


_WRITE = [Depends(require_same_origin), Depends(_limit_writes)]


def _out(lst: house_lists.HouseList) -> HouseListOut:
    # Open items come first, so a cut takes ticked ones before open ones.
    shown = lst.items[: house_lists.MAX_ITEMS_SHOWN]
    return HouseListOut(
        id=lst.entity_id,
        name=lst.name,
        can_add=lst.can_add,
        can_tick=lst.can_tick,
        readable=lst.readable,
        items=[ListItemOut(uid=i.uid, text=i.text, done=i.done) for i in shown],
        more=len(lst.items) - len(shown),
    )


@router.get("", response_model=ListsResponse)
def get_lists() -> ListsResponse:
    return ListsResponse(lists=[_out(lst) for lst in _mapped(house_lists.read_lists)])


@router.post("/{list_id}/items", response_model=ListItemAddResponse, dependencies=_WRITE)
def add_list_item(list_id: _ListId, body: ListItemAddRequest) -> ListItemAddResponse:
    if house_lists.clean_text(body.text) is None:
        raise _error(422, "bad_text")
    done = _mapped(lambda: house_lists.add_items(list_id, [body.text]))
    return ListItemAddResponse(result="added" if done.added else "already_there")


@router.patch("/{list_id}/items", response_model=ListItemDoneResponse, dependencies=_WRITE)
def set_list_item_done(list_id: _ListId, body: ListItemDoneRequest) -> ListItemDoneResponse:
    _mapped(lambda: house_lists.set_done(list_id, body.uid, body.done))
    return ListItemDoneResponse()
