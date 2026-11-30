<?php

namespace App\Support;

/** The webhook signature (docs/webhook.md, "Signature"). */
final class WebhookSignature
{
    /** "sha256=" + hex HMAC-SHA256 of "<timestamp>.<raw body>". */
    public static function header(string $timestamp, string $body, string $secret): string
    {
        return 'sha256='.self::digest($timestamp, $body, $secret);
    }

    public static function digest(string $timestamp, string $body, string $secret): string
    {
        return hash_hmac('sha256', $timestamp.'.'.$body, $secret);
    }
}
