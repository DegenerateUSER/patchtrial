-- Independent readback of the synthetic bookmark data; no session or credential table.
SELECT json_object(
  'integrity', (SELECT quick_check FROM pragma_quick_check),
  'bookmarks', json((SELECT json_group_array(json(row)) FROM (
    SELECT json_array(id, owner_id, url, website_title, tag_names) AS row
    FROM (
      SELECT b.id, b.owner_id, b.url, b.website_title,
             (SELECT count(*) FROM bookmarks_bookmark_tags AS bt WHERE bt.bookmark_id = b.id) AS tag_names
      FROM bookmarks_bookmark AS b ORDER BY b.id
    )
  ))),
  'profile_rules', json((SELECT json_group_array(json(row)) FROM (
    SELECT json_array(user_id, auto_tagging_rules) AS row FROM bookmarks_userprofile ORDER BY user_id
  ))),
  'tag_count', (SELECT count(*) FROM bookmarks_tag)
);
