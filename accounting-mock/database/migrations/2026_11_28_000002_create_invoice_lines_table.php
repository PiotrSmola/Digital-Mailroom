<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        Schema::create('invoice_lines', function (Blueprint $table) {
            $table->id();
            $table->foreignId('invoice_id')->constrained()->cascadeOnDelete();
            $table->unsignedInteger('position');
            $table->string('name', 512);
            $table->string('unit', 256)->nullable();
            // Decimal strings as sent: up to 6 (quantity) and 8 (unit price) places.
            $table->string('quantity', 32)->nullable();
            $table->string('unit_net_price', 32)->nullable();
            $table->bigInteger('net_value');
            $table->string('vat_rate', 4);
            $table->timestamps();

            $table->unique(['invoice_id', 'position']);
        });
    }

    public function down(): void
    {
        Schema::dropIfExists('invoice_lines');
    }
};
