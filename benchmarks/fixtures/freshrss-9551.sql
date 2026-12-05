-- Read-only observer, separate from the FreshRSS importer and its models.
SELECT json_object(
  'integrity', (SELECT quick_check FROM pragma_quick_check),
  'categories', json((SELECT json_group_array(name) FROM (
    SELECT name FROM category ORDER BY name COLLATE BINARY
  ))),
  'feeds', json((SELECT json_group_array(json(row)) FROM (
    SELECT json_array(c.name, f.url) AS row
    FROM feed AS f LEFT JOIN category AS c ON c.id = f.category
    ORDER BY f.url COLLATE BINARY, f.id
  ))),
  'entries', (SELECT count(*) FROM entry)
);
