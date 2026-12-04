<?php

use App\Http\Controllers\Api\ReceiveInvoiceController;
use App\Http\Middleware\AnswerKnownDelivery;
use App\Http\Middleware\VerifyWebhookSignature;
use Illuminate\Support\Facades\Route;

// Incoming invoice webhook from Digital Mailroom (docs/webhook.md). The order matters:
// the signature first, then a known delivery id, then (in the form request) the body.
Route::post('/invoices', ReceiveInvoiceController::class)
    ->middleware([VerifyWebhookSignature::class, AnswerKnownDelivery::class])
    ->name('api.invoices.store');
