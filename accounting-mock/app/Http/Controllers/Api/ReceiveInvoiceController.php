<?php

namespace App\Http\Controllers\Api;

use App\Actions\BookInvoice;
use App\Http\Controllers\Controller;
use App\Http\Requests\ReceiveInvoiceRequest;
use Illuminate\Http\JsonResponse;

/**
 * POST /api/invoices: an approved invoice from Digital Mailroom. The middleware verified
 * the signature and answered a known delivery id; the form request validated the body.
 */
final class ReceiveInvoiceController extends Controller
{
    public function __invoke(ReceiveInvoiceRequest $request, BookInvoice $bookInvoice): JsonResponse
    {
        return $bookInvoice->handle($request->deliveryId(), $request->signedAt(), $request->validated())->toResponse();
    }
}
