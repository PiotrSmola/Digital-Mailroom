<?php

namespace App\Http\Controllers\Api;

use App\Actions\BookInvoice;
use App\Http\Controllers\Controller;
use App\Http\Requests\ReceiveInvoiceRequest;
use Illuminate\Http\JsonResponse;

/**
 * POST /api/invoices: an approved invoice from Digital Mailroom. The signature was
 * verified by the middleware and the body by the form request.
 */
final class ReceiveInvoiceController extends Controller
{
    public function __invoke(ReceiveInvoiceRequest $request, BookInvoice $bookInvoice): JsonResponse
    {
        $booking = $bookInvoice->handle($request->deliveryId(), $request->signedAt(), $request->validated());

        return response()->json(
            ['status' => $booking->outcome->value, 'invoiceId' => $booking->invoiceId],
            $booking->outcome->httpStatus(),
        );
    }
}
