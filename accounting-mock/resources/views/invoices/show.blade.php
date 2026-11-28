<x-layout :title="'Faktura '.$invoice->number">
    <p class="crumbs"><a href="{{ route('invoices.index') }}">← Faktury kosztowe</a></p>

    <div class="page-head">
        <div>
            <p class="eyebrow">Faktura VAT</p>
            <h1>{{ $invoice->number }}</h1>
            <p class="lede">{{ $invoice->seller_name }}</p>
        </div>
        <div class="due">
            <span class="due__label">Kwota brutto</span>
            <strong class="due__amount">@money($invoice->total_gross)</strong>
            <x-payment-status :invoice="$invoice" />
        </div>
    </div>

    <dl class="facts">
        <div><dt>Data wystawienia</dt><dd>@date($invoice->issue_date)</dd></div>
        <div><dt>Data sprzedaży</dt><dd>@date($invoice->sale_date)</dd></div>
        <div><dt>Miejsce wystawienia</dt><dd>{{ $invoice->place_of_issue ?? '—' }}</dd></div>
        <div><dt>Waluta</dt><dd>{{ $invoice->currency }}</dd></div>
    </dl>

    <div class="columns">
        @foreach (['seller' => 'Sprzedawca', 'buyer' => 'Nabywca'] as $party => $heading)
            <section class="panel" aria-labelledby="{{ $party }}-heading">
                <h2 id="{{ $party }}-heading">{{ $heading }}</h2>
                <address>
                    <strong>{{ $invoice->{"{$party}_name"} }}</strong><br>
                    {{ $invoice->{"{$party}_address_line1"} }}<br>
                    @if ($invoice->{"{$party}_address_line2"})
                        {{ $invoice->{"{$party}_address_line2"} }}<br>
                    @endif
                    @if ($invoice->{"{$party}_country_code"} !== 'PL')
                        {{ $invoice->{"{$party}_country_code"} }}<br>
                    @endif
                </address>
                <p class="mono-line">NIP @nip($invoice->{"{$party}_nip"})</p>
            </section>
        @endforeach
    </div>

    <section aria-labelledby="lines-heading">
        <h2 id="lines-heading">Pozycje</h2>
        <div class="table-wrap">
            <table class="table table--stack">
                <thead>
                    <tr>
                        <th scope="col" class="num">Lp.</th>
                        <th scope="col">Nazwa</th>
                        <th scope="col" class="num">Ilość</th>
                        <th scope="col">J.m.</th>
                        <th scope="col" class="num">Cena netto</th>
                        <th scope="col" class="num">Stawka VAT</th>
                        <th scope="col" class="num">Wartość netto</th>
                    </tr>
                </thead>
                <tbody>
                    @foreach ($invoice->lines as $line)
                        <tr>
                            <td data-label="Lp." class="num">{{ $line->position }}</td>
                            <th scope="row" data-label="Nazwa" class="line-name">{{ $line->name }}</th>
                            <td data-label="Ilość" class="num">@decimal($line->quantity)</td>
                            <td data-label="J.m.">{{ $line->unit ?? '—' }}</td>
                            <td data-label="Cena netto" class="num">@decimal($line->unit_net_price)</td>
                            <td data-label="Stawka VAT" class="num">{{ $line->vat_rate->label() }}</td>
                            <td data-label="Wartość netto" class="num">@money($line->net_value)</td>
                        </tr>
                    @endforeach
                </tbody>
            </table>
        </div>
    </section>

    <div class="columns">
        <section aria-labelledby="vat-heading">
            <h2 id="vat-heading">Podsumowanie VAT</h2>
            <table class="table table--compact">
                <thead>
                    <tr>
                        <th scope="col">Stawka</th>
                        <th scope="col" class="num">Netto</th>
                        <th scope="col" class="num">VAT</th>
                        <th scope="col" class="num">Brutto</th>
                    </tr>
                </thead>
                <tbody>
                    @foreach ($invoice->vatSummary() as $total)
                        <tr>
                            <th scope="row">{{ $total['rate']->label() }}</th>
                            <td class="num">@money($total['net'])</td>
                            <td class="num">@money($total['vat'])</td>
                            <td class="num">@money($total['gross'])</td>
                        </tr>
                    @endforeach
                </tbody>
                <tfoot>
                    <tr>
                        <th scope="row">Razem</th>
                        <td class="num">@money($invoice->total_net)</td>
                        <td class="num">@money($invoice->total_vat)</td>
                        <td class="num num--strong">@money($invoice->total_gross)</td>
                    </tr>
                </tfoot>
            </table>
            @if ($invoice->exemption_basis)
                <p class="note">Podstawa zwolnienia z VAT: {{ $invoice->exemption_basis }}</p>
            @endif
        </section>

        <section class="panel" aria-labelledby="payment-heading">
            <h2 id="payment-heading">Płatność</h2>
            <dl class="pairs">
                <div><dt>Forma płatności</dt><dd>{{ $invoice->payment_form?->label() ?? '—' }}</dd></div>
                <div><dt>Termin płatności</dt><dd>@date($invoice->payment_due_date)</dd></div>
                <div><dt>Rachunek</dt><dd class="mono">@account($invoice->bank_account)</dd></div>
                <div><dt>Status</dt><dd><x-payment-status :invoice="$invoice" /></dd></div>
                @if ($invoice->payment_date)
                    <div><dt>Data zapłaty</dt><dd>@date($invoice->payment_date)</dd></div>
                @endif
            </dl>
        </section>
    </div>

    <section class="panel" aria-labelledby="origin-heading">
        <h2 id="origin-heading">Pochodzenie</h2>
        <dl class="pairs pairs--wide">
            <div><dt>Dokument w Digital Mailroom</dt><dd class="mono">{{ $invoice->document_id }}</dd></div>
            <div><dt>Wpłynął do kancelarii</dt><dd>@datetime($invoice->document_received_at)</dd></div>
            <div>
                <dt>Zatwierdzono</dt>
                <dd>@datetime($invoice->approved_at) · {{ $invoice->approved_by ?? 'automatycznie, bez uwag' }}</dd>
            </div>
            <div><dt>Zaksięgowano</dt><dd>@datetime($invoice->created_at)</dd></div>
        </dl>

        <h3>Dostawy webhooka</h3>
        <table class="table table--compact table--stack">
            <thead>
                <tr>
                    <th scope="col">Identyfikator dostawy</th>
                    <th scope="col">Podpisano</th>
                    <th scope="col">Odebrano</th>
                    <th scope="col">Wynik</th>
                </tr>
            </thead>
            <tbody>
                @foreach ($invoice->deliveries as $delivery)
                    <tr>
                        <td data-label="Identyfikator" class="mono">{{ $delivery->id }}</td>
                        <td data-label="Podpisano">@datetime($delivery->signed_at)</td>
                        <td data-label="Odebrano">@datetime($delivery->created_at)</td>
                        <td data-label="Wynik">{{ $delivery->outcome->label() }}</td>
                    </tr>
                @endforeach
            </tbody>
        </table>
        <p class="note">Ponowienie z tym samym identyfikatorem dostawy nie zapisuje niczego drugi raz; nowa dostawa tego samego dokumentu jest tylko odnotowana.</p>
    </section>
</x-layout>
