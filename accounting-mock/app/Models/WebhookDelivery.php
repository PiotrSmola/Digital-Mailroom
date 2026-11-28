<?php

namespace App\Models;

use App\Enums\DeliveryOutcome;
use Illuminate\Database\Eloquent\Attributes\Fillable;
use Illuminate\Database\Eloquent\Attributes\Table;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Database\Eloquent\Relations\BelongsTo;

/**
 * One processed webhook delivery, keyed by its X-Mailroom-Delivery id. A repeated id is
 * answered from here without writing anything.
 */
#[Table(keyType: 'string', incrementing: false)]
#[Fillable(['id', 'invoice_id', 'outcome', 'signed_at'])]
class WebhookDelivery extends Model
{
    public const UPDATED_AT = null;

    protected function casts(): array
    {
        return [
            'outcome' => DeliveryOutcome::class,
            'signed_at' => 'immutable_datetime',
            'created_at' => 'immutable_datetime',
        ];
    }

    /** @return BelongsTo<Invoice, $this> */
    public function invoice(): BelongsTo
    {
        return $this->belongsTo(Invoice::class);
    }
}
