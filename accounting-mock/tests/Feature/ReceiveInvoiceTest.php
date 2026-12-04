<?php

namespace Tests\Feature;

use App\Enums\DeliveryOutcome;
use App\Enums\PaymentForm;
use App\Enums\VatRate;
use App\Models\Invoice;
use App\Models\WebhookDelivery;
use Illuminate\Foundation\Testing\RefreshDatabase;
use Illuminate\Support\Str;
use PHPUnit\Framework\Attributes\DataProvider;
use Tests\Concerns\SendsWebhooks;
use Tests\TestCase;

final class ReceiveInvoiceTest extends TestCase
{
    use RefreshDatabase;
    use SendsWebhooks;

    public function test_a_validly_signed_invoice_is_booked_with_its_lines(): void
    {
        $deliveryId = (string) Str::uuid();

        $response = $this->postWebhook($this->examplePayload(), deliveryId: $deliveryId);

        $response->assertCreated()->assertExactJson(['status' => 'accepted', 'invoiceId' => Invoice::query()->value('id')]);

        $invoice = Invoice::query()->with(['lines', 'deliveries'])->sole();
        $this->assertSame('0f1d7c1e-58a4-4b8e-9d1a-6c3b2f9e4a10', $invoice->document_id);
        $this->assertSame('013/09/26', $invoice->number);
        $this->assertSame('2026-09-27', $invoice->issue_date->toDateString());
        $this->assertSame('Ubezpieczenia Budzyń S.A.', $invoice->seller_name);
        $this->assertSame('3779358054', $invoice->seller_nip);
        $this->assertSame('5832741092', $invoice->buyer_nip);
        $this->assertSame('4010.00', $invoice->total_net);
        $this->assertSame('0.00', $invoice->total_vat);
        $this->assertSame('4010.00', $invoice->total_gross);
        $this->assertSame([['rate' => 'zw', 'net' => '4010.00', 'vat' => '0.00']], $invoice->rate_totals);
        $this->assertSame(PaymentForm::Transfer, $invoice->payment_form);
        $this->assertSame('65098128657135216173113632', $invoice->bank_account);
        $this->assertFalse($invoice->paid);
        $this->assertSame('art. 43 ust. 1 pkt 37 ustawy o VAT', $invoice->exemption_basis);
        $this->assertSame('2026-09-29T07:42:10+00:00', $invoice->document_received_at->toIso8601String());
        $this->assertNull($invoice->approved_by);

        $this->assertSame([1, 2, 3], $invoice->lines->pluck('position')->all());
        $line = $invoice->lines->last();
        $this->assertSame('Ubezpieczenie OC działalności – rata kwartalna', $line->name);
        $this->assertSame('1', $line->quantity);
        $this->assertSame('1000.00', $line->unit_net_price);
        $this->assertSame('1000.00', $line->net_value);
        $this->assertSame(VatRate::Exempt, $line->vat_rate);

        $delivery = $invoice->deliveries->sole();
        $this->assertSame($deliveryId, $delivery->id);
        $this->assertSame(DeliveryOutcome::Accepted, $delivery->outcome);
    }

    public function test_a_bad_signature_is_rejected_and_nothing_is_written(): void
    {
        $body = $this->encode($this->examplePayload());
        $timestamp = (string) now()->getTimestamp();

        $this->postWebhook($body, ['X-Mailroom-Signature' => $this->sign($timestamp, $body, str_repeat('x', 48))], timestamp: (int) $timestamp)
            ->assertUnauthorized()
            ->assertExactJson(['code' => 'signature_invalid']);

        $this->assertNothingWritten();
    }

    public function test_a_body_changed_after_signing_is_rejected(): void
    {
        $timestamp = (string) now()->getTimestamp();
        $signed = $this->encode($this->examplePayload());
        $tampered = str_replace('"4010.00"', '"40.10"', $signed);

        $this->postWebhook($tampered, ['X-Mailroom-Signature' => $this->sign($timestamp, $signed)], timestamp: (int) $timestamp)
            ->assertUnauthorized()
            ->assertExactJson(['code' => 'signature_invalid']);

        $this->assertNothingWritten();
    }

    public function test_a_signature_over_another_timestamp_is_rejected(): void
    {
        $body = $this->encode($this->examplePayload());
        $now = now()->getTimestamp();

        $this->postWebhook($body, ['X-Mailroom-Signature' => $this->sign((string) ($now - 1), $body)], timestamp: $now)
            ->assertUnauthorized()
            ->assertExactJson(['code' => 'signature_invalid']);
    }

    /** @return array<string, array{array<string, string|null>, int, string}> */
    public static function missingOrMalformedHeaders(): array
    {
        return [
            'no signature' => [['X-Mailroom-Signature' => null], 401, 'signature_missing'],
            'signature without the scheme' => [['X-Mailroom-Signature' => str_repeat('a', 64)], 401, 'signature_missing'],
            'signature with another scheme' => [['X-Mailroom-Signature' => 'sha1='.str_repeat('a', 40)], 401, 'signature_missing'],
            'no timestamp' => [['X-Mailroom-Timestamp' => null], 401, 'timestamp_invalid'],
            'timestamp not a number' => [['X-Mailroom-Timestamp' => '2026-11-28T10:00:00Z'], 401, 'timestamp_invalid'],
            'no delivery id' => [['X-Mailroom-Delivery' => null], 400, 'delivery_id_invalid'],
            'delivery id not a UUID' => [['X-Mailroom-Delivery' => 'delivery-1'], 400, 'delivery_id_invalid'],
        ];
    }

    /** @param  array<string, string|null>  $headers */
    #[DataProvider('missingOrMalformedHeaders')]
    public function test_a_missing_or_malformed_header_is_rejected(array $headers, int $status, string $code): void
    {
        $this->postWebhook($this->examplePayload(), $headers)
            ->assertStatus($status)
            ->assertExactJson(['code' => $code]);

        $this->assertNothingWritten();
    }

    /** @return array<string, array{int}> */
    public static function staleTimestamps(): array
    {
        return [
            'five minutes and a second old' => [-301],
            'an hour old' => [-3600],
            'five minutes and a second ahead' => [301],
        ];
    }

    #[DataProvider('staleTimestamps')]
    public function test_a_timestamp_outside_the_tolerance_is_rejected(int $offset): void
    {
        $this->freezeTime();

        $this->postWebhook($this->examplePayload(), timestamp: now()->getTimestamp() + $offset)
            ->assertUnauthorized()
            ->assertExactJson(['code' => 'timestamp_out_of_tolerance']);

        $this->assertNothingWritten();
    }

    public function test_a_timestamp_at_the_edge_of_the_tolerance_is_accepted(): void
    {
        $this->freezeTime();

        $this->postWebhook($this->examplePayload(), timestamp: now()->getTimestamp() - 300)->assertCreated();
    }

    public function test_a_repeated_delivery_is_acknowledged_without_a_second_write(): void
    {
        $deliveryId = (string) Str::uuid();
        $payload = $this->examplePayload();

        $first = $this->postWebhook($payload, deliveryId: $deliveryId)->assertCreated();
        $this->travel(2)->minutes();
        $second = $this->postWebhook($payload, deliveryId: strtoupper($deliveryId));

        $second->assertOk()->assertExactJson(['status' => 'duplicate_delivery', 'invoiceId' => $first->json('invoiceId')]);
        $this->assertDatabaseCount('invoices', 1);
        $this->assertDatabaseCount('invoice_lines', 3);
        $this->assertDatabaseCount('webhook_deliveries', 1);
    }

    public function test_a_known_delivery_is_acknowledged_before_the_body_is_validated(): void
    {
        $deliveryId = (string) Str::uuid();
        $payload = $this->examplePayload();
        $first = $this->postWebhook($payload, deliveryId: $deliveryId)->assertCreated();

        // A retry after the body rules changed: the delivery is booked, so no 422.
        $payload['invoice']['totalGross'] = 4010.0;
        $second = $this->postWebhook($payload, deliveryId: $deliveryId);

        $second->assertOk()->assertExactJson(['status' => 'duplicate_delivery', 'invoiceId' => $first->json('invoiceId')]);
        $this->assertSame('4010.00', Invoice::query()->sole()->total_gross);
        $this->assertDatabaseCount('webhook_deliveries', 1);
    }

    public function test_a_known_delivery_still_needs_a_valid_signature(): void
    {
        $deliveryId = (string) Str::uuid();
        $this->postWebhook($this->examplePayload(), deliveryId: $deliveryId)->assertCreated();

        $body = $this->encode($this->examplePayload());
        $timestamp = (string) now()->getTimestamp();
        $this->postWebhook($body, ['X-Mailroom-Signature' => $this->sign($timestamp, $body, str_repeat('x', 48))], $deliveryId, (int) $timestamp)
            ->assertUnauthorized()
            ->assertExactJson(['code' => 'signature_invalid']);
    }

    public function test_a_new_delivery_of_a_booked_document_is_recorded_but_not_booked_again(): void
    {
        $payload = $this->examplePayload();
        $first = $this->postWebhook($payload)->assertCreated();

        $payload['invoice']['totalGross'] = '1.00';
        $second = $this->postWebhook($payload);

        $second->assertOk()->assertExactJson(['status' => 'duplicate_document', 'invoiceId' => $first->json('invoiceId')]);
        $this->assertDatabaseCount('invoices', 1);
        $this->assertSame('4010.00', Invoice::query()->sole()->total_gross);
        $this->assertEqualsCanonicalizing(
            [DeliveryOutcome::Accepted->value, DeliveryOutcome::DuplicateDocument->value],
            WebhookDelivery::query()->pluck('outcome')->map->value->all(),
        );
    }

    /** @return array<string, array{\Closure(array): array, string, string}> */
    public static function invalidBodies(): array
    {
        return [
            'amount as a JSON number' => [fn (array $p) => data_set($p, 'invoice.totalGross', 4010.0), 'invoice.totalGross', 'string'],
            'amount with three decimals' => [fn (array $p) => data_set($p, 'invoice.totalNet', '4010.001'), 'invoice.totalNet', 'regex'],
            'invalid NIP checksum' => [fn (array $p) => data_set($p, 'invoice.seller.nip', '3779358055'), 'invoice.seller.nip', 'nip'],
            'no lines' => [fn (array $p) => data_set($p, 'invoice.lines', []), 'invoice.lines', 'required'],
            'unknown VAT rate' => [fn (array $p) => data_set($p, 'invoice.lines.1.vatRate', '7'), 'invoice.lines[1].vatRate', 'enum'],
            'position as a string' => [fn (array $p) => data_set($p, 'invoice.lines.0.position', '1'), 'invoice.lines[0].position', 'integer'],
            'repeated position' => [fn (array $p) => data_set($p, 'invoice.lines.2.position', 1), 'invoice.lines[2].position', 'distinct'],
            'more than 1000 lines' => [fn (array $p) => data_set($p, 'invoice.lines', array_map(fn (int $i) => [...$p['invoice']['lines'][0], 'position' => $i], range(1, 1001))), 'invoice.lines', 'max'],
            'repeated rate total' => [fn (array $p) => data_set($p, 'invoice.rateTotals', [...$p['invoice']['rateTotals'], $p['invoice']['rateTotals'][0]]), 'invoice.rateTotals[1].rate', 'distinct'],
            'number with surrounding spaces' => [fn (array $p) => data_set($p, 'invoice.number', ' 013/09/26 '), 'invoice.number', 'regex'],
            'impossible date' => [fn (array $p) => data_set($p, 'invoice.issueDate', '2026-02-30'), 'invoice.issueDate', 'date_format'],
            'unknown event' => [fn (array $p) => data_set($p, 'event', 'invoice.rejected'), 'event', 'in'],
            'document id not a UUID' => [fn (array $p) => data_set($p, 'documentId', '42'), 'documentId', 'uuid'],
            'received time without a zone' => [fn (array $p) => data_set($p, 'receivedAt', '2026-09-29T07:42:10'), 'receivedAt', 'regex'],
            'paid as a string' => [fn (array $p) => data_set($p, 'invoice.payment.paid', 'false'), 'invoice.payment.paid', 'boolean'],
            'no payment object' => [function (array $p) {
                unset($p['invoice']['payment']);

                return $p;
            }, 'invoice.payment', 'present'],
        ];
    }

    /** @param  \Closure(array): array  $break */
    #[DataProvider('invalidBodies')]
    public function test_an_invalid_body_is_rejected_with_the_failing_field(\Closure $break, string $path, string $type): void
    {
        $response = $this->postWebhook($break($this->examplePayload()));

        $response->assertUnprocessable()->assertJsonPath('code', 'invalid_payload');
        $this->assertContains(['path' => $path, 'type' => $type], $response->json('details.errors'));
        $this->assertNothingWritten();
    }

    public function test_a_body_that_is_not_json_is_rejected_as_a_whole(): void
    {
        $this->postWebhook('{"event": "invoice.approved",')
            ->assertUnprocessable()
            ->assertExactJson(['code' => 'invalid_payload', 'details' => ['errors' => [['path' => '', 'type' => 'malformed_json']]]]);

        $this->postWebhook($this->examplePayload(), ['Content-Type' => 'text/plain'])
            ->assertUnprocessable()
            ->assertJsonPath('details.errors.0.type', 'malformed_json');

        $this->assertNothingWritten();
    }

    public function test_unknown_fields_are_ignored_and_optional_fields_get_their_defaults(): void
    {
        $payload = $this->examplePayload('invoice-0001');
        $payload['schemaHint'] = 'v1.1';
        $payload['invoice']['seller']['regon'] = '123456789';
        unset($payload['invoice']['currency'], $payload['invoice']['seller']['countryCode'], $payload['invoice']['payment']['paid']);

        $this->postWebhook($payload)->assertCreated();

        $invoice = Invoice::query()->sole();
        $this->assertSame('PLN', $invoice->currency);
        $this->assertSame('PL', $invoice->seller_country_code);
        $this->assertFalse($invoice->paid);
        $this->assertSame('accounting@wektra.example', $invoice->approved_by);
    }

    public function test_a_body_over_the_size_limit_is_rejected(): void
    {
        config(['accounting.webhook.max_bytes' => 1000]);

        $this->postWebhook($this->examplePayload())
            ->assertStatus(413)
            ->assertExactJson(['code' => 'payload_too_large', 'details' => ['maxBytes' => 1000]]);
    }

    public function test_without_a_configured_secret_every_request_fails_as_a_server_error(): void
    {
        $payload = $this->examplePayload();
        $body = $this->encode($payload);
        $timestamp = (string) now()->getTimestamp();
        $signature = $this->sign($timestamp, $body, '');
        config(['accounting.webhook.secret' => '']);

        $this->postWebhook($body, ['X-Mailroom-Signature' => $signature], timestamp: (int) $timestamp)
            ->assertStatus(500)
            ->assertExactJson(['code' => 'server_error']);

        $this->assertNothingWritten();
    }

    public function test_other_methods_and_paths_answer_with_codes(): void
    {
        $this->getJson('/api/invoices')->assertStatus(405)->assertExactJson(['code' => 'method_not_allowed']);
        $this->postJson('/api/unknown')->assertNotFound()->assertExactJson(['code' => 'not_found']);
    }

    private function assertNothingWritten(): void
    {
        $this->assertDatabaseCount('invoices', 0);
        $this->assertDatabaseCount('invoice_lines', 0);
        $this->assertDatabaseCount('webhook_deliveries', 0);
    }
}
