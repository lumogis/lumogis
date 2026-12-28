-- SPDX-License-Identifier: AGPL-3.0-only
-- Copyright (C) 2026 Proptagon Pty Ltd
--
-- Mark mail that arrived while its sender was hidden (ADR 377).
--
-- A hide rule used to stop ingestion: no `signals` row, so the mail could never
-- be found by search and clearing the rule could not bring it back. The row is
-- now written with this mark instead. Everything that surfaces mail filters on
-- it; search does not.
--
-- A stored mark and not a read-time join on `email_sender_rule`, because hiding
-- is go-forward: mail that arrived before the rule stays where it is, and one
-- message can be pulled out on its own (marked needs-you or snoozed).
--
-- Additive and backfill-free: every existing row was, by construction, not
-- hidden. Mail hidden before this migration was never stored.
--
-- Rollback (manual; the runner is apply-only / filename-tracked). Dropping the
-- column alone would surface every hidden message, so delete them first:
--   DELETE FROM signals WHERE sender_hidden;
--   ALTER TABLE signals DROP COLUMN sender_hidden;

ALTER TABLE signals
    ADD COLUMN IF NOT EXISTS sender_hidden BOOLEAN NOT NULL DEFAULT FALSE;

COMMENT ON COLUMN signals.sender_hidden IS
    'TRUE for email that arrived while an active email_sender_rule hid its sender. '
    'Kept out of lanes, briefs, digests, alerts and mailbox organizing; still '
    'returned by email search. Reset when the rule is cleared.';

COMMENT ON TABLE email_sender_rule IS
    'Per-sender hide rules. A matching message is stored with signals.sender_hidden '
    'set: search finds it, no other surface shows it, and NO IMAP operation is '
    'performed.';
