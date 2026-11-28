<?php

namespace Database\Factories;

use App\Enums\VatRate;
use App\Models\Invoice;
use App\Models\InvoiceLine;
use Illuminate\Database\Eloquent\Factories\Factory;

/** @extends Factory<InvoiceLine> */
class InvoiceLineFactory extends Factory
{
    public function definition(): array
    {
        return [
            'invoice_id' => Invoice::factory(),
            'position' => 1,
            'name' => 'Szkolenie BHP dla kadry',
            'unit' => 'usł.',
            'quantity' => '1',
            'unit_net_price' => '1000.00',
            'net_value' => '1000.00',
            'vat_rate' => VatRate::Standard,
        ];
    }
}
