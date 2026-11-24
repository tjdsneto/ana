-- The dispatch log, one row per line of autopilot/state/dispatch.jsonl. `line_key` hashes the line with
-- the byte offset it starts at, so re-reading the file never inserts a line twice, and a replaced file
-- (same offsets, new lines) is still read.
CREATE TABLE events (
	id bigserial PRIMARY KEY,
	line_key text NOT NULL UNIQUE,
	line_offset bigint NOT NULL,
	ts timestamptz NOT NULL,
	event text NOT NULL,
	project text,
	agent text,
	data jsonb NOT NULL
);
CREATE INDEX events_ts ON events (ts DESC);
CREATE INDEX events_project_agent ON events (project, agent);

-- How far the log has been read. A file that shrank was replaced, so reading restarts at 0.
CREATE TABLE ingest_state (
	file text PRIMARY KEY,
	read_offset bigint NOT NULL
);

-- One row per run folder (<project>/.ana/runs/<name>/). The folder's meta.json is the source of truth;
-- this is a queryable copy refreshed from it.
CREATE TABLE runs (
	run_dir text PRIMARY KEY,
	project text NOT NULL,
	agent text NOT NULL,
	name text NOT NULL,
	session_id text,
	trig text,
	model text,
	started timestamptz,
	ended timestamptz,
	exit_code text,
	outcome text NOT NULL,
	usage jsonb,
	inbox_post text
);
CREATE INDEX runs_started ON runs (started DESC);
