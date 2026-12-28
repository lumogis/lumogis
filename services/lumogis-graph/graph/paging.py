# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Read a whole node or link scan from FalkorDB in pages (LUM-1178).

FalkorDB cuts every result at ``RESULTSET_SIZE`` rows (10,000 in its image)
without an error, and a read that takes longer than its timeout fails.
"""

PAGE_SIZE = 5000


def read_all(gs, match: str, returns: str, *, by: str, params: dict | None = None) -> list[dict]:
    """Every row of ``match RETURN returns``, paged by the internal id of ``by``.

    ``match`` is the ``MATCH`` clause with an optional ``WHERE`` whose conditions
    are joined by ``AND`` (put an ``OR`` in brackets). The id only serves to walk
    on; a row that moves between pages is caught by the next run. Only an empty
    page ends the scan: a cap below ``PAGE_SIZE`` makes every page look short.
    Each row also carries ``page_id``. Raises when any page fails.
    """
    joiner = "AND" if " WHERE " in match else "WHERE"
    cypher = (
        f"{match.rstrip()} {joiner} id({by}) > $after "
        f"RETURN {returns}, id({by}) AS page_id ORDER BY id({by}) LIMIT $n"
    )
    rows: list[dict] = []
    after = -1
    while True:
        page = gs.query(cypher, {**(params or {}), "after": after, "n": PAGE_SIZE})
        if not page:
            return rows
        rows += page
        after = page[-1]["page_id"]
