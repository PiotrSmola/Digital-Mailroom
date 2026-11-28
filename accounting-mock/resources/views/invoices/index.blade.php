<x-layout title="Faktury kosztowe">
    <div class="page-head">
        <div>
            <h1>Faktury kosztowe</h1>
            <p class="lede">Faktury zatwierdzone w Digital Mailroom i przekazane do księgowania.</p>
        </div>
        <form class="search" role="search" method="get" action="{{ route('invoices.index') }}">
            <label class="visually-hidden" for="q">Szukaj faktury</label>
            <input id="q" name="q" type="search" value="{{ $search }}" placeholder="Numer, sprzedawca lub NIP" autocomplete="off">
            <button type="submit">Szukaj</button>
        </form>
    </div>

    <dl class="stats">
        <div class="stats__item">
            <dt>Zaksięgowane faktury</dt>
            <dd>{{ $summary['count'] }}</dd>
        </div>
        <div class="stats__item">
            <dt>Suma brutto</dt>
            <dd>@money($summary['gross'])</dd>
        </div>
        <div class="stats__item">
            <dt>Do zapłaty</dt>
            <dd>@money($summary['unpaid'])</dd>
        </div>
        <div class="stats__item">
            <dt>Ostatnio zaksięgowano</dt>
            <dd>@datetime($summary['lastBookedAt'])</dd>
        </div>
    </dl>

    @if ($invoices->isEmpty())
        <div class="empty">
            @if ($search !== '')
                <h2>Brak faktur pasujących do „{{ $search }}”</h2>
                <p>Sprawdź numer faktury, nazwę sprzedawcy albo NIP. <a href="{{ route('invoices.index') }}">Pokaż wszystkie faktury</a>.</p>
            @else
                <h2>Nie zaksięgowano jeszcze żadnej faktury</h2>
                <p>Faktura pojawi się tutaj, gdy Digital Mailroom zatwierdzi dokument i wyśle go webhookiem na adres <code>POST /api/invoices</code>.</p>
            @endif
        </div>
    @else
        <div class="table-wrap">
            <table class="table table--stack">
                <caption class="visually-hidden">Zaksięgowane faktury kosztowe, od najnowszej</caption>
                <thead>
                    <tr>
                        <th scope="col">Numer faktury</th>
                        <th scope="col">Sprzedawca</th>
                        <th scope="col">Wystawiona</th>
                        <th scope="col">Termin płatności</th>
                        <th scope="col" class="num">Netto</th>
                        <th scope="col" class="num">VAT</th>
                        <th scope="col" class="num">Brutto</th>
                        <th scope="col">Płatność</th>
                        <th scope="col">Zaksięgowano</th>
                    </tr>
                </thead>
                <tbody>
                    @foreach ($invoices as $invoice)
                        <tr>
                            <th scope="row" data-label="Numer faktury">
                                <a class="row-link" href="{{ route('invoices.show', $invoice) }}">{{ $invoice->number }}</a>
                            </th>
                            <td data-label="Sprzedawca">
                                <div>
                                    <span class="party">{{ $invoice->seller_name }}</span>
                                    <span class="sub">NIP @nip($invoice->seller_nip)</span>
                                </div>
                            </td>
                            <td data-label="Wystawiona">@date($invoice->issue_date)</td>
                            <td data-label="Termin płatności">@date($invoice->payment_due_date)</td>
                            <td data-label="Netto" class="num">@money($invoice->total_net)</td>
                            <td data-label="VAT" class="num">@money($invoice->total_vat)</td>
                            <td data-label="Brutto" class="num num--strong">@money($invoice->total_gross)</td>
                            <td data-label="Płatność"><x-payment-status :invoice="$invoice" /></td>
                            <td data-label="Zaksięgowano" class="nowrap">@datetime($invoice->created_at)</td>
                        </tr>
                    @endforeach
                </tbody>
            </table>
        </div>

        {{ $invoices->links() }}
    @endif
</x-layout>
