<?php

namespace App\Actions;

use App\Enums\DeliveryOutcome;
use Illuminate\Http\JsonResponse;

/** The result of BookInvoice: what happened and which invoice it concerns. */
final readonly class Booking
{
    public function __construct(
        public DeliveryOutcome $outcome,
        public int $invoiceId,
    ) {}

    /** The webhook answer (docs/webhook.md, "Responses"): 201 or 200 with the outcome. */
    public function toResponse(): JsonResponse
    {
        return response()->json(
            ['status' => $this->outcome->value, 'invoiceId' => $this->invoiceId],
            $this->outcome->httpStatus(),
        );
    }
}
