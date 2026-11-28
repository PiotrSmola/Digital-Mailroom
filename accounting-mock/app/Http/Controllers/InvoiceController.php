<?php

namespace App\Http\Controllers;

use App\Models\Invoice;
use App\Support\Money;
use Illuminate\Contracts\View\View;
use Illuminate\Database\Eloquent\Builder;
use Illuminate\Http\Request;

/** The booked invoices: the list (with a search) and one invoice. */
final class InvoiceController extends Controller
{
    public function index(Request $request): View
    {
        $q = $request->query('q');
        $search = is_string($q) ? trim($q) : '';

        $invoices = Invoice::query()
            ->when($search !== '', fn (Builder $query) => $query->where(function (Builder $query) use ($search) {
                $like = "%{$search}%";
                $query->whereLike('number', $like)
                    ->orWhereLike('seller_name', $like)
                    ->orWhere('seller_nip', str_replace(['-', ' '], '', $search));
            }))
            ->latest()
            ->latest('id')
            ->paginate(20)
            ->withQueryString();

        return view('invoices.index', [
            'invoices' => $invoices,
            'search' => $search,
            'summary' => [
                'count' => Invoice::query()->count(),
                'gross' => Money::fromMinor((int) Invoice::query()->sum('total_gross')),
                'unpaid' => Money::fromMinor((int) Invoice::query()->where('paid', false)->sum('total_gross')),
                'lastBookedAt' => Invoice::query()->latest()->first()?->created_at,
            ],
        ]);
    }

    public function show(Invoice $invoice): View
    {
        $invoice->load(['lines', 'deliveries']);

        return view('invoices.show', ['invoice' => $invoice]);
    }
}
