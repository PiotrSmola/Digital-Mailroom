<?php

namespace Tests\Concerns;

use Illuminate\Support\Str;
use Illuminate\Testing\TestResponse;

/**
 * Builds webhook requests the way the sender does (docs/webhook.md). The signature is
 * computed here from the contract, not with the app's helper, so a wrong formula in
 * the app fails the tests.
 */
trait SendsWebhooks
{
    protected function secret(): string
    {
        return (string) config('accounting.webhook.secret');
    }

    /** @return array<string, mixed> */
    protected function examplePayload(string $name = 'invoice-0000'): array
    {
        return json_decode((string) file_get_contents(resource_path("examples/{$name}.json")), true, flags: JSON_THROW_ON_ERROR);
    }

    protected function encode(array $payload): string
    {
        return json_encode($payload, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
    }

    protected function sign(string $timestamp, string $body, ?string $secret = null): string
    {
        return 'sha256='.hash_hmac('sha256', $timestamp.'.'.$body, $secret ?? $this->secret());
    }

    /**
     * POST a signed body. `$headers` override the defaults; a null value drops the header.
     *
     * @param  array<string, mixed>|string  $payload  an array is JSON-encoded, a string is sent as is
     * @param  array<string, string|null>  $headers
     */
    protected function postWebhook(array|string $payload, array $headers = [], ?string $deliveryId = null, ?int $timestamp = null): TestResponse
    {
        $body = is_string($payload) ? $payload : $this->encode($payload);
        $timestamp = (string) ($timestamp ?? now()->getTimestamp());

        $headers = array_filter([
            'Content-Type' => 'application/json',
            'Accept' => 'application/json',
            'X-Mailroom-Delivery' => $deliveryId ?? (string) Str::uuid(),
            'X-Mailroom-Timestamp' => $timestamp,
            'X-Mailroom-Signature' => $this->sign($timestamp, $body),
            ...$headers,
        ], fn (?string $value) => $value !== null);

        return $this->call('POST', '/api/invoices', server: $this->transformHeadersToServerVars($headers), content: $body);
    }
}
