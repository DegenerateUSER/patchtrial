-- Independent fixture: a calculated view without column affinity.
CREATE TABLE samples (id INTEGER PRIMARY KEY, reading REAL);
INSERT INTO samples VALUES (1,-3.25), (2,-1.5), (3,0.0), (4,2.0), (5,3.5), (6,4.25);
CREATE VIEW adjusted AS SELECT id, reading + 0.0 AS value FROM samples;
