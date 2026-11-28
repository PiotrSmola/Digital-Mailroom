<?php

use App\Http\Controllers\HealthController;
use App\Http\Controllers\InvoiceController;
use Illuminate\Support\Facades\Route;

Route::get('/', [InvoiceController::class, 'index'])->name('invoices.index');
Route::get('/invoices/{invoice}', [InvoiceController::class, 'show'])->name('invoices.show');

// Container healthcheck: 200 when the database answers.
Route::get('/health', HealthController::class)->name('health');
