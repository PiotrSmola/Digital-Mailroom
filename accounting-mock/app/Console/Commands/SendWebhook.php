<?php

namespace App\Console\Commands;

use App\Support\WebhookSignature;
use Illuminate\Console\Command;
use Illuminate\Http\Client\ConnectionException;
use Illuminate\Support\Facades\Http;
use Illuminate\Support\Str;

/**
 * Plays the Digital Mailroom side for a demo: signs JSON payload files with the shared
 * secret and posts them to the webhook, exactly as docs/webhook.md describes.
 *
 *   php artisan webhook:send resources/examples/invoice-0000.json
 *   php artisan webhook:send resources/examples/*.json --repeat
 */
final class SendWebhook extends Command
{
    protected $signature = 'webhook:send
        {payloads* : JSON payload files}
        {--url=http://127.0.0.1:8080/api/invoices : Webhook URL}
        {--repeat : Send every delivery twice (the second answer is duplicate_delivery)}';

    protected $description = 'Sign payload files and post them to the invoice webhook';

    public function handle(): int
    {
        $secret = (string) config('accounting.webhook.secret');
        if ($secret === '') {
            $this->error('WEBHOOK_SECRET is not set.');

            return self::FAILURE;
        }

        $failed = false;
        foreach ($this->argument('payloads') as $path) {
            $body = @file_get_contents($path);
            if ($body === false) {
                $this->error("Cannot read {$path}.");
                $failed = true;

                continue;
            }

            $deliveryId = (string) Str::uuid();
            $attempts = $this->option('repeat') ? 2 : 1;
            for ($attempt = 1; $attempt <= $attempts; $attempt++) {
                $failed = ! $this->send($path, $body, $deliveryId, $secret) || $failed;
            }
        }

        return $failed ? self::FAILURE : self::SUCCESS;
    }

    private function send(string $path, string $body, string $deliveryId, string $secret): bool
    {
        $timestamp = (string) now()->getTimestamp();

        try {
            $response = Http::withHeaders([
                'X-Mailroom-Delivery' => $deliveryId,
                'X-Mailroom-Timestamp' => $timestamp,
                'X-Mailroom-Signature' => WebhookSignature::header($timestamp, $body, $secret),
            ])
                ->withBody($body, 'application/json')
                ->timeout(10)
                ->post($this->option('url'));
        } catch (ConnectionException $e) {
            $this->error("{$path}: {$e->getMessage()}");

            return false;
        }

        $this->line("{$path}  delivery {$deliveryId}  ->  {$response->status()} {$response->body()}");

        return $response->successful();
    }
}
