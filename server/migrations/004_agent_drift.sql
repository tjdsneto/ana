-- Latest `ana agent drift --all --json` results per registered project, written by the daemon
-- to autopilot/state/drift.json and ingested here so the web views query and live-update from it.
CREATE TABLE agent_drift (
	project text NOT NULL,
	agent text NOT NULL,
	template text,
	copied text,
	sha256 text,
	original text,
	state text NOT NULL,
	template_changed boolean NOT NULL,
	local_changed boolean NOT NULL,
	template_diff text,
	local_diff text,
	error text,
	checked_at timestamptz,
	PRIMARY KEY (project, agent)
);

CREATE TABLE project_drift_checks (
	project text PRIMARY KEY,
	error text,
	checked_at timestamptz
);
