-- Which engine ran the session (meta.json `engine`), shown in short form on run lists.
ALTER TABLE runs ADD COLUMN engine text;
