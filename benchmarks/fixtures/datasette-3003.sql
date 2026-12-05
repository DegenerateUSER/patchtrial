BEGIN;
CREATE TABLE t (id INTEGER PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO t (id, value) VALUES (1, '["a","b"]'), (2, '["c"]');
COMMIT;
