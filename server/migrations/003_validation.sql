-- Latest `ana validate --json` results per registered project, written by the daemon to
-- autopilot/state/validate.json and ingested here so the web views query and live-update from it.
CREATE TABLE project_validation (
	project text PRIMARY KEY,
	root text NOT NULL,
	ok boolean NOT NULL,
	problems jsonb NOT NULL,
	error text,
	checked_at timestamptz
);
