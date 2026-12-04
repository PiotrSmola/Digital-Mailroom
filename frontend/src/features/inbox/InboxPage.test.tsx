import { act, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it, onTestFinished, vi } from 'vitest';

import i18n from '../../lib/i18n';
import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';
import { FIXTURE_NEEDS_REVIEW, FIXTURE_TOTAL } from '../../test/fixtureCounts';
import { TABLE_MEDIA_QUERY } from './InboxPage';

/**
 * Answers the inbox query (and only it) with `answer`; other GraphQL requests (the
 * navigation counts) go on to the mock API.
 */
function onInboxQuery(answer: (variables: Record<string, unknown>) => Response | undefined) {
  server.use(
    http.post(
      '*/graphql',
      async ({ request }) => {
        const body = (await request.clone().json()) as { query?: string; variables?: Record<string, unknown> };
        if (!body.query?.includes('query InboxDocuments')) return undefined;
        return answer(body.variables ?? {});
      },
    ),
  );
}

/** The table layout (from 768 px); jsdom's default answer is "no", i.e. the cards. */
function wideScreen() {
  const original = Object.getOwnPropertyDescriptor(window, 'matchMedia');
  onTestFinished(() => {
    if (original) Object.defineProperty(window, 'matchMedia', original);
  });
  window.matchMedia = vi.fn(
    (query: string) =>
      ({
        matches: query === TABLE_MEDIA_QUERY,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(() => false),
      }),
  );
}

const tab = (name: RegExp) => within(screen.getByRole('group', { name: 'Status dokumentów' })).getByRole('button', { name });

function cardLinks(): string[] {
  return within(screen.getByRole('list', { name: 'Lista dokumentów' }))
    .getAllByRole('link')
    .map((link) => link.textContent);
}

async function someDocuments(count: number): Promise<void> {
  for (let index = 0; index < count; index++) {
    mockDb.upload(ADMIN, { name: `extra-${String(index).padStart(2, '0')}.pdf`, type: 'application/pdf', size: 100, sha256: `sha-${String(index)}` });
  }
  await Promise.resolve();
}

describe('InboxPage', () => {
  it('lists the documents with their key facts in a table and links each to its details', async () => {
    wideScreen();
    renderApp('/');
    await findPageHeading('Skrzynka');

    const table = await screen.findByRole('table');
    // Every fixture for the admin, plus the header row.
    expect(within(table).getAllByRole('row')).toHaveLength(FIXTURE_TOTAL + 1);
    const row = within(table).getByRole('row', { name: /invoice-pdf-0002\.pdf/ });
    expect(within(row).getByRole('link', { name: 'invoice-pdf-0002.pdf' })).toHaveAttribute(
      'href',
      '/documents/0b8c4aff-1755-571b-afbf-a413d22621a7',
    );
    expect(row).toHaveTextContent('Faktura');
    expect(row).toHaveTextContent('Do sprawdzenia');
    expect(row).toHaveTextContent('Biuro Kosiec sp. z o.o.');
    expect(row).toHaveTextContent('Nr 150/09/26');
    expect(row).toHaveTextContent(/3212,25\s?zł/);
    expect(row).toHaveTextContent('Księgowość');
    // A document not classified yet says so instead of an empty cell.
    const email = within(table).getByRole('row', { name: /zapytanie-o-termin-kursu\.eml/ });
    expect(email).toHaveTextContent('Przed rozpoznaniem typu');
    expect(email).toHaveTextContent('Bez działu');
    expect(screen.getByText(`1–${String(FIXTURE_TOTAL)} z ${String(FIXTURE_TOTAL)}`)).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'Przyjęto' })).toHaveAttribute('aria-sort', 'descending');
  });

  it('shows cards below 768 px', async () => {
    renderApp('/');
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    });
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    // Newest first.
    expect(cardLinks()[0]).toBe('zapytanie-o-termin-kursu.eml');
  });

  it('shows a reviewer their documents, without the department filter and column', async () => {
    wideScreen();
    renderApp('/', { user: ACCOUNTING_REVIEWER });
    const table = await screen.findByRole('table');
    expect(within(table).getAllByRole('row')).toHaveLength(11);
    expect(within(table).getByRole('row', { name: /invoice-pdf-0002\.pdf/ })).not.toHaveTextContent('Księgowość');
    expect(screen.queryByLabelText('Dział')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Typ dokumentu')).toBeInTheDocument();
  });

  it('filters by status with counts on the tabs, and keeps the filter in the URL', async () => {
    const { router, user } = renderApp('/');
    await waitFor(() => {
      expect(tab(/^Do sprawdzenia/)).toHaveAccessibleName(`Do sprawdzenia (${String(FIXTURE_NEEDS_REVIEW)})`);
    });
    expect(tab(/^Wszystkie/)).toHaveAccessibleName(`Wszystkie (${String(FIXTURE_TOTAL)})`);
    expect(tab(/^W przetwarzaniu/)).toHaveAccessibleName('W przetwarzaniu (4)');
    expect(tab(/^Z błędem/)).toHaveAccessibleName('Z błędem (2)');
    expect(tab(/^Zatwierdzone/)).toHaveAccessibleName('Zatwierdzone (3)');
    expect(tab(/^Wszystkie/)).toHaveAttribute('aria-pressed', 'true');

    await user.click(tab(/^Do sprawdzenia/));
    expect(router.state.location.search).toBe('?status=needs_review');
    await waitFor(() => {
      expect(cardLinks()).toEqual([
        'customer_email-eml-0002.eml',
        'trainee_request-pdf-0002.pdf',
        'invoice-pdf-0002.pdf',
        'zdjecie-dokumentu.jpg',
        'korekta-FK-12-11-2026.xml',
        'invoice-pdf-0000.pdf',
      ]);
    });
    expect(tab(/^Do sprawdzenia/)).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByText(`1–${String(FIXTURE_NEEDS_REVIEW)} z ${String(FIXTURE_NEEDS_REVIEW)}`)).toBeInTheDocument();
  });

  it('applies the filters from the URL and narrows the counts with them', async () => {
    renderApp('/?type=unknown&department=accounting');
    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeInTheDocument();
    });
    expect(screen.getByLabelText('Typ dokumentu')).toHaveValue('unknown');
    expect(screen.getByLabelText('Dział')).toHaveValue('accounting');
    expect(tab(/^Wszystkie/)).toHaveAccessibleName('Wszystkie (0)');
  });

  it('searches by file name, number, seller or NIP after a pause in typing', async () => {
    const { router, user } = renderApp('/');
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    });
    const search = screen.getByRole('searchbox', { name: 'Szukaj' });
    await user.type(search, '159-697-04-73');
    await waitFor(() => {
      expect(router.state.location.search).toBe('?q=159-697-04-73');
    });
    await waitFor(() => {
      expect(cardLinks()).toEqual(['invoice-ksef_xml-0002.xml', 'invoice-pdf-0002.pdf']);
    });
    expect(search).toHaveFocus();

    // Typing replaces the history entry; another URL (a link, back/forward) sets the text.
    await act(async () => {
      await router.navigate('/?q=Bistro');
    });
    await waitFor(() => {
      expect(search).toHaveValue('Bistro');
    });
    await waitFor(() => {
      expect(cardLinks()).toEqual(['invoice-ksef_xml-0001.xml', 'invoice-pdf-0001.pdf']);
    });
  });

  it('says when the received dates are backwards and does not apply them', async () => {
    renderApp('/?from=2026-11-20&to=2026-11-01');
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    });
    expect(screen.getByLabelText('Przyjęto do')).toHaveAccessibleDescription(/przed datą „od”/);
  });

  it('filters by the received dates', async () => {
    renderApp('/?from=2026-11-23&to=2026-11-23');
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(7);
    });
  });

  it('sorts by the received column and by the order select', async () => {
    wideScreen();
    const { router, user } = renderApp('/');
    const table = await screen.findByRole('table');
    await user.click(within(table).getByRole('button', { name: 'Przyjęto' }));
    expect(router.state.location.search).toBe('?sort=received_at_asc');
    await waitFor(() => {
      expect(within(table).getAllByRole('link')[0]).toHaveTextContent('invoice-ksef_xml-0000.xml');
    });
    expect(screen.getByRole('columnheader', { name: 'Przyjęto' })).toHaveAttribute('aria-sort', 'ascending');
    expect(screen.getByLabelText('Kolejność')).toHaveValue('received_at_asc');

    await user.selectOptions(screen.getByLabelText('Kolejność'), 'updated_at_desc');
    expect(router.state.location.search).toBe('?sort=updated_at_desc');
    await waitFor(() => {
      expect(screen.getByRole('columnheader', { name: 'Przyjęto' })).toHaveAttribute('aria-sort', 'none');
    });
  });

  it('pages forwards and back with the cursors', async () => {
    await someDocuments(10);
    const { user } = renderApp('/');
    await waitFor(() => {
      expect(screen.getByText('1–25 z 26')).toBeInTheDocument();
    });
    await user.click(screen.getByRole('button', { name: 'Następna strona' }));
    await waitFor(() => {
      expect(screen.getByText('26–26 z 26')).toBeInTheDocument();
    });
    expect(cardLinks()).toEqual(['invoice-ksef_xml-0000.xml']);
    await user.click(screen.getByRole('button', { name: 'Poprzednia strona' }));
    await waitFor(() => {
      expect(screen.getByText('1–25 z 26')).toBeInTheDocument();
    });
    // A new filter starts from the first page.
    await user.click(screen.getByRole('button', { name: 'Następna strona' }));
    await waitFor(() => {
      expect(screen.getByText('26–26 z 26')).toBeInTheDocument();
    });
    await user.click(tab(/^W przetwarzaniu/));
    await waitFor(() => {
      expect(screen.getByText(/^1–\d+ z \d+$/)).toBeInTheDocument();
    });
  });

  it('goes back to the first page when the cursor is no longer valid', async () => {
    await someDocuments(10);
    const { user } = renderApp('/');
    await waitFor(() => {
      expect(screen.getByText('1–25 z 26')).toBeInTheDocument();
    });
    onInboxQuery((variables) => {
      const page = variables.page as { after?: string } | undefined;
      if (!page?.after) return undefined;
      return HttpResponse.json({ errors: [{ message: 'invalid cursor', extensions: { code: 'invalid_cursor' } }] });
    });
    await user.click(screen.getByRole('button', { name: 'Następna strona' }));
    await waitFor(() => {
      expect(screen.getByText('1–25 z 26')).toBeInTheDocument();
    });
    expect(screen.getByRole('button', { name: 'Poprzednia strona' })).toHaveAttribute('aria-disabled', 'true');
  });

  it('offers an upload when the inbox is empty, and clearing when filters hide everything', async () => {
    const { user, router } = renderApp('/?q=nie-ma-takiego&status=failed');
    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeInTheDocument();
    });
    // Two "clear" buttons: under the filters and in the empty state; either does it.
    const [clear] = screen.getAllByRole('button', { name: 'Wyczyść filtry' }).slice(-1);
    if (!clear) throw new Error('no clear button');
    await user.click(clear);
    expect(router.state.location.search).toBe('');
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    });
    expect(screen.getByRole('searchbox', { name: 'Szukaj' })).toHaveValue('');
  });

  it('shows the empty inbox with an upload button', async () => {
    onInboxQuery(() =>
      HttpResponse.json({
        data: { documents: { nodes: [], pageInfo: { hasNextPage: false, endCursor: null }, totalCount: 0, statusCounts: [] } },
      }),
    );
    const { user } = renderApp('/');
    expect(await screen.findByRole('heading', { level: 2, name: 'Skrzynka jest pusta' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Prześlij pierwszy dokument' }));
    expect(await screen.findByRole('dialog', { name: 'Prześlij dokumenty' })).toBeInTheDocument();
  });

  it('shows a load failure with a retry', async () => {
    let failures = 1;
    onInboxQuery(() => {
      if (failures === 0) return undefined;
      failures -= 1;
      return HttpResponse.json({ code: 'internal_error' }, { status: 500 });
    });
    const { user } = renderApp('/');
    expect(await screen.findByRole('heading', { level: 2, name: 'Nie udało się wczytać dokumentów' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Spróbuj ponownie' }));
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    });
  });

  it('shows new and changed rows in place, marked and announced, without moving focus', async () => {
    const { user } = renderApp('/');
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    });
    const search = screen.getByRole('searchbox', { name: 'Szukaj' });
    await user.click(search);

    act(() => {
      mockDb.upload(ADMIN, { name: 'wezwanie-do-zaplaty.pdf', type: 'application/pdf', size: 1000, sha256: 'new-one' });
    });
    await waitFor(() => {
      expect(cardLinks()[0]).toBe('wezwanie-do-zaplaty.pdf');
    });
    const card = screen.getByRole('link', { name: 'wezwanie-do-zaplaty.pdf' }).closest('li') as HTMLElement;
    expect(within(card).getByText('Nowy')).toBeInTheDocument();
    expect(card).toHaveAttribute('data-mark', 'new');
    expect(screen.getByTestId('inbox-live')).toHaveTextContent('1 nowy dokument.');
    expect(search).toHaveFocus();

    const waiting = mockDb.find('0b8c4aff-1755-571b-afbf-a413d22621a7');
    act(() => {
      mockDb.reject(ADMIN, '0b8c4aff-1755-571b-afbf-a413d22621a7', { version: waiting?.version ?? 1, reason: 'illegible' });
    });
    await waitFor(() => {
      expect(screen.getByTestId('inbox-live')).toHaveTextContent('invoice-pdf-0002.pdf: Odrzucony.');
    });
    const changed = screen.getByRole('link', { name: 'invoice-pdf-0002.pdf' }).closest('li') as HTMLElement;
    expect(changed).toHaveAttribute('data-mark', 'changed');
    expect(changed).toHaveTextContent('Odrzucony');
    expect(tab(/^Do sprawdzenia/)).toHaveAccessibleName(`Do sprawdzenia (${String(FIXTURE_NEEDS_REVIEW - 1)})`);
    expect(search).toHaveFocus();
  });

  it('keeps the rows still while the pointer is over the list', async () => {
    const { user } = renderApp('/');
    await waitFor(() => {
      expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    });
    const list = screen.getByRole('list', { name: 'Lista dokumentów' });
    await user.hover(list);

    act(() => {
      mockDb.upload(ADMIN, { name: 'pod-kursorem.pdf', type: 'application/pdf', size: 1000, sha256: 'under-pointer' });
    });
    await waitFor(() => {
      expect(screen.getByTestId('inbox-live')).toHaveTextContent('1 nowy dokument.');
    });
    // Announced, but not inserted under the pointer.
    expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
    expect(cardLinks()).not.toContain('pod-kursorem.pdf');

    await user.unhover(list);
    expect(cardLinks()[0]).toBe('pod-kursorem.pdf');
  });

  it('shows the inbox in English', async () => {
    await i18n.changeLanguage('en');
    wideScreen();
    renderApp('/');
    await findPageHeading('Inbox');
    const table = await screen.findByRole('table');
    const row = within(table).getByRole('row', { name: /invoice-pdf-0002\.pdf/ });
    expect(row).toHaveTextContent('Needs review');
    expect(row).toHaveTextContent('No. 150/09/26');
    expect(screen.getByRole('button', { name: 'Upload documents' })).toBeInTheDocument();
  });
});
