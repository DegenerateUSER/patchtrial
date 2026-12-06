BEGIN;

CREATE TABLE widgets (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL
);

CREATE TABLE control (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    color TEXT NOT NULL
);

INSERT INTO widgets (id, name, color) VALUES
    (1, 'Zinnia', 'blue'),
    (2, 'Aster', 'red'),
    (3, 'Mallow', 'green');

INSERT INTO control (id, name, color)
    SELECT id, name, color FROM widgets;

COMMIT;
