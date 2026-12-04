<?php

namespace App\Http\Middleware;

use App\Actions\Booking;
use App\Enums\DeliveryOutcome;
use App\Models\WebhookDelivery;
use Closure;
use Illuminate\Http\Request;
use Symfony\Component\HttpFoundation\Response;

/**
 * Answers a delivery id that was processed before with `200 duplicate_delivery`, before
 * the body is validated (docs/webhook.md, "Idempotency"). A retry of a delivery that is
 * already booked is acknowledged even if the body rules have changed since, instead of
 * being refused with 422 and failing on the sender's side.
 *
 * Runs after VerifyWebhookSignature, which authenticates the request and hands over the
 * delivery id. BookInvoice repeats the lookup inside its transaction for concurrent
 * attempts.
 */
final class AnswerKnownDelivery
{
    public function handle(Request $request, Closure $next): Response
    {
        $deliveryId = $request->attributes->get(VerifyWebhookSignature::DELIVERY_ID);
        $known = is_string($deliveryId) ? WebhookDelivery::query()->find($deliveryId) : null;
        if ($known !== null) {
            return (new Booking(DeliveryOutcome::DuplicateDelivery, $known->invoice_id))->toResponse();
        }

        return $next($request);
    }
}
