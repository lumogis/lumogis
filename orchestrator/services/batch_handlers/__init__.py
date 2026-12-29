# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""Side-effect imports register all batch queue handlers."""

from . import chat_summary as _chat_summary  # noqa: F401
from . import email_unsubscribe_batch as _email_unsubscribe_batch  # noqa: F401
from . import entities_extract as _entities_extract  # noqa: F401
from . import facts_notice as _facts_notice  # noqa: F401
from . import family_folder_sync as _family_folder_sync  # noqa: F401
from . import ingest_folder as _ingest_folder  # noqa: F401
from . import ingest_upload as _ingest_upload  # noqa: F401
from . import ingest_watch_file as _ingest_watch_file  # noqa: F401
from . import note_learn as _note_learn  # noqa: F401
from . import note_links as _note_links  # noqa: F401
from . import session_end as _session_end  # noqa: F401
from . import share_document as _share_document  # noqa: F401
