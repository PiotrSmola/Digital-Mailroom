import { fireEvent, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import { findPageHeading, renderApp } from '../../test/render';
import { server } from '../../test/server';

// The fixture period of docs/api/fixtures/stats.json: given explicitly, so the tests do
// not depend on today's date.
const FIXTURE = '/stats?from=2026-10-25&to=2026-11-23';

/** A stat tile's `<dd>` by its label (`<dt>`). */
function tile(label: string): HTMLElement {
  const term = screen.getByText(label, { selector: 'dt' });
  const value = term.nextElementSibling;
  if (!(value instanceof HTMLElement)) throw new Error(`no value for ${label}`);
  return value;
}

describe('StatsPage', () => {
  it('shows the headline figures of the period with counts and percentages', async () => {
    renderApp(FIXTURE);

    await findPageHeading('Statystyki');
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    expect(screen.getByText('25 paź 2026 – 23 lis 2026 · 30 dni')).toBeInTheDocument();
    expect(tile('Przyjęte dokumenty')).toHaveTextContent('348');
    expect(tile('Przyjęte dokumenty')).toHaveTextContent('średnio 11,6 dziennie');
    // 341 left automatic processing, 128 of them needed a person.
    expect(tile('Zatwierdzone automatycznie')).toHaveTextContent('62,5%');
    expect(tile('Zatwierdzone automatycznie')).toHaveTextContent('213 z 341 przetworzonych');
    expect(tile('Weryfikacja ręczna')).toHaveTextContent('37,5%');
    expect(tile('Weryfikacja ręczna')).toHaveTextContent('128 z 341 przetworzonych');
    expect(tile('Odsetek błędów')).toHaveTextContent('0,9%');
    expect(tile('Odsetek błędów')).toHaveTextContent('3 z 348 przyjętych');
    // text 612 + classify 1874 + extract 9420 + validate 34 ms (export runs after approval).
    expect(tile('Średni czas przetwarzania')).toHaveTextContent(/^11,9\s/);
  });

  it('describes the throughput in words, as a keyboard-operable chart and as a table', async () => {
    const { user } = renderApp(FIXTURE);

    expect(
      await screen.findByText(
        'Przyjęto 348, zatwierdzono 298, odrzucono 13, z błędem 3. Najwięcej przyjęć: 24 (6 lis 2026).',
      ),
    ).toBeInTheDocument();

    const chart = screen.getByRole('slider', { name: /Wykres przepustowości dziennej/ });
    expect(chart).toHaveAttribute('aria-valuetext', expect.stringMatching(/23 lis 2026: przyjęte 17, zatwierdzone 15, odrzucone 1, z błędem 0\.$/));
    chart.focus();
    await user.keyboard('{Home}');
    expect(chart).toHaveAttribute('aria-valuenow', '1');
    expect(chart).toHaveAttribute('aria-valuetext', expect.stringMatching(/25 paź 2026: przyjęte 3, zatwierdzone 1/));
    await user.keyboard('{ArrowRight}');
    expect(chart).toHaveAttribute('aria-valuetext', expect.stringMatching(/26 paź 2026: przyjęte 10, zatwierdzone 9/));

    const toggle = screen.getByRole('button', { name: 'Pokaż dane dzienne w tabeli' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await user.click(toggle);
    expect(screen.getByRole('button', { name: 'Ukryj tabelę' })).toHaveAttribute('aria-expanded', 'true');
    const table = within(screen.getByRole('table', { name: /Przepustowość dzienna/ }));
    // Header, 30 days, total.
    expect(table.getAllByRole('row')).toHaveLength(32);
    expect(table.getByRole('row', { name: /^Razem 348 298 13 3$/ })).toBeInTheDocument();
  });

  it('lists the mean duration and the runs of every stage in pipeline order', async () => {
    renderApp(FIXTURE);

    const table = within(await screen.findByRole('table', { name: 'Średni czas etapów' }));
    const rows = table.getAllByRole('row').slice(1);
    expect(rows.map((row) => within(row).getByRole('rowheader').textContent)).toEqual([
      'Odczyt tekstu',
      'Rozpoznanie typu',
      'Odczyt danych',
      'Kontrola reguł',
      'Eksport',
    ]);
    expect(rows[0]).toHaveTextContent(/612\sms/);
    expect(rows[2]).toHaveTextContent(/9,4\s.*343/);
  });

  it('keeps the chosen period in the URL', async () => {
    const { user, router } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });

    await user.click(screen.getByRole('radio', { name: /^90 dni/ }));

    expect(router.state.location.search).toBe('?range=90');
    expect(screen.getByRole('radio', { name: /^90 dni/ })).toBeChecked();
    expect(await screen.findByText(/· 90 dni$/)).toBeInTheDocument();
  });

  it('validates a custom period before asking for it', async () => {
    const { user, router } = renderApp('/stats');
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });

    await user.click(screen.getByRole('radio', { name: 'Własny' }));
    const from = screen.getByLabelText('Od');
    const to = screen.getByLabelText('Do');
    fireEvent.change(from, { target: { value: '2026-11-20' } });
    fireEvent.change(to, { target: { value: '2026-11-10' } });
    await user.click(screen.getByRole('button', { name: 'Pokaż' }));

    expect(await screen.findByText('Pierwszy dzień nie może być późniejszy niż ostatni.')).toBeInTheDocument();
    expect(from).toHaveAttribute('aria-invalid', 'true');
    expect(router.state.location.search).toBe('');

    fireEvent.change(from, { target: { value: '2024-01-01' } });
    await user.click(screen.getByRole('button', { name: 'Pokaż' }));
    expect(await screen.findByText('Okres może mieć najwyżej 366 dni.')).toBeInTheDocument();

    fireEvent.change(from, { target: { value: '2026-11-01' } });
    await user.click(screen.getByRole('button', { name: 'Pokaż' }));
    expect(router.state.location.search).toBe('?from=2026-11-01&to=2026-11-10');
    expect(await screen.findByText('1 lis 2026 – 10 lis 2026 · 10 dni')).toBeInTheDocument();
  });

  it('says so when nothing was received in the period, and offers a longer one', async () => {
    const { user, router } = renderApp('/stats?from=2025-01-01&to=2025-01-31');

    expect(await screen.findByRole('heading', { level: 2, name: 'W tym okresie nie przyjęto dokumentów' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Pokaż ostatnie 90 dni' }));

    expect(router.state.location.search).toBe('?range=90');
  });

  it('shows the error state with a way to try again', async () => {
    server.use(http.post('*/graphql', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 })));
    const { user } = renderApp(FIXTURE);

    expect(await screen.findByRole('heading', { level: 2, name: 'Nie udało się wczytać danych' })).toBeInTheDocument();
    server.resetHandlers();
    await user.click(screen.getByRole('button', { name: 'Spróbuj ponownie' }));

    expect(await screen.findByText('Przyjęte dokumenty', { selector: 'dt' })).toBeInTheDocument();
  });
});
