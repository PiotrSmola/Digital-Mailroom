import { fireEvent, screen, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import { statsFor } from '../../mocks/graphql';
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
    // meanTimeToDecisionMs 9 663 412 ms: from receipt to approval or rejection.
    expect(tile('Średni czas do decyzji')).toHaveTextContent(/^2\sgodz\.\s41\smin/);
    expect(tile('Średni czas do decyzji')).toHaveTextContent('od przyjęcia do zatwierdzenia lub odrzucenia');
  });

  it('shows no time to decision, and says why, when nothing in the period was decided', async () => {
    server.use(
      http.post('*/graphql', async ({ request }) => {
        const body = (await request.clone().json()) as { query: string; variables: { range?: { from: string; to: string } } };
        // Other operations (the navigation counts) go to the mock API as usual.
        if (!body.query.includes('query Stats') || !body.variables.range) return undefined;
        const { from, to } = body.variables.range;
        return HttpResponse.json({ data: { stats: { ...statsFor(from, to), meanTimeToDecisionMs: null } } });
      }),
    );
    renderApp(FIXTURE);

    await screen.findByText('Średni czas do decyzji', { selector: 'dt' });
    expect(tile('Średni czas do decyzji')).toHaveTextContent(/^—/);
    expect(tile('Średni czas do decyzji')).toHaveTextContent('żaden dokument z tego okresu nie ma jeszcze decyzji');
    // The stage durations are still there.
    expect(screen.getByRole('table', { name: 'Średni czas etapów' })).toBeInTheDocument();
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

  it('picks the day a touch lifts on, not a cancelled one, and a mouse or hovering pen only previews', async () => {
    renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    const chart = screen.getByRole('slider', { name: /Wykres przepustowości dziennej/ });
    const svg = chart.querySelector('svg');
    if (!svg) throw new Error('no chart');
    // jsdom has no layout: the box is at 0, so x maps onto the plot (LEFT 36, RIGHT 7, 640 wide: 30 days of 19.9 px).
    const dayX = (day: number) => 36 + 19.9 * (day - 1) + 5;

    // A tap: down, up, and pointerleave right away when the finger lifts.
    fireEvent.pointerDown(svg, { pointerType: 'touch', clientX: dayX(5), pointerId: 2, buttons: 1 });
    fireEvent.pointerUp(svg, { pointerType: 'touch', clientX: dayX(5), pointerId: 2 });
    fireEvent.pointerLeave(svg, { pointerType: 'touch', pointerId: 2 });
    expect(chart).toHaveAttribute('aria-valuenow', '5');

    // A touch the browser takes over for scrolling picks nothing.
    fireEvent.pointerDown(svg, { pointerType: 'touch', clientX: dayX(20), pointerId: 3, buttons: 1 });
    fireEvent.pointerCancel(svg, { pointerType: 'touch', pointerId: 3 });
    fireEvent.pointerLeave(svg, { pointerType: 'touch', pointerId: 3 });
    expect(chart).toHaveAttribute('aria-valuenow', '5');

    // A pen hovering above the screen previews like a mouse; pressed, it picks.
    fireEvent.pointerMove(svg, { pointerType: 'pen', clientX: dayX(8), pointerId: 4, buttons: 0 });
    expect(chart).toHaveAttribute('aria-valuenow', '8');
    fireEvent.pointerLeave(svg, { pointerType: 'pen', pointerId: 4 });
    expect(chart).toHaveAttribute('aria-valuenow', '5');
    fireEvent.pointerDown(svg, { pointerType: 'pen', clientX: dayX(9), pointerId: 4, buttons: 1 });
    fireEvent.pointerUp(svg, { pointerType: 'pen', clientX: dayX(9), pointerId: 4, buttons: 0 });
    fireEvent.pointerLeave(svg, { pointerType: 'pen', pointerId: 4 });
    expect(chart).toHaveAttribute('aria-valuenow', '9');

    // A mouse over day 12 previews it, and leaving goes back to the picked day.
    fireEvent.pointerMove(svg, { pointerType: 'mouse', clientX: dayX(12), pointerId: 1 });
    expect(chart).toHaveAttribute('aria-valuenow', '12');
    fireEvent.pointerLeave(svg, { pointerType: 'mouse', pointerId: 1 });
    expect(chart).toHaveAttribute('aria-valuenow', '9');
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
