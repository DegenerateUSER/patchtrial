-- Synthetic input for the genuine FreshRSS CLI-installed SQLite schema.
-- The stock installer provides category 1. Never run against a real profile.
PRAGMA foreign_keys = ON;
BEGIN IMMEDIATE;
INSERT INTO feed (id, url, category, name, priority, cache_nbEntries, cache_nbUnreads)
VALUES (11, 'https://patchtrial.invalid/hidden.xml',  1, 'Fixture hidden', -10, 3, 3),
       (22, 'https://patchtrial.invalid/visible.xml', 1, 'Fixture visible', 10, 5, 4),
       (33, 'https://patchtrial.invalid/quiet.xml',   1, 'Fixture quiet',   -5, 1, 0);
INSERT INTO entry (id, id_feed, guid, title, link, is_read, date, lastSeen)
VALUES (1001, 11, 'h1', 'Hidden 1',  'https://patchtrial.invalid/h1', 0, 1776998400, 1776998400),
       (1002, 11, 'h2', 'Hidden 2',  'https://patchtrial.invalid/h2', 0, 1776998400, 1776998400),
       (1003, 11, 'h3', 'Hidden 3',  'https://patchtrial.invalid/h3', 0, 1776998400, 1776998400),
       (2001, 22, 'v1', 'Visible 1', 'https://patchtrial.invalid/v1', 0, 1776998400, 1776998400),
       (2002, 22, 'v2', 'Visible 2', 'https://patchtrial.invalid/v2', 0, 1776998400, 1776998400),
       (2003, 22, 'v3', 'Visible 3', 'https://patchtrial.invalid/v3', 0, 1776998400, 1776998400),
       (2004, 22, 'v4', 'Visible 4', 'https://patchtrial.invalid/v4', 0, 1776998400, 1776998400),
       (2005, 22, 'v5', 'Visible 5', 'https://patchtrial.invalid/v5', 1, 1776998400, 1776998400),
       (3001, 33, 'q1', 'Quiet 1',   'https://patchtrial.invalid/q1', 1, 1776998400, 1776998400);
INSERT INTO tag (id, name) VALUES (44, 'Fixture tag');
-- Include a read tagged row: the oracle must count unread, not all links.
INSERT INTO entrytag (id_tag, id_entry) VALUES (44, 2001), (44, 2002), (44, 2005);
COMMIT;
