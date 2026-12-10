-- Why a failed or lost run ended, derived from its run folder (files.ts runCause) and stored at ingest
-- so Needs a look can say why each failed run failed without re-reading every folder.
ALTER TABLE runs ADD COLUMN cause text;
-- The item ids this run was started for (meta.json `items`), so a run links to the issue it worked on.
ALTER TABLE runs ADD COLUMN items jsonb;
