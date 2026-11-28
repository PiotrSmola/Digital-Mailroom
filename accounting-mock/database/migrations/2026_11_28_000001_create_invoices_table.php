<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        // One row per booked cost invoice. Money columns hold grosze (App\Casts\MoneyCast).
        Schema::create('invoices', function (Blueprint $table) {
            $table->id();
            // The Digital Mailroom document: an invoice is booked once.
            $table->uuid('document_id')->unique();
            $table->string('number', 256);
            $table->date('issue_date');
            $table->date('sale_date');
            $table->string('place_of_issue', 256)->nullable();
            $table->char('currency', 3);

            foreach (['seller', 'buyer'] as $party) {
                $table->string("{$party}_name", 512);
                $table->char("{$party}_nip", 10)->index();
                $table->string("{$party}_address_line1", 512);
                $table->string("{$party}_address_line2", 512)->nullable();
                $table->char("{$party}_country_code", 2);
            }

            // [{rate, net, vat}] as sent (decimal strings).
            $table->json('rate_totals');
            $table->bigInteger('total_net');
            $table->bigInteger('total_vat');
            $table->bigInteger('total_gross');

            $table->date('payment_due_date')->nullable();
            $table->string('payment_form', 1)->nullable();
            $table->char('bank_account', 26)->nullable();
            $table->boolean('paid');
            $table->date('payment_date')->nullable();
            $table->string('exemption_basis', 256)->nullable();

            // From the mailroom: when the document arrived and when (and by whom) it was approved.
            $table->timestamp('document_received_at');
            $table->timestamp('approved_at');
            $table->string('approved_by', 320)->nullable();

            // created_at = booked here.
            $table->timestamps();
        });
    }

    public function down(): void
    {
        Schema::dropIfExists('invoices');
    }
};
