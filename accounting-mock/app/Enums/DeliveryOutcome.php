<?php

namespace App\Enums;

/** What happened to one webhook delivery (the `status` of a 2xx answer). */
enum DeliveryOutcome: string
{
    /** First delivery of the document: the invoice was booked. */
    case Accepted = 'accepted';

    /** The delivery id was processed before; nothing was written. Never stored. */
    case DuplicateDelivery = 'duplicate_delivery';

    /** A new delivery id for a document that is already booked; only the delivery is stored. */
    case DuplicateDocument = 'duplicate_document';

    public function httpStatus(): int
    {
        return $this === self::Accepted ? 201 : 200;
    }

    public function label(): string
    {
        return match ($this) {
            self::Accepted => 'Zaksięgowano',
            self::DuplicateDelivery => 'Powtórzona dostawa',
            self::DuplicateDocument => 'Dokument już zaksięgowany',
        };
    }
}
