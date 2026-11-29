// QA of the Statistics view beyond the feature's own tests: range switching, the null mean
// time to decision, ratio tiles without data, the chart as a keyboard-operable slider with
// value text, and the data table as its alternative. Behaviour from docs/api (Stats).
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { delay, http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import type { Stats } from '../../api/generated/schema';
import { statsFor } from '../../mocks/graphql';
import { ACCOUNTING_REVIEWER, renderApp } from '../../test/render';
import { server } from '../../test/server';

const FIXTURE = '/stats?from=2026-10-25&to=2026-11-23';

type StatsPatch = (stats: Stats) => Stats;

/** Answers the Stats query with the mock's data, changed by `patch`; records the ranges asked. */
function patchStats(patch: StatsPatch = (stats) => stats, ranges: { from: string; to: string }[] = [], wait = 0) {
  server.use(
    http.post('*/graphql', async ({ request }) => {
      const body = (await request.clone().json()) as { query: string; variables: { range?: { from: string; to: string } } };
      if (!body.query.includes('query Stats') || !body.variables.range) return undefined;
      const { from, to } = body.variables.range;
      ranges.push({ from, to });
      if (wait) await delay(wait);
      return HttpResponse.json({ data: { stats: patch(statsFor(from, to)) } });
    }),
  );
  return ranges;
}

function tile(label: string): HTMLElement {
  const term = screen.getByText(label, { selector: 'dt' });
  const value = term.nextElementSibling;
  if (!(value instanceof HTMLElement)) throw new Error(`no value for ${label}`);
  return value;
}

const slider = () => screen.getByRole('slider', { name: /Wykres przepustowości dziennej/ });

describe('stats QA: range switching', () => {
  it('7, 30 and 90 days ask the server for exactly that many days ending today, and write the URL', async () => {
    const ranges = patchStats();
    const { user, router } = renderApp('/stats');
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    const days = (range: { from: string; to: string }) => (Date.parse(range.to) - Date.parse(range.from)) / 86_400_000 + 1;
    expect(days(ranges[0] ?? { from: '2026-01-01', to: '2026-01-01' })).toBe(30);

    await user.click(screen.getByRole('radio', { name: /^7 dni/ }));
    expect(router.state.location.search).toBe('?range=7');
    await screen.findByText(/· 7 dni$/);
    await user.click(screen.getByRole('radio', { name: /^90 dni/ }));
    expect(router.state.location.search).toBe('?range=90');
    await screen.findByText(/· 90 dni$/);
    await user.click(screen.getByRole('radio', { name: /^30 dni/ }));
    // The default has no parameter.
    expect(router.state.location.search).toBe('');
    await screen.findByText(/· 30 dni$/);
    expect(ranges.map(days)).toContain(7);
    expect(ranges.map(days)).toContain(90);
    // All ranges end on the same day.
    expect(new Set(ranges.map((range) => range.to)).size).toBe(1);
  });

  it('keeps showing the previous figures, dimmed and marked busy, while the next period loads', async () => {
    patchStats((stats) => stats, [], 200);
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' }, { timeout: 3000 });
    await user.click(screen.getByRole('radio', { name: /^7 dni/ }));
    // No skeleton flash: the tiles stay, the container is busy.
    expect(screen.getByText('Przyjęte dokumenty', { selector: 'dt' })).toBeInTheDocument();
    expect(document.querySelector('[aria-busy="true"]')).not.toBeNull();
    await waitFor(() => {
      expect(document.querySelector('[aria-busy="true"]')).toBeNull();
    });
  });

  it('the period selector is a radio group operable with the arrow keys', async () => {
    const { user, router } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    const group = screen.getByRole('group', { name: 'Okres' });
    const radios = within(group).getAllByRole('radio');
    expect(radios).toHaveLength(4);
    const checked = radios.find((radio) => (radio as HTMLInputElement).checked);
    checked?.focus();
    await user.keyboard('{ArrowRight}');
    await waitFor(() => {
      expect(router.state.location.search).not.toBe('?from=2026-10-25&to=2026-11-23');
    });
  });

  it('ignores a malformed period in the URL and falls back to 30 days', async () => {
    renderApp('/stats?range=abc&from=2026-02-30&to=2026-03-01');
    expect(await screen.findByText(/· 30 dni$/)).toBeInTheDocument();
  });

  it('a one-day period is described in the singular and its chart still works', async () => {
    const { user } = renderApp('/stats?from=2026-11-23&to=2026-11-23');
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    expect(screen.getByText(/· 1 dzień$/)).toBeInTheDocument();
    slider().focus();
    await user.keyboard('{ArrowRight}{ArrowLeft}{End}{Home}');
    expect(slider()).toHaveAttribute('aria-valuenow', '1');
    expect(slider()).toHaveAttribute('aria-valuemax', '1');
  });
});

describe('stats QA: tiles without data', () => {
  it('a null mean time to decision is "—" with the reason, never "0" or "NaN"', async () => {
    patchStats((stats) => ({ ...stats, meanTimeToDecisionMs: null }));
    renderApp(FIXTURE);
    await screen.findByText('Średni czas do decyzji', { selector: 'dt' });
    const decision = tile('Średni czas do decyzji');
    expect(decision).toHaveTextContent(/^—/);
    expect(decision).toHaveTextContent('żaden dokument z tego okresu nie ma jeszcze decyzji');
    expect(decision.textContent).not.toMatch(/NaN|undefined|null|Infinity/);
  });

  it('a mean time of 0 ms is a real value, not the placeholder', async () => {
    patchStats((stats) => ({ ...stats, meanTimeToDecisionMs: 0 }));
    renderApp(FIXTURE);
    await screen.findByText('Średni czas do decyzji', { selector: 'dt' });
    expect(tile('Średni czas do decyzji')).not.toHaveTextContent(/^—/);
    expect(tile('Średni czas do decyzji')).toHaveTextContent('od przyjęcia do zatwierdzenia lub odrzucenia');
  });

  it.each([
    [725_000, /^12\smin\s5\ss/],
    [59 * 60_000, /^59\smin/],
    [3 * 3_600_000 + 4 * 60_000, /^3\sgodz\.\s4\smin/],
    [3 * 86_400_000 + 4 * 3_600_000, /^3\sdni\s4\sgodz\./],
  ])('shows a mean time of %i ms in readable units', async (ms, pattern) => {
    patchStats((stats) => ({ ...stats, meanTimeToDecisionMs: ms }));
    renderApp(FIXTURE);
    await screen.findByText('Średni czas do decyzji', { selector: 'dt' });
    expect(tile('Średni czas do decyzji')).toHaveTextContent(pattern);
  });

  it('ratio tiles with an empty denominator show "—" and "brak danych" instead of 0% or NaN', async () => {
    patchStats((stats) => ({
      ...stats,
      manualReviewRate: { count: 0, total: 0 },
      failureRate: { count: 0, total: 0 },
    }));
    renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    for (const label of ['Zatwierdzone automatycznie', 'Weryfikacja ręczna', 'Odsetek błędów']) {
      const value = tile(label);
      expect(value).toHaveTextContent(/^—/);
      expect(value).toHaveTextContent('brak danych');
      expect(value.textContent).not.toMatch(/NaN|Infinity|%/);
    }
    // Received is still a real number.
    expect(tile('Przyjęte dokumenty')).toHaveTextContent('348');
  });

  it('a zero failure count with a real total is 0%, not "no data"', async () => {
    patchStats((stats) => ({ ...stats, failureRate: { count: 0, total: stats.received } }));
    renderApp(FIXTURE);
    await screen.findByText('Odsetek błędów', { selector: 'dt' });
    expect(tile('Odsetek błędów')).toHaveTextContent(/^0\s?%/);
    expect(tile('Odsetek błędów')).toHaveTextContent('0 z 348 przyjętych');
  });

  it('all automatic (manual 0 of N) gives 100% automatic and 0% manual', async () => {
    patchStats((stats) => ({ ...stats, manualReviewRate: { count: 0, total: 100 } }));
    renderApp(FIXTURE);
    await screen.findByText('Weryfikacja ręczna', { selector: 'dt' });
    expect(tile('Zatwierdzone automatycznie')).toHaveTextContent(/^100\s?%/);
    expect(tile('Weryfikacja ręczna')).toHaveTextContent(/^0\s?%/);
  });

  it('a stage with no runs says so instead of a duration', async () => {
    patchStats((stats) => ({
      ...stats,
      stageDurations: stats.stageDurations.map((entry) => (entry.stage === 'export' ? { ...entry, runs: 0, meanMs: null } : entry)),
    }));
    renderApp(FIXTURE);
    const table = within(await screen.findByRole('table', { name: 'Średni czas etapów' }));
    const row = table.getByRole('row', { name: /Eksport/ });
    expect(row).toHaveTextContent('brak przebiegów');
    expect(row.textContent).not.toMatch(/NaN|null|undefined/);
  });

  it('a period with received documents but none decided and no stages does not crash the page', async () => {
    patchStats((stats) => ({
      ...stats,
      meanTimeToDecisionMs: null,
      manualReviewRate: { count: 0, total: 0 },
      stageDurations: stats.stageDurations.map((entry) => ({ ...entry, runs: 0, meanMs: null })),
      throughput: stats.throughput.map((day) => ({ ...day, approved: 0, rejected: 0, failed: 0 })),
    }));
    renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    expect(screen.queryByText(/NaN|Infinity/)).not.toBeInTheDocument();
    expect(slider()).toBeInTheDocument();
  });

  it('a reviewer gets the view too, with figures of their own scope', async () => {
    renderApp(FIXTURE, { user: ACCOUNTING_REVIEWER });
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    const received = Number(/^\d+/.exec(tile('Przyjęte dokumenty').textContent)?.[0]);
    expect(received).toBeGreaterThan(0);
    expect(received).toBeLessThan(348);
  });
});

describe('stats QA: the chart as a slider', () => {
  it('is focusable, has a label, a 1..N range and a value text that reads the active day', async () => {
    renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    const element = slider();
    expect(element).toHaveAttribute('tabindex', '0');
    expect(element).toHaveAttribute('aria-valuemin', '1');
    expect(element).toHaveAttribute('aria-valuemax', '30');
    // Starts at the last day.
    expect(element).toHaveAttribute('aria-valuenow', '30');
    expect(element).toHaveAttribute('aria-valuetext', expect.stringContaining('23 lis 2026'));
    // The drawing itself is hidden from assistive technology: no second, unlabelled graphic.
    expect(element.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('Home, End, arrows, PageUp and PageDown move the day, stay within the range, and keep the readout in step', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    slider().focus();
    await user.keyboard('{End}');
    expect(slider()).toHaveAttribute('aria-valuenow', '30');
    await user.keyboard('{ArrowRight}');
    expect(slider()).toHaveAttribute('aria-valuenow', '30');
    await user.keyboard('{Home}{ArrowLeft}');
    expect(slider()).toHaveAttribute('aria-valuenow', '1');
    await user.keyboard('{PageDown}');
    expect(slider()).toHaveAttribute('aria-valuenow', '8');
    await user.keyboard('{PageUp}{PageUp}');
    expect(slider()).toHaveAttribute('aria-valuenow', '1');
    await user.keyboard('{PageDown}{PageDown}{PageDown}{PageDown}{PageDown}');
    expect(slider()).toHaveAttribute('aria-valuenow', '30');
    // The visible readout names the same day as the value text.
    const text = slider().getAttribute('aria-valuetext') ?? '';
    const readoutDay = /^(.+?): przyjęte/.exec(text)?.[1] ?? '';
    expect(readoutDay).not.toBe('');
    expect(screen.getAllByText(readoutDay).length).toBeGreaterThan(0);
  });

  it('other keys are left alone (Tab still leaves the chart, typing does not move it)', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    slider().focus();
    await user.keyboard('a{ArrowUp}{ArrowDown}');
    expect(slider()).toHaveAttribute('aria-valuenow', '30');
    await user.tab();
    expect(slider()).not.toHaveFocus();
  });

  it('value text carries all four numbers and ends with a full stop', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    slider().focus();
    await user.keyboard('{Home}');
    expect(slider()).toHaveAttribute(
      'aria-valuetext',
      expect.stringMatching(/^.+: przyjęte \d+, zatwierdzone \d+, odrzucone \d+, z błędem \d+\.$/),
    );
  });

  it('a new period starts again at its last day', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    slider().focus();
    await user.keyboard('{Home}');
    expect(slider()).toHaveAttribute('aria-valuenow', '1');
    await user.click(screen.getByRole('radio', { name: /^90 dni/ }));
    await waitFor(() => {
      expect(slider()).toHaveAttribute('aria-valuemax', '90');
    });
    expect(slider()).toHaveAttribute('aria-valuenow', '90');
  });

  it('the pointer picks a day with the mouse and leaving restores the keyboard choice', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    slider().focus();
    await user.keyboard('{Home}');
    const svg = slider().querySelector('svg');
    if (!svg) throw new Error('no svg');
    // jsdom has no layout: the box is at 0, so x maps straight onto the plot (LEFT 36, 640 wide).
    fireEvent.pointerMove(svg, { clientX: 36 + 19.9 * 9 + 5, pointerId: 1 });
    expect(slider()).toHaveAttribute('aria-valuenow', '10');
    fireEvent.pointerLeave(svg);
    expect(slider()).toHaveAttribute('aria-valuenow', '1');
  });
});

describe('stats QA: the data table alternative', () => {
  it('is collapsed by default and hidden from assistive technology, then opens with a labelled toggle', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    expect(screen.queryByRole('table', { name: /Przepustowość dzienna/ })).not.toBeInTheDocument();
    const toggle = screen.getByRole('button', { name: 'Pokaż dane dzienne w tabeli' });
    const controlled = toggle.getAttribute('aria-controls');
    expect(controlled).toBeTruthy();
    expect(document.getElementById(controlled ?? '')).toHaveAttribute('hidden');
    await user.click(toggle);
    expect(document.getElementById(controlled ?? '')).not.toHaveAttribute('hidden');
    expect(screen.getByRole('table', { name: /Przepustowość dzienna/ })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Ukryj tabelę' }));
    expect(screen.queryByRole('table', { name: /Przepustowość dzienna/ })).not.toBeInTheDocument();
  });

  it('the toggle works from the keyboard (Enter and Space)', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    screen.getByRole('button', { name: 'Pokaż dane dzienne w tabeli' }).focus();
    await user.keyboard('{Enter}');
    expect(screen.getByRole('table', { name: /Przepustowość dzienna/ })).toBeInTheDocument();
    await user.keyboard(' ');
    expect(screen.queryByRole('table', { name: /Przepustowość dzienna/ })).not.toBeInTheDocument();
  });

  it('every table row says the same as the slider for that day, and the total matches the summary', async () => {
    const { user } = renderApp(FIXTURE);
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    await user.click(screen.getByRole('button', { name: 'Pokaż dane dzienne w tabeli' }));
    const table = within(screen.getByRole('table', { name: /Przepustowość dzienna/ }));
    const rows = table.getAllByRole('row');
    const body = rows.slice(1, -1);
    expect(body).toHaveLength(30);
    slider().focus();
    await user.keyboard('{Home}');
    for (const [index, row] of body.entries()) {
      if (index % 7 !== 0 && index !== 29) {
        await user.keyboard('{ArrowRight}');
        continue;
      }
      const [day, received, approved, rejected, failed] = [...row.querySelectorAll('th, td')].map((cell) => cell.textContent);
      expect(slider().getAttribute('aria-valuetext')).toBe(
        `${day ?? ''}: przyjęte ${received ?? ''}, zatwierdzone ${approved ?? ''}, odrzucone ${rejected ?? ''}, z błędem ${failed ?? ''}.`,
      );
      await user.keyboard('{ArrowRight}');
    }
    const total = within(rows.at(-1) ?? document.body).getAllByRole('cell');
    expect(total[0]).toHaveTextContent('348');
    expect(tile('Przyjęte dokumenty')).toHaveTextContent('348');
  });

  it('follows the selected period: a 7-day range has 7 data rows', async () => {
    const { user } = renderApp('/stats?from=2026-11-17&to=2026-11-23');
    await screen.findByText('Przyjęte dokumenty', { selector: 'dt' });
    await user.click(screen.getByRole('button', { name: 'Pokaż dane dzienne w tabeli' }));
    const table = within(screen.getByRole('table', { name: /Przepustowość dzienna/ }));
    // Header + 7 days + total.
    expect(table.getAllByRole('row')).toHaveLength(9);
    // Days are real <time> elements, in order.
    const days = table.getAllByRole('rowheader').slice(0, 7).map((header) => header.querySelector('time')?.getAttribute('datetime') ?? '');
    expect(days).toEqual([...days].sort());
    expect(new Set(days).size).toBe(7);
  });

  it('the text summary above the chart matches the table total', async () => {
    renderApp(FIXTURE);
    expect(await screen.findByText(/^Przyjęto 348, zatwierdzono 298, odrzucono 13, z błędem 3\./)).toBeInTheDocument();
  });
});
