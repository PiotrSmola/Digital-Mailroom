// QA of the inbox beyond the feature's own tests: filters and URL state, live updates that
// must not move rows under the pointer, empty / loading / error states, role scope, and the
// upload edge cases (size boundary, extension case, empty file, cancel, order, duplicates,
// keyboard use). The behaviour comes from docs/api and the plan, not from the code.
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { delay, http, HttpResponse } from 'msw';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ACCOUNTING_REVIEWER, ADMIN, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';
import { FIXTURE_TOTAL } from '../../test/fixtureCounts';
import { FetchXhr } from './upload/fetchXhr.test-helper';
import { MAX_UPLOAD_BYTES } from './upload/uploadFile';

/** Answers the inbox query (and only it); everything else goes on to the mock API. */
function onInboxQuery(answer: (variables: Record<string, unknown>) => Response | Promise<Response | undefined> | undefined) {
  server.use(
    http.post('*/graphql', async ({ request }) => {
      const body = (await request.clone().json()) as { query?: string; variables?: Record<string, unknown> };
      if (!body.query?.includes('query InboxDocuments')) return undefined;
      return answer(body.variables ?? {});
    }),
  );
}

const tab = (name: RegExp) => within(screen.getByRole('group', { name: 'Status dokumentów' })).getByRole('button', { name });

function cardLinks(): string[] {
  return within(screen.getByRole('list', { name: 'Lista dokumentów' }))
    .getAllByRole('link')
    .map((link) => link.textContent);
}

async function loaded(count = FIXTURE_TOTAL) {
  await waitFor(() => {
    expect(cardLinks()).toHaveLength(count);
  });
}

describe('inbox QA: filters and URL state', () => {
  it('ignores unknown or malformed URL values instead of failing', async () => {
    const { router } = renderApp('/?status=bogus&type=spaceship&department=nowhere&sort=random&from=2026-13-45&to=abc');
    await loaded();
    expect(tab(/^Wszystkie/)).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByLabelText('Typ dokumentu')).toHaveValue('');
    expect(screen.getByLabelText('Dział')).toHaveValue('');
    expect(screen.getByLabelText('Kolejność')).toHaveValue('received_at_desc');
    expect(screen.getByLabelText('Przyjęto od')).toHaveValue('');
    expect(screen.getByLabelText('Przyjęto do')).toHaveValue('');
    // Reading the URL does not rewrite it.
    expect(router.state.location.search).toContain('status=bogus');
  });

  it('writes the type and department selects into the URL and combines them with the status', async () => {
    const { router, user } = renderApp('/');
    await loaded();
    await user.selectOptions(screen.getByLabelText('Typ dokumentu'), 'invoice');
    expect(router.state.location.search).toBe('?type=invoice');
    await user.selectOptions(screen.getByLabelText('Dział'), 'accounting');
    expect(router.state.location.search).toBe('?type=invoice&department=accounting');
    await user.click(tab(/^Z błędem/));
    expect(Object.fromEntries(new URLSearchParams(router.state.location.search))).toEqual({
      status: 'failed',
      type: 'invoice',
      department: 'accounting',
    });
    // Only failed invoices of accounting remain: fewer than the failed documents in total.
    await waitFor(() => {
      expect(screen.getByText(/^1–\d+ z \d+$/)).toBeInTheDocument();
    });
    const filtered = cardLinks().length;
    expect(filtered).toBeGreaterThan(0);
    expect(filtered).toBeLessThanOrEqual(2);
    // Counts on the tabs follow the other filters.
    expect(tab(/^Wszystkie/).textContent).not.toContain(`(${String(FIXTURE_TOTAL)})`);
  });

  it('a department with no documents in the status shows the filtered empty state, and clearing keeps the sort order', async () => {
    const { router, user } = renderApp('/?status=rejected&department=trainee_office&sort=received_at_asc');
    expect(await screen.findByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeInTheDocument();
    const clear = screen.getAllByRole('button', { name: 'Wyczyść filtry' }).slice(-1)[0];
    if (!clear) throw new Error('no clear button');
    await user.click(clear);
    expect(router.state.location.search).toBe('?sort=received_at_asc');
    await loaded();
  });

  it('does not put a blank search into the URL or the query', async () => {
    const seen: unknown[] = [];
    onInboxQuery((variables) => {
      seen.push((variables.filter as Record<string, unknown> | undefined)?.search);
      return undefined;
    });
    const { router, user } = renderApp('/');
    await loaded();
    await user.type(screen.getByRole('searchbox', { name: 'Szukaj' }), '   ');
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 450));
    });
    expect(router.state.location.search).toBe('');
    expect(seen.every((value) => value === undefined)).toBe(true);
  });

  it('caps a search text from the URL at 200 characters', async () => {
    renderApp(`/?q=${'a'.repeat(250)}`);
    expect(await screen.findByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeInTheDocument();
    expect(screen.getByRole<HTMLInputElement>('searchbox', { name: 'Szukaj' }).value).toHaveLength(200);
  });

  it('keeps the filters when going back in history', async () => {
    const { router, user } = renderApp('/');
    await loaded();
    await user.click(tab(/^Zatwierdzone/));
    await waitFor(() => {
      expect(router.state.location.search).toBe('?status=approved');
    });
    await act(async () => {
      await router.navigate(-1);
    });
    expect(router.state.location.search).toBe('');
    await waitFor(() => {
      expect(tab(/^Wszystkie/)).toHaveAttribute('aria-pressed', 'true');
    });
    await loaded();
  });

  it('the status tabs are real buttons reachable and operable with the keyboard', async () => {
    const { router, user } = renderApp('/');
    await loaded();
    const target = tab(/^Z błędem/);
    target.focus();
    expect(target).toHaveFocus();
    await user.keyboard('{Enter}');
    expect(router.state.location.search).toBe('?status=failed');
    expect(tab(/^Z błędem/)).toHaveAttribute('aria-pressed', 'true');
    expect(tab(/^Wszystkie/)).toHaveAttribute('aria-pressed', 'false');
  });
});

describe('inbox QA: live updates', () => {
  it('a status change while the pointer is over the list updates the row in place and keeps the order', async () => {
    const { user } = renderApp('/');
    await loaded();
    const before = cardLinks();
    await user.hover(screen.getByRole('list', { name: 'Lista dokumentów' }));
    const doc = mockDb.find('0b8c4aff-1755-571b-afbf-a413d22621a7');
    act(() => {
      mockDb.reject(ADMIN, '0b8c4aff-1755-571b-afbf-a413d22621a7', { version: doc?.version ?? 1, reason: 'illegible' });
    });
    await waitFor(() => {
      expect(screen.getByTestId('inbox-live')).toHaveTextContent('invoice-pdf-0002.pdf: Odrzucony.');
    });
    expect(cardLinks()).toEqual(before);
    const row = screen.getByRole('link', { name: 'invoice-pdf-0002.pdf' }).closest('li') as HTMLElement;
    expect(row).toHaveTextContent('Odrzucony');
  });

  it('several new documents at once are announced as a count, and several changes too', async () => {
    renderApp('/');
    await loaded();
    act(() => {
      mockDb.upload(ADMIN, { name: 'n1.pdf', type: 'application/pdf', size: 10, sha256: 'live-1' });
      mockDb.upload(ADMIN, { name: 'n2.pdf', type: 'application/pdf', size: 10, sha256: 'live-2' });
    });
    await waitFor(() => {
      expect(screen.getByTestId('inbox-live')).toHaveTextContent('2 nowe dokumenty.');
    });
    expect(cardLinks()).toHaveLength(FIXTURE_TOTAL + 2);
  });

  it('does not announce or mark anything when the filter changes', async () => {
    const { user } = renderApp('/');
    await loaded();
    await user.click(tab(/^Zatwierdzone/));
    await waitFor(() => {
      expect(cardLinks().length).toBeLessThan(16);
    });
    expect(screen.getByTestId('inbox-live')).toBeEmptyDOMElement();
    expect(document.querySelector('[data-mark]')).toBeNull();
  });

  it('the live region is a polite status, not an assertive alert', async () => {
    renderApp('/');
    await loaded();
    const region = screen.getByTestId('inbox-live');
    expect(region).toHaveAttribute('role', 'status');
    expect(region).not.toHaveAttribute('aria-live', 'assertive');
  });

  it('keeps the rows, with a warning, when a refresh fails after the list was shown', async () => {
    renderApp('/');
    await loaded();
    onInboxQuery(() => HttpResponse.json({ code: 'internal_error' }, { status: 500 }));
    act(() => {
      mockDb.upload(ADMIN, { name: 'po-awarii.pdf', type: 'application/pdf', size: 10, sha256: 'after-fail' });
    });
    await waitFor(() => {
      expect(screen.getAllByText('Nie udało się wczytać dokumentów').length).toBeGreaterThan(0);
    });
    expect(cardLinks()).toHaveLength(FIXTURE_TOTAL);
  });
});

describe('inbox QA: empty, loading and error states', () => {
  it('shows a polite loading status with the skeleton while the first page loads', async () => {
    onInboxQuery(async () => {
      await delay(150);
      return undefined;
    });
    renderApp('/');
    const status = await screen.findByText('Wczytywanie dokumentów…');
    expect(status.closest('[role="status"]')).toHaveAttribute('aria-live', 'polite');
    await loaded();
    expect(screen.queryByText('Wczytywanie dokumentów…')).not.toBeInTheDocument();
  });

  it('an error does not look like an empty inbox', async () => {
    onInboxQuery(() => HttpResponse.json({ code: 'internal_error' }, { status: 500 }));
    renderApp('/');
    expect(await screen.findByRole('heading', { level: 2, name: 'Nie udało się wczytać dokumentów' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Skrzynka jest pusta' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Spróbuj ponownie' })).toBeInTheDocument();
    // The filters stay usable, the pagination is not shown for an unknown total.
    expect(screen.getByRole('searchbox', { name: 'Szukaj' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Następna strona' })).not.toBeInTheDocument();
  });

  it('a GraphQL error in a 200 response is shown as a load failure too', async () => {
    onInboxQuery(() => HttpResponse.json({ errors: [{ message: 'boom', extensions: { code: 'internal_error' } }] }));
    renderApp('/');
    expect(await screen.findByRole('heading', { level: 2, name: 'Nie udało się wczytać dokumentów' })).toBeInTheDocument();
  });

  it('an empty inbox for a reviewer offers the first upload too', async () => {
    mockDb.reset();
    onInboxQuery(() =>
      HttpResponse.json({
        data: { documents: { nodes: [], pageInfo: { hasNextPage: false, endCursor: null }, totalCount: 0, statusCounts: [] } },
      }),
    );
    renderApp('/', { user: ACCOUNTING_REVIEWER });
    expect(await screen.findByRole('heading', { level: 2, name: 'Skrzynka jest pusta' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Prześlij pierwszy dokument' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Następna strona' })).not.toBeInTheDocument();
  });
});

describe('inbox QA: role scope', () => {
  it('a reviewer never sees documents of other departments, even with a deep link filter for them', async () => {
    renderApp('/?department=trainee_office', { user: ACCOUNTING_REVIEWER });
    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 2, name: 'Brak dokumentów dla tych filtrów' })).toBeInTheDocument();
    });
    // The filter is in effect but its control is not offered.
    expect(screen.queryByLabelText('Dział')).not.toBeInTheDocument();
  });

  it('the reviewer counts only cover their scope', async () => {
    renderApp('/', { user: ACCOUNTING_REVIEWER });
    await waitFor(() => {
      expect(tab(/^Wszystkie/)).toHaveAccessibleName('Wszystkie (10)');
    });
  });

  it('new documents of another department do not appear or get announced for a reviewer', async () => {
    renderApp('/', { user: ACCOUNTING_REVIEWER });
    await loaded(10);
    // An admin uploads: department-less, not the reviewer's own, so out of their scope.
    act(() => {
      mockDb.upload(ADMIN, { name: 'cudzy.pdf', type: 'application/pdf', size: 10, sha256: 'foreign' });
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 100));
    });
    expect(cardLinks()).not.toContain('cudzy.pdf');
    expect(screen.getByTestId('inbox-live')).toBeEmptyDOMElement();
  });

  it('an admin has the department filter and sees every fixture', async () => {
    renderApp('/');
    await loaded();
    expect(screen.getByLabelText('Dział')).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------------------ uploads

/**
 * An XMLHttpRequest stand-in for the cancel test: the file named `wisi.pdf` never gets an
 * answer and fires `abort` when aborted (as a browser does); other files go to the mock API.
 * (FetchXhr cannot show a cancel of a running request: Node's AbortError is not jsdom's.)
 */
class CancellableXhr {
  private readonly inner = new FetchXhr();
  private hanging = false;
  private readonly onAbort: (() => void)[] = [];
  get status() {
    return this.inner.status;
  }
  get responseText() {
    return this.inner.responseText;
  }
  get upload() {
    return this.inner.upload;
  }
  open(method: string, url: string) {
    this.inner.open(method, url);
  }
  setRequestHeader(name: string, value: string) {
    this.inner.setRequestHeader(name, value);
  }
  addEventListener(type: string, listener: () => void) {
    if (type === 'abort') this.onAbort.push(listener);
    this.inner.addEventListener(type, listener);
  }
  send(body: FormData) {
    const file = body.get('file');
    if (file instanceof Blob && 'name' in file && file.name === 'wisi.pdf') {
      this.hanging = true;
      return;
    }
    this.inner.send(body);
  }
  abort() {
    if (this.hanging) for (const listener of this.onAbort) listener();
    else this.inner.abort();
  }
}

function bytes(name: string, size: number, type = 'application/pdf', fill = 7): File {
  const data = new Uint8Array(size);
  data.fill(fill);
  return new File([data], name, { type });
}

function text(name: string, content: string, type = 'application/pdf'): File {
  return new File([content], name, { type });
}

async function openDialog(options: { user?: Parameters<typeof renderApp>[1] } = {}) {
  const rendered = renderApp('/', options.user);
  // `accept` would drop refused files before the panel sees them; users can still pick "all files".
  const user = userEvent.setup({ applyAccept: false });
  await screen.findByRole('link', { name: 'invoice-pdf-0002.pdf' });
  await user.click(screen.getByRole('button', { name: 'Prześlij dokumenty' }));
  const dialog = await screen.findByRole('dialog', { name: 'Prześlij dokumenty' });
  return { ...rendered, user, dialog, input: within(dialog).getByTestId('upload-input') };
}

function item(dialog: HTMLElement, name: string): HTMLElement {
  return within(within(dialog).getByRole('list', { name: 'Przesyłane pliki' })).getByText(name).closest('li') as HTMLElement;
}

describe('inbox QA: upload', () => {
  beforeEach(() => {
    vi.stubGlobal('XMLHttpRequest', FetchXhr);
  });

  it('accepts a file of exactly 10 MiB and rejects one a byte over without sending it', async () => {
    const posts = vi.fn();
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && request.url.endsWith('/api/documents')) posts();
    });
    const { user, dialog, input } = await openDialog();
    await user.upload(input, bytes('dokladnie.pdf', MAX_UPLOAD_BYTES));
    await waitFor(() => {
      expect(item(dialog, 'dokladnie.pdf')).toHaveTextContent('Przesłano');
    });
    expect(posts).toHaveBeenCalledTimes(1);
    expect(mockDb.all().find((document) => document.file.filename === 'dokladnie.pdf')?.file.sizeBytes).toBe(10 * 1024 * 1024);

    await user.upload(input, bytes('o-bajt-za-duzo.pdf', MAX_UPLOAD_BYTES + 1, 'application/pdf', 9));
    expect(item(dialog, 'o-bajt-za-duzo.pdf')).toHaveTextContent('Plik jest za duży. Największy dozwolony rozmiar to 10 MB.');
    expect(posts).toHaveBeenCalledTimes(1);
    server.events.removeAllListeners();
  });

  it('accepts upper-case and mixed-case extensions, also when the browser gives no MIME type', async () => {
    const { user, dialog, input } = await openDialog();
    await user.upload(input, [
      text('FAKTURA.PDF', '%PDF a'),
      text('Skan.JpG', 'jpg bytes', ''),
      text('KSEF.XML', '<xml/>', ''),
      text('Mail.EML', 'From: a', ''),
    ]);
    await waitFor(() => {
      for (const name of ['FAKTURA.PDF', 'Skan.JpG', 'KSEF.XML', 'Mail.EML']) {
        expect(item(dialog, name)).toHaveTextContent('Przesłano');
      }
    });
    expect(mockDb.all().find((d) => d.file.filename === 'FAKTURA.PDF')?.file.contentType).toBe('application/pdf');
  });

  it('refuses an empty file with a clear message and lets the next file through', async () => {
    const { user, dialog, input } = await openDialog();
    await user.upload(input, [new File([], 'pusty.pdf', { type: 'application/pdf' }), text('dobry.pdf', '%PDF ok')]);
    expect(item(dialog, 'pusty.pdf')).toHaveTextContent('Wybrany plik jest pusty.');
    await waitFor(() => {
      expect(item(dialog, 'dobry.pdf')).toHaveTextContent('Przesłano');
    });
    expect(within(dialog).getByRole('status')).toHaveTextContent('dobry.pdf: przesłano.');
  });

  it('refusals are announced in the dialog status region', async () => {
    const { user, dialog, input } = await openDialog();
    await user.upload(input, new File(['x'], 'notatki.txt', { type: 'text/plain' }));
    expect(within(dialog).getByRole('status')).toHaveTextContent('notatki.txt: Ten typ pliku nie jest obsługiwany.');
  });

  it('cancels a file that is being sent: nothing is stored, the status says so, the next file goes on', async () => {
    vi.stubGlobal('XMLHttpRequest', CancellableXhr);
    const { user, dialog, input } = await openDialog();
    await user.upload(input, [text('wisi.pdf', '%PDF hang'), text('nastepny.pdf', '%PDF next')]);
    const bar = await within(dialog).findByRole('progressbar', { name: 'Wysyłanie pliku wisi.pdf' });
    expect(bar).toHaveAttribute('aria-valuemin', '0');
    expect(bar).toHaveAttribute('aria-valuemax', '100');
    expect(item(dialog, 'nastepny.pdf')).toHaveTextContent('W kolejce');

    await user.click(within(item(dialog, 'wisi.pdf')).getByRole('button', { name: 'Anuluj wysyłanie pliku wisi.pdf' }));
    await waitFor(() => {
      expect(item(dialog, 'wisi.pdf')).toHaveTextContent('Anulowano');
    });
    await waitFor(() => {
      expect(item(dialog, 'nastepny.pdf')).toHaveTextContent('Przesłano');
    });
    expect(mockDb.all().some((document) => document.file.filename === 'wisi.pdf')).toBe(false);
    expect(within(dialog).getByRole('status')).toHaveTextContent('nastepny.pdf: przesłano.');
  });

  it('sends several files one after another, in the chosen order, one request at a time', async () => {
    let inFlight = 0;
    let peak = 0;
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && request.url.endsWith('/api/documents')) {
        inFlight += 1;
        peak = Math.max(peak, inFlight);
      }
    });
    server.events.on('response:mocked', ({ request }) => {
      if (request.method === 'POST' && request.url.endsWith('/api/documents')) inFlight -= 1;
    });
    mockDb.options.latency = 40;
    try {
      const { user, dialog, input } = await openDialog();
      await user.upload(input, [text('a1.pdf', '%PDF 1'), text('a2.pdf', '%PDF 2'), text('a3.pdf', '%PDF 3')]);
      await waitFor(() => {
        expect(item(dialog, 'a3.pdf')).toHaveTextContent('Przesłano');
      });
      expect(peak).toBe(1);
      const order = mockDb
        .all()
        .filter((document) => /^a\d\.pdf$/.test(document.file.filename))
        .sort((a, b) => a.receivedAt.localeCompare(b.receivedAt))
        .map((document) => document.file.filename);
      expect(order).toEqual(['a1.pdf', 'a2.pdf', 'a3.pdf']);
    } finally {
      mockDb.options.latency = 0;
      server.events.removeAllListeners();
    }
  });

  it('a second batch chosen after the first one finished is appended and sent', async () => {
    const { user, dialog, input } = await openDialog();
    await user.upload(input, text('b1.pdf', '%PDF b1'));
    await waitFor(() => {
      expect(item(dialog, 'b1.pdf')).toHaveTextContent('Przesłano');
    });
    await user.upload(input, text('b2.pdf', '%PDF b2'));
    await waitFor(() => {
      expect(item(dialog, 'b2.pdf')).toHaveTextContent('Przesłano');
    });
    expect(within(within(dialog).getByRole('list', { name: 'Przesyłane pliki' })).getAllByRole('listitem')).toHaveLength(2);
  });

  it('a 409 duplicate links the existing document, announces it, and is not an error', async () => {
    const { user, dialog, input } = await openDialog();
    // The same bytes as a fixture document would need its hash; upload the same file twice instead.
    await user.upload(input, text('oryginal.pdf', '%PDF identical'));
    await waitFor(() => {
      expect(item(dialog, 'oryginal.pdf')).toHaveTextContent('Przesłano');
    });
    await user.upload(input, text('kopia.pdf', '%PDF identical'));
    await waitFor(() => {
      expect(item(dialog, 'kopia.pdf')).toHaveTextContent('Ten plik jest już w systemie.');
    });
    const original = mockDb.all().find((document) => document.file.filename === 'oryginal.pdf');
    const link = within(item(dialog, 'kopia.pdf')).getByRole('link', { name: 'Otwórz istniejący dokument' });
    expect(link).toHaveAttribute('href', `/documents/${original?.id ?? ''}`);
    expect(within(dialog).getByRole('status')).toHaveTextContent('kopia.pdf: ten plik jest już w systemie.');
    expect(mockDb.all().filter((document) => document.file.filename === 'kopia.pdf')).toHaveLength(0);
    // Following the link goes to the document.
    await user.click(link);
    await waitFor(() => {
      expect(screen.queryByRole('dialog', { name: 'Prześlij dokumenty' })).not.toBeInTheDocument();
    });
  });

  it('a duplicate response without a document id still shows the message, without a dead link', async () => {
    server.use(
      http.post('*/api/documents', () => HttpResponse.json({ code: 'duplicate_document' }, { status: 409 }), { once: true }),
    );
    const { user, dialog, input } = await openDialog();
    await user.upload(input, text('dup.pdf', '%PDF dup'));
    await waitFor(() => {
      expect(item(dialog, 'dup.pdf')).toHaveTextContent('Ten plik jest już w systemie.');
    });
    expect(within(item(dialog, 'dup.pdf')).queryByRole('link')).not.toBeInTheDocument();
  });

  it('a network failure is reported for that file only', async () => {
    server.use(http.post('*/api/documents', () => HttpResponse.error(), { once: true }));
    const { user, dialog, input } = await openDialog();
    await user.upload(input, [text('siec.pdf', '%PDF net'), text('dalej.pdf', '%PDF go')]);
    await waitFor(() => {
      expect(item(dialog, 'dalej.pdf')).toHaveTextContent('Przesłano');
    });
    expect(item(dialog, 'siec.pdf')).not.toHaveTextContent('Przesłano');
    expect(item(dialog, 'siec.pdf')).toHaveTextContent(/połączen|sieci|Sprawdź/i);
  });

  it('works from the keyboard without drag and drop: the button opens the dialog, "Wybierz pliki" is focusable and the input is not a tab stop', async () => {
    renderApp('/');
    const user = userEvent.setup({ applyAccept: false });
    await screen.findByRole('link', { name: 'invoice-pdf-0002.pdf' });
    const opener = screen.getByRole('button', { name: 'Prześlij dokumenty' });
    opener.focus();
    await user.keyboard('{Enter}');
    const dialog = await screen.findByRole('dialog', { name: 'Prześlij dokumenty' });
    // Focus is inside the dialog.
    expect(dialog.contains(document.activeElement)).toBe(true);
    const choose = within(dialog).getByRole('button', { name: 'Wybierz pliki' });
    // The hidden input is out of the tab order and the accessibility tree.
    const input = within(dialog).getByTestId('upload-input');
    expect(input).toHaveAttribute('tabindex', '-1');
    expect(input).toHaveAttribute('aria-hidden', 'true');
    // Tabbing reaches the "choose" button.
    let reached = document.activeElement === choose;
    for (let step = 0; step < 6 && !reached; step++) {
      await user.tab();
      reached = document.activeElement === choose;
    }
    expect(reached).toBe(true);
    const click = vi.spyOn(input, 'click');
    await user.keyboard('{Enter}');
    expect(click).toHaveBeenCalledTimes(1);
    await user.keyboard(' ');
    expect(click).toHaveBeenCalledTimes(2);
    // Escape closes and returns focus to the opener.
    await user.keyboard('{Escape}');
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(opener).toHaveFocus();
  });

  it('the upload dialog states the supported types and the size limit', async () => {
    const { dialog } = await openDialog();
    expect(dialog).toHaveAccessibleDescription(/PDF, JPEG, PNG, XML z KSeF albo e-mail \(\.eml\), do 10 MB/);
  });

  it('a file dropped on the open dialog is added to it and does not reopen or move focus', async () => {
    const { dialog } = await openDialog();
    const focused = document.activeElement;
    const file = text('upuszczony-w-dialogu.pdf', '%PDF dropped');
    fireEvent.drop(window, { dataTransfer: { types: ['Files'], files: [file] } });
    await waitFor(() => {
      expect(item(dialog, 'upuszczony-w-dialogu.pdf')).toHaveTextContent('Przesłano');
    });
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
    expect(document.activeElement).toBe(focused);
  });

  it('a reviewer can upload; the file is theirs until it is classified', async () => {
    const { user, dialog, input } = await openDialog({ user: { user: ACCOUNTING_REVIEWER } });
    await user.upload(input, text('rev.pdf', '%PDF rev'));
    await waitFor(() => {
      expect(item(dialog, 'rev.pdf')).toHaveTextContent('Przesłano');
    });
    expect(mockDb.all().find((d) => d.file.filename === 'rev.pdf')?.uploadedBy?.id).toBe(ACCOUNTING_REVIEWER.id);
  });
});
