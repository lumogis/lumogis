# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""The offers the browser sent back, as the text of the chat answer (LUM-1211). No model, no I/O.

Titles and price texts are strangers' words: scanned and made plain. Links are built again
here from their parts, so only an offer page of the searched site can be linked.
"""

from __future__ import annotations

import html
import re
import statistics
from collections.abc import Sequence
from urllib.parse import quote
from urllib.parse import unquote
from urllib.parse import urlsplit

from models.browser import FoundOffer
from services.agent_run import scan
from services.market_chat import AUTOLINK
from services.market_chat import SITES
from services.market_chat import Request
from services.market_chat import shown

TITLE_CHARS = 100
BEST = 5
MIN_FOR_USUAL = 5
_NOT_REAL = frozenset((123, 1234, 12345, 123456, 1111, 9999, 99999, 999999))
_NOT_COUNTED = frozenset(("small_repair", "no_price"))

_EBAY_HOSTS = tuple(
    f"www.ebay.{tld}" for tld in "com.au com co.uk de ca ie at ch fr it es nl".split()
)
_OFFER_PAGES = {
    "facebook": (("www.facebook.com",), re.compile(r"/marketplace/item/\d+")),
    "ebay": (_EBAY_HOSTS, re.compile(r"/itm/(?:[^/]+/)?\d+")),
    "gumtree": (("www.gumtree.com.au",), re.compile(r"/s-ad/")),
}

_SIGN = re.compile(
    r"(AU ?\$|US ?\$|C ?\$|\$|€|£|\bEUR(?:os?)?\b|\bAUD\b|\bUSD\b|\bGBP\b|\bCHF(?![a-z]))", re.I
)
_SIGNS = {
    "AU$": "AU $",
    "AUD": "AU $",
    "US$": "US $",
    "USD": "US $",
    "C$": "C $",
    "$": "$",
    "€": "€",
    "EUR": "€",
    "EURO": "€",
    "EUROS": "€",
    "£": "£",
    "GBP": "£",
    "CHF": "CHF ",
}

ENDINGS = {
    "stopped": "Stopped.",
    "sign_in": "{site} asks you to sign in. Do that in the browser on your computer, then ask me "
    "again.",
    "robot_check": "{site} wants to check that you're a person. Solve that in the browser on your "
    "computer, then ask me again.",
    "blocked": "{site} refused the page, or the internet connection was lost. If you are online, "
    "leave this site alone for a while.",
    "left_site": "The search stopped because its tab left {site}.",
    "left_page": "The search stopped because its tab went to another page.",
    "tab_closed": "The search stopped because its window on your computer was closed.",
    "no_search_field": "The browser couldn't find the search box of {site}.",
    "no_offers": "The browser found no offers on {site}.",
    "day_limit": "That's 100 pages on {site} today. Ask me again tomorrow.",
    "not_loaded": "A page of {site} didn't load.",
    "home_unreachable": "The browser couldn't reach Lumogis at home to have the offers read.",
    "disconnected": "Lumogis didn't accept the browser. Ask me again in a minute, or connect it "
    "again in Settings.",
    "model_unavailable": "The model at home couldn't read the offers.",
    "no_home_model": "Lumogis has no model at home that can read offers, or it isn't answering.",
    "mismatch": "The browser extension and your Lumogis don't fit together. Download it again in "
    "Settings.",
    "busy": "Your browser was already searching. Ask me again when it is done.",
}
ENDED_EARLY = "The search ended early."

WARNINGS = {
    "higher_total": "The text names a higher total than the price at the top.",
    "small_repair": "It needs a small repair.",
    "works_not_said": "The text doesn't say whether it works.",
    "no_price": "No price found.",
    "place_not_checked": "The place isn't checked.",
    "long_text": "The text is long, perhaps not read to the end.",
}
_UNREAD_FRAME = "The sellers' own descriptions weren't read."
_CHEAP = "Much cheaper than the others, so be careful."

_REASONS = {
    "sold": "already sold",
    "wanted": "someone looking to buy",
    "rental": "for rent",
    "parts_only": "for parts only",
    "broken": "not working",
    "too_expensive": "above your highest price",
    "no_fit": "not what you asked for",
    "pay_elsewhere": "asking for payment elsewhere",
    "aimed_at_assistants": "with text aimed at assistants",
    "unread": "not readable",
    "not_loaded": "with a page that didn't load",
    "gone": "gone",
    "refused": "with an address Lumogis doesn't open",
}


def usual_range(prices: Sequence[float]) -> tuple[float, float] | None:
    """The 25th and 75th percentile, or ``None`` with too few prices to say."""
    if len(prices) < MIN_FOR_USUAL:
        return None
    low, _, high = statistics.quantiles(prices, n=4, method="inclusive")
    return low, high


def _real(price: float | None) -> bool:
    return price is not None and price > 1 and price not in _NOT_REAL


def _sign(price_text: str) -> str:
    found = _SIGN.search(price_text)
    return _SIGNS.get(found[1].replace(" ", "").upper(), "") if found else ""


def _money(value: float, sign: str = "") -> str:
    return sign + (f"{value:,.0f}" if value == int(value) else f"{value:,.2f}")


def _rounded(value: float) -> float:
    return round(value) if value >= 10 else value


def _title(title: str) -> str:
    # Decoded first: the scan has to see what the chat would show.
    text, flagged = scan(" ".join(html.unescape(title).split()))
    if flagged:
        return "(title left out)"
    text = " ".join(text[:TITLE_CHARS].split())
    return AUTOLINK.sub("\u200b", shown(text)) or "(no title)"


def _link(site: str, links: Sequence[str]) -> str | None:
    """The first link that is an offer page of the site, without query and fragment."""
    hosts, offer_page = _OFFER_PAGES[site]
    for link in links:
        try:
            parts = urlsplit(link)
            host = parts.netloc.lower()  # with a user or a port it is on no list
            dotted = {".", ".."} & set(unquote(parts.path).split("/"))
            if parts.scheme == "https" and host in hosts and not dotted:
                if offer_page.match(parts.path):
                    return f"https://{host}{quote(parts.path, safe='/%-._~')}"
        except ValueError:
            continue
    return None


def _order(offer: FoundOffer) -> tuple[int, float]:
    """Cheapest first; placeholders and free ones after them; no price last."""
    if offer.price is None:
        return 2, 0
    return (0 if _real(offer.price) else 1), offer.price


def _prices_line(request: Request, offers: Sequence[FoundOffer]) -> tuple[str | None, float]:
    """The line about the prices, and the price below which an offer is suspiciously cheap."""
    counted = [o for o in offers if _real(o.price) and not _NOT_COUNTED & set(o.warnings)]
    prices = [o.price for o in counted]
    if len(prices) < 2:
        return None, 0
    signs = {_sign(o.price_text) for o in counted}
    sign = signs.pop() if len(signs) == 1 else ""
    upto = (
        f" among offers up to {_money(request.max_price)}" if request.max_price is not None else ""
    )
    lowest, highest = _money(min(prices), sign), _money(max(prices), sign)
    usual = usual_range(prices)
    if usual is None:
        return (
            f"**Prices:** {lowest} to {highest} (only {len(prices)} offers{upto}, too few to "
            "name a usual price)",
            0,
        )
    low, high = (_money(_rounded(v), sign) for v in usual)
    return (
        f"**Usual price:** {low} to {high} (the middle half of {len(prices)} offers that "
        f"fit{upto}; all of them: {lowest} to {highest})",
        usual[0] / 2,
    )


def _offer_line(number: int, site: str, offer: FoundOffer, cheap_below: float) -> str:
    if offer.price is None:
        price = "No price"
    elif offer.price == 0:
        price = "Free"
    else:
        price = _money(offer.price, _sign(offer.price_text))
    line = [price, _title(offer.title)]
    link = _link(site, offer.links)
    if link:
        line.append(f"[Open offer]({link})")
    notes = []
    if offer.price == 0:
        notes.append("Listed as free.")
    elif offer.price is not None and not _real(offer.price):
        notes.append("The price looks like a placeholder.")
    elif offer.price is not None and offer.price < cheap_below:
        notes.append(_CHEAP)
    notes += [WARNINGS[w] for w in dict.fromkeys(offer.warnings) if w in WARNINGS]
    text = f"{number}. {' · '.join(line)}"
    return f"{text}  \n   {' '.join(notes)}" if notes else text


def _left_out_line(left_out: dict[str, int]) -> str:
    total = sum(left_out.values())
    named = ", ".join(f"{n} {_REASONS.get(r, 'for another reason')}" for r, n in left_out.items())
    return f"{total} {'was' if total == 1 else 'were'} left out: {named}."


def result_text(
    request: Request, ending: str, offers: Sequence[FoundOffer], left_out: dict[str, int]
) -> str:
    site = SITES[request.site]
    out = [f"**{shown(request.words)} on {site}**"]
    if ending != "done":
        out.append(ENDINGS.get(ending, ENDED_EARLY).format(site=site))
    elif not offers:
        out.append("No offer fits.")
    prices, cheap_below = _prices_line(request, offers)
    if prices:
        out.append(prices)
    best = sorted(offers, key=_order)[:BEST]
    if best:
        lines = [_offer_line(i, request.site, o, cheap_below) for i, o in enumerate(best, 1)]
        out.append("**Best offers**\n" + "\n".join(lines))
    below = []
    if len(offers) > len(best):
        below.append(f"{len(offers) - len(best)} more fit.")
    if left_out:
        below.append(_left_out_line(left_out))
    if below:
        out.append(" ".join(below))
    if any("frame_unread" in o.warnings for o in offers):
        out.append(_UNREAD_FRAME)
    if offers:
        out.append("Read an offer yourself before you pay.")
    return "\n\n".join(out)
