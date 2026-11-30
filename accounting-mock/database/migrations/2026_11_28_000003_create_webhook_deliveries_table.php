<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        // Every processed delivery (X-Mailroom-Delivery), for idempotency and the audit trail.
        Schema::create('webhook_deliveries', function (Blueprint $table) {
            $table->uuid('id')->primary();
            $table->foreignId('invoice_id')->constrained()->cascadeOnDelete();
            $table->string('outcome', 32);
            // X-Mailroom-Timestamp of the attempt that was processed.
            $table->timestamp('signed_at');
            $table->timestamp('created_at');
        });
    }

    public function down(): void
    {
        Schema::dropIfExists('webhook_deliveries');
    }
};
