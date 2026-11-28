<?php

namespace App\Models;

use App\Casts\MoneyCast;
use App\Enums\PaymentForm;
use App\Enums\VatRate;
use App\Support\Money;
use Database\Factories\InvoiceFactory;
use Illuminate\Database\Eloquent\Attributes\Fillable;
use Illuminate\Database\Eloquent\Attributes\UseFactory;
use Illuminate\Database\Eloquent\Factories\HasFactory;
use Illuminate\Database\Eloquent\Model;
use Illuminate\Database\Eloquent\Relations\HasMany;

/**
 * A cost invoice booked from a Digital Mailroom webhook.
 *
 * Money attributes are decimal strings ("1234.50"), stored as grosze.
 */
#[UseFactory(InvoiceFactory::class)]
#[Fillable([
    'document_id', 'number', 'issue_date', 'sale_date', 'place_of_issue', 'currency',
    'seller_name', 'seller_nip', 'seller_address_line1', 'seller_address_line2', 'seller_country_code',
    'buyer_name', 'buyer_nip', 'buyer_address_line1', 'buyer_address_line2', 'buyer_country_code',
    'rate_totals', 'total_net', 'total_vat', 'total_gross',
    'payment_due_date', 'payment_form', 'bank_account', 'paid', 'payment_date', 'exemption_basis',
    'document_received_at', 'approved_at', 'approved_by',
])]
class Invoice extends Model
{
    /** @use HasFactory<InvoiceFactory> */
    use HasFactory;

    protected function casts(): array
    {
        return [
            'issue_date' => 'immutable_date',
            'sale_date' => 'immutable_date',
            'payment_due_date' => 'immutable_date',
            'payment_date' => 'immutable_date',
            'document_received_at' => 'immutable_datetime',
            'approved_at' => 'immutable_datetime',
            'rate_totals' => 'array',
            'total_net' => MoneyCast::class,
            'total_vat' => MoneyCast::class,
            'total_gross' => MoneyCast::class,
            'payment_form' => PaymentForm::class,
            'paid' => 'boolean',
        ];
    }

    /** @return HasMany<InvoiceLine, $this> */
    public function lines(): HasMany
    {
        return $this->hasMany(InvoiceLine::class)->orderBy('position');
    }

    /** @return HasMany<WebhookDelivery, $this> */
    public function deliveries(): HasMany
    {
        return $this->hasMany(WebhookDelivery::class)->orderBy('created_at');
    }

    /**
     * The per-rate totals as sent, with their gross amounts.
     *
     * @return list<array{rate: VatRate, net: string, vat: string, gross: string}>
     */
    public function vatSummary(): array
    {
        return array_map(fn (array $total): array => [
            'rate' => VatRate::from($total['rate']),
            'net' => $total['net'],
            'vat' => $total['vat'],
            'gross' => Money::fromMinor(Money::toMinor($total['net']) + Money::toMinor($total['vat'])),
        ], $this->rate_totals);
    }

    /** True when the invoice is unpaid and its due date has passed. */
    public function isOverdue(): bool
    {
        return ! $this->paid
            && $this->payment_due_date !== null
            && $this->payment_due_date->lt(today(config('accounting.display_timezone')));
    }
}
