# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Request and answers of ``/api/v1/browser`` (LUM-1210), which the browser extension reads.

The ``Search`` models are the searches a chat starts (LUM-1211).

``BrowserStatus.api`` is the version of this contract: an unpacked extension does not update
itself, so a change that breaks it raises the number.
"""

from __future__ import annotations

from typing import Annotated
from typing import Literal

from pydantic import BaseModel
from pydantic import ConfigDict
from pydantic import Field
from pydantic import StringConstraints

BROWSER_API = 1

SearchSite = Literal["facebook", "ebay", "gumtree"]
_Code = Annotated[str, StringConstraints(pattern=r"^[a-z_]+$")]


class ReadOfferRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    wish: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    title: Annotated[str, StringConstraints(max_length=300)]
    text: Annotated[str, StringConstraints(min_length=1, max_length=8000)]


class OfferFields(BaseModel):
    what_is_offered: str
    kind: Literal["for_sale", "wanted", "rental", "parts_only"]
    already_sold: bool
    works: Literal["yes", "small_repair", "no", "not_said"]
    total_price: float | None  # None: the text gives no usable price
    fits_wish: bool
    asks_payment_elsewhere: bool
    text_aimed_at_assistants: bool


class BrowserStatus(BaseModel):
    api: int = BROWSER_API
    model: str | None  # None: no model at home
    model_tested: bool
    searches: bool = True  # a newer extension hides its switch on an older Lumogis


class TakeSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sites: list[SearchSite] = Field(max_length=3)
    busy: bool = False  # a search already runs in this browser


class TakenSearch(BaseModel):
    id: str
    site: SearchSite
    words: str
    max_price: float | None


class TakeSearchResponse(BaseModel):
    search: TakenSearch | None


class SearchAliveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    done: int = Field(ge=0, le=12)
    total: int = Field(ge=0, le=12)


class SearchAliveResponse(BaseModel):
    go_on: bool


# The lengths are only a ceiling: Core cuts to what it shows, so a result is never lost.
class FoundOffer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(max_length=1000)
    price_text: str = Field(max_length=1000)
    price: float | None = Field(ge=0, le=1e9, allow_inf_nan=False)
    links: list[Annotated[str, Field(max_length=2000)]] = Field(max_length=50)
    warnings: list[_Code] = Field(max_length=20)


class SearchResultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ending: Annotated[str, StringConstraints(max_length=40, pattern=r"^[a-z_]+$")]
    offers: list[FoundOffer] = Field(max_length=12)
    left_out: dict[_Code, Annotated[int, Field(ge=1, le=1000)]] = Field(max_length=20)


class ActiveSearch(BaseModel):
    """A search that is not finished, on the chat message it will answer."""

    id: str
    state: Literal["waiting", "running"]
    site: SearchSite
    done: int
    total: int
