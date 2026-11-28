<?php

use App\Http\Controllers\Api\ReceiveInvoiceController;
use App\Http\Middleware\VerifyWebhookSignature;
use Illuminate\Support\Facades\Route;

// Incoming invoice webhook from Digital Mailroom (docs/webhook.md).
Route::post('/invoices', ReceiveInvoiceController::class)
    ->middleware(VerifyWebhookSignature::class)
    ->name('api.invoices.store');
