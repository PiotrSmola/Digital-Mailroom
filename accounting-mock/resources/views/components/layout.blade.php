@props(['title'])
<!doctype html>
<html lang="pl">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="color-scheme" content="light dark">
    <title>{{ $title }} · Księgowość Wektra</title>
    <link rel="stylesheet" href="{{ asset('css/app.css') }}">
</head>
<body>
    <a class="skip-link" href="#content">Przejdź do treści</a>

    <header class="topbar">
        <div class="wrap topbar__inner">
            <a class="brand" href="{{ route('invoices.index') }}">
                <span class="brand__mark" aria-hidden="true">W</span>
                <span class="brand__name">Wektra <span class="brand__module">Księgowość</span></span>
            </a>
            <nav class="topnav" aria-label="Główna">
                <a href="{{ route('invoices.index') }}" @if (request()->routeIs('invoices.*')) aria-current="page" @endif>Faktury kosztowe</a>
            </nav>
            <span class="topbar__env">Środowisko demonstracyjne</span>
        </div>
    </header>

    <main id="content" class="wrap page">
        {{ $slot }}
    </main>

    <footer class="wrap footer">
        <p>{{ config('accounting.company') }} · system księgowy (atrapa do demonstracji, dane fikcyjne).</p>
        <p>Faktury przychodzą z Digital Mailroom przez podpisany webhook <code>POST /api/invoices</code>.</p>
    </footer>
</body>
</html>
