<?php
// Standalone Kanboard #5376 functional regression fixture; not an HTTP endpoint.
declare(strict_types=1);

if (PHP_SAPI !== 'cli' || $argc !== 2 || !in_array($argv[1], ['seed', 'move'], true)) {
    fwrite(STDERR, "Expected seed or move for the disposable Kanboard fixture\n");
    exit(64);
}

$data = getenv('DATA_DIR');
if (!is_string($data) || $data !== realpath($data) || !is_dir($data)) {
    throw new RuntimeException('Expected a canonical disposable data directory');
}
$db = $data . '/db.sqlite';
if (($argv[1] === 'seed' && file_exists($db)) || ($argv[1] === 'move' && !is_file($db))) {
    throw new RuntimeException('Unexpected fixture database state');
}

define('DB_DRIVER', 'sqlite');
define('DB_WAL_MODE', false);
define('DB_FILENAME', $db);
define('DB_RUN_MIGRATIONS', $argv[1] === 'seed');
define('DEBUG', false);
date_default_timezone_set('UTC');
$_SESSION = [];
require getcwd() . '/app/common.php';

use Kanboard\Action\SubtaskTimerMoveTaskColumn;
use Kanboard\Model\TaskModel;
use Kanboard\Subscriber\NotificationSubscriber;
use Symfony\Contracts\EventDispatcher\Event;

// No email or notification delivery is part of this fixture. Keep the stock
// task/subtask event jobs and automatic action registration in place.
foreach ($container['dispatcher']->getListeners() as $eventName => $listeners) {
    foreach ($listeners as $listener) {
        if (is_array($listener) && $listener[0] instanceof NotificationSubscriber) {
            $container['dispatcher']->removeListener($eventName, $listener);
        }
    }
}

function need(bool $condition, string $message): void
{
    if (!$condition) {
        throw new RuntimeException($message);
    }
}

need((int) $container['configModel']->get('subtask_time_tracking') === 1, 'Timer setting is not enabled');

if ($argv[1] === 'seed') {
    need($container['projectModel']->create(['name' => 'PatchTrial fixture'], 1) === 1, 'Project seed failed');
    $columns = $container['columnModel']->getAll(1);
    need(count($columns) >= 2 && (int) $columns[0]['id'] === 1 && (int) $columns[1]['id'] === 2,
        'Unexpected source and target columns');
    foreach ([1 => ['Track migration', 5], 2 => ['Unrelated estimate', 9]] as $id => [$title, $estimate]) {
        $task = $container['taskCreationModel']->create([
            'title' => $title, 'time_estimated' => $estimate, 'project_id' => 1,
            'column_id' => 1, 'creator_id' => 1, 'description' => '',
        ]);
        need((int) $task === $id, 'Task seed failed');
    }
    $action = $container['actionModel']->create([
        'project_id' => 1, 'event_name' => TaskModel::EVENT_MOVE_COLUMN,
        'action_name' => (new SubtaskTimerMoveTaskColumn($container))->getName(),
        'params' => ['column_id' => '2', 'subtask' => 'Automatic timer'],
    ]);
    need((int) $action === 1, 'Action seed failed');
    $result = ['seeded' => true];
} else {
    $container['dispatcher']->dispatch(new Event(), 'app.bootstrap');
    $listeners = $container['dispatcher']->getListeners(TaskModel::EVENT_MOVE_COLUMN);
    $timerListeners = array_filter($listeners, static fn ($listener) =>
        is_array($listener) && $listener[0] instanceof SubtaskTimerMoveTaskColumn);
    need(count($timerListeners) === 1, 'Expected exactly one registered automatic timer');
    $task = $container['taskFinderModel']->getById(1);
    need((int) $task['column_id'] === 1 && (int) $task['swimlane_id'] === 1, 'Unexpected starting task');
    $moved = $container['taskPositionModel']->movePosition(1, 1, 2, 1, 1);
    need($moved === true, 'Kanboard did not complete the task move');
    $task = $container['taskFinderModel']->getById(1);
    $result = ['moved' => $moved, 'task_id' => (int) $task['id'],
        'column_id' => (int) $task['column_id'], 'time_estimated' => $task['time_estimated']];
}
$container['db']->closeConnection();
echo json_encode($result, JSON_THROW_ON_ERROR | JSON_PRESERVE_ZERO_FRACTION), "\n";
