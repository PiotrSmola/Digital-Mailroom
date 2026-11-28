<?php

return [

    /*
    | The fictional company whose accounting system this app plays.
    */
    'company' => 'Centrum Szkoleń Zawodowych Wektra',

    /*
    | Times are stored in UTC and shown in this zone.
    */
    'display_timezone' => env('DISPLAY_TIMEZONE', 'Europe/Warsaw'),

    /*
    | Incoming invoice webhook from Digital Mailroom (docs/webhook.md).
    |
    | secret     shared HMAC-SHA256 key (WEBHOOK_SECRET in .env, which the sender also reads)
    | tolerance  largest accepted distance, in seconds, between X-Mailroom-Timestamp and now
    | max_bytes  largest accepted request body
    */
    'webhook' => [
        'secret' => env('WEBHOOK_SECRET'),
        'tolerance' => 300,
        'max_bytes' => 1024 * 1024,
    ],

];
