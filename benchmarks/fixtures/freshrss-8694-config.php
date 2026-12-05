<?php
declare(strict_types=1);

// This config is only copied into the disposable, synthetic DATA_PATH.
return [
    'default_user' => 'fixture',
    'title' => 'PatchTrial FreshRSS fixture',
    'auth_type' => 'form',
    'allow_anonymous' => true,
    'allow_anonymous_refresh' => false,
    'api_enabled' => false,
    'disable_update' => true,
    'pubsubhubbub_enabled' => false,
    'db' => [
        'type' => 'sqlite',
        'host' => 'localhost',
        'pdo_options' => [\Pdo\Sqlite::ATTR_OPEN_FLAGS => \Pdo\Sqlite::OPEN_READONLY],
    ],
];
