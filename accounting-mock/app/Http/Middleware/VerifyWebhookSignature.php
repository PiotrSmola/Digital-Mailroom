<?php

namespace App\Http\Middleware;

use App\Support\WebhookSignature;
use Closure;
use Illuminate\Http\JsonResponse;
use Illuminate\Http\Request;
use Illuminate\Support\Carbon;
use Illuminate\Support\Facades\Log;
use Illuminate\Support\Str;
use RuntimeException;
use Symfony\Component\HttpFoundation\Response;

/**
 * Authenticates a Digital Mailroom webhook (docs/webhook.md, "Signature"):
 *
 *   X-Mailroom-Signature: sha256=<hex HMAC-SHA256 of "<X-Mailroom-Timestamp>.<raw body>">
 *
 * compared in constant time, with the timestamp at most `tolerance` seconds from now.
 * It also requires the X-Mailroom-Delivery id the idempotency relies on, and hands the
 * verified id and timestamp to the request as attributes.
 */
final class VerifyWebhookSignature
{
    public const DELIVERY_ID = 'webhook.delivery_id';

    public const SIGNED_AT = 'webhook.signed_at';

    private const MIN_SECRET_LENGTH = 32;

    public function handle(Request $request, Closure $next): Response
    {
        $secret = (string) config('accounting.webhook.secret');
        if (strlen($secret) < self::MIN_SECRET_LENGTH) {
            throw new RuntimeException('WEBHOOK_SECRET is not set or shorter than '.self::MIN_SECRET_LENGTH.' characters.');
        }

        $body = $request->getContent();
        $maxBytes = (int) config('accounting.webhook.max_bytes');
        if (strlen($body) > $maxBytes) {
            return $this->reject($request, 413, 'payload_too_large', ['maxBytes' => $maxBytes]);
        }

        $signature = $request->header('X-Mailroom-Signature');
        if (! is_string($signature) || ! preg_match('/^sha256=([0-9a-fA-F]{64})\z/', $signature, $match)) {
            return $this->reject($request, 401, 'signature_missing');
        }

        $timestamp = $request->header('X-Mailroom-Timestamp');
        if (! is_string($timestamp) || ! preg_match('/^[0-9]{1,12}\z/', $timestamp)) {
            return $this->reject($request, 401, 'timestamp_invalid');
        }

        if (! hash_equals(WebhookSignature::digest($timestamp, $body, $secret), strtolower($match[1]))) {
            return $this->reject($request, 401, 'signature_invalid');
        }

        $signedAt = (int) $timestamp;
        if (abs(Carbon::now()->getTimestamp() - $signedAt) > (int) config('accounting.webhook.tolerance')) {
            return $this->reject($request, 401, 'timestamp_out_of_tolerance');
        }

        $deliveryId = $request->header('X-Mailroom-Delivery');
        if (! is_string($deliveryId) || ! Str::isUuid($deliveryId)) {
            return $this->reject($request, 400, 'delivery_id_invalid');
        }

        $request->attributes->set(self::DELIVERY_ID, strtolower($deliveryId));
        $request->attributes->set(self::SIGNED_AT, Carbon::createFromTimestampUTC($signedAt)->toImmutable());

        return $next($request);
    }

    /** @param  array<string, mixed>  $details */
    private function reject(Request $request, int $status, string $code, array $details = []): JsonResponse
    {
        Log::warning('Webhook rejected', [
            'code' => $code,
            'delivery' => Str::limit((string) $request->header('X-Mailroom-Delivery'), 64),
            'ip' => $request->ip(),
        ]);

        return response()->json($details === [] ? ['code' => $code] : ['code' => $code, 'details' => $details], $status);
    }
}
