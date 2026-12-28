-- Where the sender wants answers, when that is not the From address.
ALTER TABLE signals ADD COLUMN IF NOT EXISTS reply_to TEXT[] NOT NULL DEFAULT '{}';

-- Rollback (manual; migrations are apply-only): ALTER TABLE signals DROP COLUMN reply_to;
