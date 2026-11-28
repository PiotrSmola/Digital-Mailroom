<?php

namespace App\Actions;

use App\Enums\DeliveryOutcome;

/** The result of BookInvoice: what happened and which invoice it concerns. */
final readonly class Booking
{
    public function __construct(
        public DeliveryOutcome $outcome,
        public int $invoiceId,
    ) {}
}
