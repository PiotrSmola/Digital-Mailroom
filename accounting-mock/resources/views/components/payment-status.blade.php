{{-- Payment status of an invoice: always an icon and a word, never colour alone. --}}
@props(['invoice'])
@if ($invoice->paid)
    <span class="status status--paid">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8.5l3 3 6-7" /></svg>
        Zapłacona
    </span>
@elseif ($invoice->isOverdue())
    <span class="status status--overdue">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 4.5v4M8 11v.5" /><circle cx="8" cy="8" r="6.25" /></svg>
        Po terminie
    </span>
@else
    <span class="status status--due">
        <svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="6.25" /><path d="M8 5v3.25l2 1.25" /></svg>
        Do zapłaty
    </span>
@endif
