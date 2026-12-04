<?php

namespace App\Actions;

use App\Enums\DeliveryOutcome;
use App\Models\Invoice;
use App\Models\WebhookDelivery;
use Carbon\CarbonImmutable;
use Illuminate\Support\Facades\DB;

/**
 * Books one webhook delivery, idempotently (docs/webhook.md, "Idempotency"):
 *
 * - a delivery id seen before is answered `duplicate_delivery` (whatever its first
 *   outcome was) with the invoice it concerns, writing nothing. AnswerKnownDelivery
 *   answers it before the body is validated; the lookup here covers concurrent attempts;
 * - a new delivery for a document that is already booked is recorded, the invoice is not;
 * - otherwise the invoice, its lines and the delivery are stored together.
 *
 * The SQLite connection opens transactions with BEGIN IMMEDIATE, so concurrent deliveries
 * are serialised and the lookups below cannot race the writes.
 */
final class BookInvoice
{
    /**
     * @param  array<string, mixed>  $payload  the validated webhook body
     */
    public function handle(string $deliveryId, CarbonImmutable $signedAt, array $payload): Booking
    {
        return DB::transaction(function () use ($deliveryId, $signedAt, $payload): Booking {
            $previous = WebhookDelivery::query()->find($deliveryId);
            if ($previous !== null) {
                return new Booking(DeliveryOutcome::DuplicateDelivery, $previous->invoice_id);
            }

            $invoice = Invoice::query()->where('document_id', strtolower($payload['documentId']))->first();
            $outcome = $invoice === null ? DeliveryOutcome::Accepted : DeliveryOutcome::DuplicateDocument;

            if ($invoice === null) {
                $invoice = Invoice::query()->create($this->invoiceAttributes($payload));
                $invoice->lines()->createMany(array_map($this->lineAttributes(...), $payload['invoice']['lines']));
            }

            $invoice->deliveries()->create([
                'id' => $deliveryId,
                'outcome' => $outcome,
                'signed_at' => $signedAt,
            ]);

            return new Booking($outcome, $invoice->id);
        });
    }

    /**
     * @param  array<string, mixed>  $payload
     * @return array<string, mixed>
     */
    private function invoiceAttributes(array $payload): array
    {
        $invoice = $payload['invoice'];
        $payment = $invoice['payment'];

        return [
            'document_id' => strtolower($payload['documentId']),
            'number' => $invoice['number'],
            'issue_date' => $invoice['issueDate'],
            'sale_date' => $invoice['saleDate'],
            'place_of_issue' => $invoice['placeOfIssue'] ?? null,
            'currency' => $invoice['currency'] ?? 'PLN',
            ...$this->partyAttributes('seller', $invoice['seller']),
            ...$this->partyAttributes('buyer', $invoice['buyer']),
            'rate_totals' => array_map(
                fn (array $total): array => ['rate' => $total['rate'], 'net' => $total['net'], 'vat' => $total['vat']],
                $invoice['rateTotals'],
            ),
            'total_net' => $invoice['totalNet'],
            'total_vat' => $invoice['totalVat'],
            'total_gross' => $invoice['totalGross'],
            'payment_due_date' => $payment['dueDate'] ?? null,
            'payment_form' => $payment['form'] ?? null,
            'bank_account' => $payment['bankAccount'] ?? null,
            'paid' => $payment['paid'] ?? false,
            'payment_date' => $payment['paymentDate'] ?? null,
            'exemption_basis' => $invoice['exemptionBasis'] ?? null,
            'document_received_at' => CarbonImmutable::parse($payload['receivedAt'])->utc(),
            'approved_at' => CarbonImmutable::parse($payload['approvedAt'])->utc(),
            'approved_by' => $payload['approvedBy'] ?? null,
        ];
    }

    /**
     * @param  array<string, mixed>  $party
     * @return array<string, mixed>
     */
    private function partyAttributes(string $role, array $party): array
    {
        return [
            "{$role}_name" => $party['name'],
            "{$role}_nip" => $party['nip'],
            "{$role}_address_line1" => $party['addressLine1'],
            "{$role}_address_line2" => $party['addressLine2'] ?? null,
            "{$role}_country_code" => $party['countryCode'] ?? 'PL',
        ];
    }

    /**
     * @param  array<string, mixed>  $line
     * @return array<string, mixed>
     */
    private function lineAttributes(array $line): array
    {
        return [
            'position' => $line['position'],
            'name' => $line['name'],
            'unit' => $line['unit'] ?? null,
            'quantity' => $line['quantity'] ?? null,
            'unit_net_price' => $line['unitNetPrice'] ?? null,
            'net_value' => $line['netValue'],
            'vat_rate' => $line['vatRate'],
        ];
    }
}
