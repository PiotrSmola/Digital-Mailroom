@if ($paginator->hasPages())
    <nav class="pager" aria-label="Strony">
        @if ($paginator->onFirstPage())
            <span class="pager__link" aria-disabled="true">Poprzednia</span>
        @else
            <a class="pager__link" href="{{ $paginator->previousPageUrl() }}" rel="prev">Poprzednia</a>
        @endif

        <span class="pager__info">Strona {{ $paginator->currentPage() }} z {{ $paginator->lastPage() }}</span>

        @if ($paginator->hasMorePages())
            <a class="pager__link" href="{{ $paginator->nextPageUrl() }}" rel="next">Następna</a>
        @else
            <span class="pager__link" aria-disabled="true">Następna</span>
        @endif
    </nav>
@endif
