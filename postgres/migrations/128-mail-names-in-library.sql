-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Migration 128: mails that stand in the Library as "Paperless document <numbers>"
-- get their subject. A subject still in its encoded form (=?utf-8?B?...?=) can't be
-- decoded here, so that mail keeps its name. updated_at stays: it sorts the Library.

UPDATE file_index f
   SET display_name = btrim(regexp_replace(s.title, '\s+', ' ', 'g'))
  FROM external_documents d, signals s
 WHERE d.external_kind = 'email'
   AND d.user_id = f.user_id
   AND d.logical_path = f.file_path
   AND f.published_from IS NULL
   AND f.display_name = 'Paperless document ' || d.external_id
   AND s.user_id = d.user_id
   AND s.url = 'imap://' || d.source_id::text || '/' || replace(d.external_id, ':', '/')
   AND s.published_from IS NULL
   AND NOT s.sender_hidden
   AND btrim(regexp_replace(s.title, '\s+', ' ', 'g')) <> ''
   AND s.title !~ '=\?[^?]*\?[BbQq]\?.*\?=';

-- Rollback: none needed; the old names said nothing about the mail.
