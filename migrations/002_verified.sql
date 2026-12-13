-- Run once on an existing database:  psql jobhuntr -f migrations/002_verified.sql
ALTER TABLE posting ADD COLUMN IF NOT EXISTS verified BOOLEAN NOT NULL DEFAULT false;
-- Earlier runs stamped last_checked on every sync, and dry-run "ok" results read nothing:
UPDATE posting SET checked_by = NULL, last_checked = NULL, check_notes = NULL WHERE verified = false;
