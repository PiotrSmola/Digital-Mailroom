<?php

namespace Tests\Feature;

use App\Models\Invoice;
use App\Models\InvoiceLine;
use Illuminate\Foundation\Testing\RefreshDatabase;
use Tests\Concerns\SendsWebhooks;
use Tests\TestCase;

final class InvoicePagesTest extends TestCase
{
    use RefreshDatabase;
    use SendsWebhooks;

    private const NBSP = "\u{00A0}";

    public function test_the_list_explains_what_to_expect_when_nothing_is_booked(): void
    {
        $this->get('/')
            ->assertOk()
            ->assertSee('<html lang="pl">', escape: false)
            ->assertSee('Nie zaksięgowano jeszcze żadnej faktury')
            ->assertSee('POST /api/invoices');
    }

    public function test_the_list_shows_booked_invoices_newest_first_with_polish_formatting(): void
    {
        $this->travelTo('2026-11-20 09:00:00');
        Invoice::factory()->create(['number' => 'FV/OLD/1', 'seller_name' => 'Starsza Sp. z o.o.']);
        $this->travelTo('2026-11-21 09:00:00');
        $newer = Invoice::factory()->create([
            'number' => 'FV/NEW/2',
            'seller_name' => 'Nowsza S.A.',
            'seller_nip' => '3779358054',
            'total_net' => '12345.60',
            'total_vat' => '2839.49',
            'total_gross' => '15185.09',
            'paid' => true,
        ]);

        $response = $this->get('/');

        $response->assertOk()
            ->assertSeeInOrder(['FV/NEW/2', 'FV/OLD/1'])
            ->assertSee('Nowsza S.A.')
            ->assertSee('NIP 377-935-80-54')
            ->assertSee('12'.self::NBSP.'345,60'.self::NBSP.'zł')
            ->assertSee('15'.self::NBSP.'185,09'.self::NBSP.'zł')
            ->assertSee('Zapłacona')
            ->assertSee(route('invoices.show', $newer))
            // Booked at 10:00 Warsaw time (UTC+1 in November).
            ->assertSee('21.11.2026, 10:00');
    }

    public function test_the_list_can_be_searched_by_number_seller_or_nip(): void
    {
        Invoice::factory()->create(['number' => 'FV/1/2026', 'seller_name' => 'Drukarnia Kolor', 'seller_nip' => '3779358054']);
        Invoice::factory()->create(['number' => 'FV/2/2026', 'seller_name' => 'Catering Smak', 'seller_nip' => '7897881342']);

        $this->get('/?q=drukarnia')->assertSee('FV/1/2026')->assertDontSee('FV/2/2026');
        $this->get('/?q=789-788-13-42')->assertSee('FV/2/2026')->assertDontSee('FV/1/2026');
        $this->get('/?q=nic')->assertSee('Brak faktur pasujących do „nic”');
        $this->get('/?q[]=x')->assertOk();
    }

    public function test_an_invoice_received_through_the_webhook_shows_its_lines_and_deliveries(): void
    {
        $response = $this->postWebhook($this->examplePayload('invoice-0001'))->assertCreated();
        $invoice = Invoice::query()->findOrFail($response->json('invoiceId'));
        $deliveryId = $invoice->deliveries()->value('id');

        $this->get(route('invoices.show', $invoice))
            ->assertOk()
            ->assertSee('Faktura 096/09/26')
            ->assertSeeInOrder(['Usługa cateringowa – szkolenie stacjonarne', 'Serwis kawowy (kawa, herbata, ciastka)'])
            ->assertSee('8%')
            ->assertSee('1'.self::NBSP.'299,24'.self::NBSP.'zł')
            ->assertSee('02 2770 2986 6615 6557 3651 3897')
            ->assertSee('Przelew')
            ->assertSee('accounting@wektra.example')
            ->assertSee($deliveryId)
            ->assertSee('Zaksięgowano');
    }

    public function test_an_invoice_without_optional_values_renders_dashes(): void
    {
        $invoice = Invoice::factory()
            ->has(InvoiceLine::factory()->state(['quantity' => null, 'unit_net_price' => null, 'unit' => null]), 'lines')
            ->create(['payment_due_date' => null, 'payment_form' => null, 'bank_account' => null, 'place_of_issue' => null]);

        $this->get(route('invoices.show', $invoice))->assertOk()->assertSee('—');
    }

    public function test_an_unknown_invoice_is_not_found(): void
    {
        $this->get('/invoices/999')->assertNotFound();
    }

    public function test_the_health_check_reports_the_database(): void
    {
        $this->getJson('/health')->assertOk()->assertExactJson(['status' => 'ok']);
    }
}
