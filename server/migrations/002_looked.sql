-- When a run was marked looked at (`<run>/looked`). Null until then. Needs a look hides a run that has one.
ALTER TABLE runs ADD COLUMN looked_at timestamptz;
