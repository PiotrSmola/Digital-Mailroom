<?php

namespace Database\Factories;

use App\Models\Invoice;
use App\Models\InvoiceLine;
use Illuminate\Database\Eloquent\Factories\Factory;

/**
 * A booked invoice: 1000.00 net at 23%. Add lines with `->has(InvoiceLine::factory(), 'lines')`.
 *
 * @extends Factory<Invoice>
 */
class InvoiceFactory extends Factory
{
    public function definition(): array
    {
        $issued = fake()->dateTimeBetween('-60 days', '-10 days');

        return [
            'document_id' => fake()->uuid(),
            'number' => 'FV/'.fake()->unique()->numerify('####/2026'),
            'issue_date' => $issued,
            'sale_date' => $issued,
            'place_of_issue' => fake()->city(),
            'currency' => 'PLN',
            'seller_name' => fake()->company(),
            'seller_nip' => '3779358054',
            'seller_address_line1' => fake()->streetAddress(),
            'seller_address_line2' => fake()->postcode().' '.fake()->city(),
            'seller_country_code' => 'PL',
            'buyer_name' => config('accounting.company'),
            'buyer_nip' => '5832741092',
            'buyer_address_line1' => 'ul. Wektorowa 12',
            'buyer_address_line2' => '90-361 Łódź',
            'buyer_country_code' => 'PL',
            'rate_totals' => [['rate' => '23', 'net' => '1000.00', 'vat' => '230.00']],
            'total_net' => '1000.00',
            'total_vat' => '230.00',
            'total_gross' => '1230.00',
            'payment_due_date' => (clone $issued)->modify('+14 days'),
            'payment_form' => '6',
            'bank_account' => '61109010140000071219812874',
            'paid' => false,
            'payment_date' => null,
            'exemption_basis' => null,
            'document_received_at' => (clone $issued)->modify('+1 day'),
            'approved_at' => (clone $issued)->modify('+1 day +5 minutes'),
            'approved_by' => null,
        ];
    }
}
