-- Read-only SQLite oracle, separate from Kanboard's PHP models.
SELECT json_object(
  'integrity', (SELECT quick_check FROM pragma_quick_check),
  'tasks', json((SELECT json_group_array(json(row)) FROM (
    SELECT json_array(id, project_id, column_id, creator_id, title, time_estimated) AS row
    FROM tasks ORDER BY id
  ))),
  'subtasks', json((SELECT json_group_array(json(row)) FROM (
    SELECT json_array(id, task_id, user_id, title, status, time_estimated) AS row
    FROM subtasks ORDER BY id
  ))),
  'timers', json((SELECT json_group_array(json(row)) FROM (
    SELECT json_array(id, subtask_id, user_id, start > 0, "end" = 0) AS row
    FROM subtask_time_tracking ORDER BY id
  ))),
  'rules', json((SELECT json_group_array(json(row)) FROM (
    SELECT json_array(a.id, a.project_id, a.event_name, a.action_name, p.name, p.value) AS row
    FROM actions AS a JOIN action_has_params AS p ON a.id = p.action_id
    ORDER BY a.id, p.name
  )))
);
