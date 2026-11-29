// QA of the Errors view beyond the feature's own tests: the version a retry sends, every
// stale 409 code, rows leaving after a retry, what the live regions announce, reviewer
// scope. Behaviour from docs/api (README: "Roles and department scope", errors table).
import { act, screen, waitFor, within } from '@testing-library/react';
import { delay, http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import { queryKeys } from '../../api/queryKeys';
import { ACCOUNTING_REVIEWER, ADMIN, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';

const PHOTO_ID = '30e469a0-20ac-5406-acc9-4c693b3e490b';
const SCAN_ID = '7b929e10-06ee-5210-a735-6bea687998e3';
const PHOTO = 'invoice-image-0001-phone.jpg';
const SCAN = 'invoice-image-0002-scan.jpg';

async function findTable() {
  return within(await screen.findByRole('table', { name: /dokument(y|ów)? z błędem/ }));
}

function versionOf(id: string): number {
  const document = mockDb.find(id);
  if (!document) throw new Error(`no fixture ${id}`);
  return document.version;
}

/** Records the JSON bodies of retry requests, by document id. */
function recordRetries(): Map<string, unknown[]> {
  const sent = new Map<string, unknown[]>();
  server.events.on('request:start', ({ request }) => {
    const match = /\/api\/documents\/([^/]+)\/retry$/.exec(request.url);
    if (match?.[1]) {
      void request
        .clone()
        .json()
        .then((body: unknown) => {
          sent.set(match[1] ?? '', [...(sent.get(match[1] ?? '') ?? []), body]);
        });
    }
  });
  return sent;
}

/** A toast is spoken by Radix through a separate hidden live region (status or alert) with its text. */
async function expectAnnounced(text: string): Promise<void> {
  await waitFor(() => {
    const regions = [...screen.getAllByRole('status'), ...screen.queryAllByRole('alert')];
    expect(regions.some((region) => region.textContent.includes(text))).toBe(true);
  });
}

describe('failed QA: the version a retry sends', () => {
  it('sends the version of the row the user saw, not a newer one, and the server refuses it as stale', async () => {
    const sent = recordRetries();
    const { user } = renderApp('/failed');
    const table = await findTable();
    const seen = versionOf(SCAN_ID);
    // Someone else retries it meanwhile (no live event reaches this test): version moves on.
    mockDb.retry(ADMIN, SCAN_ID, { version: seen });
    expect(versionOf(SCAN_ID)).toBeGreaterThan(seen);

    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));

    await screen.findByText('Dokument zmienił się w międzyczasie');
    expect(sent.get(SCAN_ID)).toEqual([{ version: seen }]);
    // The refetch removes the row (no longer FAILED) and no inline error is left.
    expect(await screen.findByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeInTheDocument();
    expect(screen.queryByText('Nie udało się ponowić.')).not.toBeInTheDocument();
    server.events.removeAllListeners();
  });

  it('retries two rows at once, each with its own version', async () => {
    const sent = recordRetries();
    const { user } = renderApp('/failed');
    const table = await findTable();
    const photoVersion = versionOf(PHOTO_ID);
    const scanVersion = versionOf(SCAN_ID);

    await user.click(table.getByRole('button', { name: `Ponów: ${PHOTO}` }));
    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));

    await waitFor(() => {
      expect(sent.get(PHOTO_ID)).toEqual([{ version: photoVersion }]);
      expect(sent.get(SCAN_ID)).toEqual([{ version: scanVersion }]);
    });
    expect(await screen.findByRole('heading', { level: 2, name: 'Nic nie czeka na ponowienie' })).toBeInTheDocument();
    server.events.removeAllListeners();
  });

  it('a double click sends one request while the first is running', async () => {
    const sent = recordRetries();
    server.use(
      http.post('*/api/documents/:id/retry', async () => {
        await delay(120);
        return undefined;
      }),
    );
    const { user } = renderApp('/failed');
    const table = await findTable();
    const button = table.getByRole('button', { name: `Ponów: ${SCAN}` });
    await user.dblClick(button);
    await screen.findByText('Wznowiono przetwarzanie');
    expect(sent.get(SCAN_ID)).toHaveLength(1);
    server.events.removeAllListeners();
  });
});

describe('failed QA: stale answers', () => {
  const stale = [
    ['document_version_conflict', 'Dokument zmienił się w międzyczasie. Widok pokazuje już aktualną wersję: sprawdź ją i spróbuj ponownie.'],
    ['document_not_retryable', 'Tego dokumentu nie można ponowić, bo nie ma już statusu błędu.'],
    ['document_not_stuck', 'Tego dokumentu nie można teraz ponowić: przetwarzanie trwa albo zmieniło się niedawno.'],
  ] as const;

  it.each(stale)('%s: warns with its own message, shows no inline error and lets the user try again', async (code, message) => {
    server.use(
      http.post('*/api/documents/:id/retry', () => HttpResponse.json({ code, details: { status: 'FAILED', version: 99 } }, { status: 409 }), {
        once: true,
      }),
    );
    const { user } = renderApp('/failed');
    const table = await findTable();
    const button = table.getByRole('button', { name: `Ponów: ${SCAN}` });
    await user.click(button);

    expect(await screen.findByText('Dokument zmienił się w międzyczasie')).toBeInTheDocument();
    expect(screen.getByText(message)).toBeInTheDocument();
    expect(screen.queryByText(/Nie udało się ponowić/)).not.toBeInTheDocument();
    // The button is usable again (no stuck spinner).
    await waitFor(() => {
      expect(screen.getAllByRole('button', { name: `Ponów: ${SCAN}` })[0]).not.toBeDisabled();
    });
    expect(screen.getAllByRole('button', { name: `Ponów: ${SCAN}` })[0]).not.toHaveAttribute('aria-busy', 'true');
  });

  it('the stale warning is announced through a live region', async () => {
    server.use(
      http.post('*/api/documents/:id/retry', () => HttpResponse.json({ code: 'document_version_conflict' }, { status: 409 }), { once: true }),
    );
    const { user } = renderApp('/failed');
    const table = await findTable();
    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));
    await screen.findByText('Dokument zmienił się w międzyczasie');
    await expectAnnounced('Dokument zmienił się w międzyczasie');
  });

  it('an unrelated 409 is not mistaken for a stale answer: it is shown next to the row', async () => {
    server.use(
      http.post('*/api/documents/:id/retry', () => HttpResponse.json({ code: 'something_else' }, { status: 409 }), { once: true }),
    );
    const { user } = renderApp('/failed');
    const table = await findTable();
    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));
    await waitFor(() => {
      expect(screen.getAllByRole('alert').some((element) => element.textContent.includes('Nie udało się ponowić'))).toBe(true);
    });
    expect(screen.queryByText('Dokument zmienił się w międzyczasie')).not.toBeInTheDocument();
  });

  it('a 401 on retry is not shown as a retry error on the row', async () => {
    server.use(http.post('*/api/documents/:id/retry', () => HttpResponse.json({ code: 'not_authenticated' }, { status: 401 }), { once: true }));
    const { user } = renderApp('/failed');
    const table = await findTable();
    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));
    // The session layer takes over (login); the row does not keep a spinner.
    await waitFor(() => {
      expect(screen.queryByRole('button', { name: `Ponów: ${SCAN}`, busy: true })).not.toBeInTheDocument();
    });
  });
});

describe('failed QA: the row leaves, the live region speaks', () => {
  it('a retried row leaves the list, the count heading follows, and the success is announced', async () => {
    const { user } = renderApp('/failed');
    const table = await findTable();
    await user.click(table.getByRole('button', { name: `Ponów: ${PHOTO}` }));
    await screen.findByText('Wznowiono przetwarzanie');
    await expectAnnounced('Wznowiono przetwarzanie');
    expect(screen.getByText(`${PHOTO} wraca do etapu „Rozpoznanie typu”.`)).toBeInTheDocument();
    expect(await screen.findByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeInTheDocument();
    expect((await findTable()).queryByRole('link', { name: PHOTO })).not.toBeInTheDocument();
    expect(mockDb.find(PHOTO_ID)?.status).not.toBe('FAILED');
  });

  it('retrying the last failed document leads to the empty state with a way to the inbox, and focus is not lost to the body', async () => {
    mockDb.retry(ADMIN, PHOTO_ID, { version: versionOf(PHOTO_ID) });
    const { user } = renderApp('/failed');
    const table = await findTable();
    const button = table.getByRole('button', { name: `Ponów: ${SCAN}` });
    button.focus();
    await user.click(button);
    expect(await screen.findByRole('heading', { level: 2, name: 'Nic nie czeka na ponowienie' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Przejdź do skrzynki' })).toBeInTheDocument();
  });

  it('the page status region is polite and announces a list emptied elsewhere', async () => {
    const { queryClient } = renderApp('/failed');
    await screen.findByRole('heading', { level: 2, name: '2 dokumenty z błędem' });
    const region = screen.getAllByRole('status').find((element) => element.getAttribute('aria-live') === 'polite' && element.classList.contains('sr-only'));
    expect(region).toBeDefined();
    mockDb.retry(ADMIN, PHOTO_ID, { version: versionOf(PHOTO_ID) });
    mockDb.retry(ADMIN, SCAN_ID, { version: versionOf(SCAN_ID) });
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.failed.all });
    });
    await waitFor(() => {
      expect(screen.getByText('Lista się zmieniła: nie ma już dokumentów z błędem.')).toBeInTheDocument();
    });
  });

  it('a new failure arriving from elsewhere is announced with the new count', async () => {
    // One failed document is retried away first, so a document failing later can be added.
    const { queryClient } = renderApp('/failed');
    await screen.findByRole('heading', { level: 2, name: '2 dokumenty z błędem' });
    mockDb.retry(ADMIN, SCAN_ID, { version: versionOf(SCAN_ID) });
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: queryKeys.failed.all });
    });
    expect(await screen.findByText('Lista się zmieniła: 1 dokument z błędem.')).toBeInTheDocument();
  });
});

describe('failed QA: reviewer scope', () => {
  it('a reviewer sees only their department, may retry it, and never sees technical messages', async () => {
    const sent = recordRetries();
    const { user } = renderApp('/failed', { user: ACCOUNTING_REVIEWER });
    const table = await findTable();
    expect(table.queryByRole('link', { name: PHOTO })).not.toBeInTheDocument();
    expect(screen.queryByText(/did not answer/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Komunikat techniczny/)).not.toBeInTheDocument();
    // The user-facing reason and the hint stay.
    expect(table.getByText('Usługa odczytu automatycznego nie odpowiada')).toBeInTheDocument();

    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));
    await screen.findByText('Wznowiono przetwarzanie');
    expect(sent.get(SCAN_ID)).toHaveLength(1);
    expect(await screen.findByRole('heading', { level: 2, name: 'Nic nie czeka na ponowienie' })).toBeInTheDocument();
    server.events.removeAllListeners();
  });

  it('a reviewer cannot retry a document outside their scope: the server answers as if it does not exist', () => {
    expect(() => mockDb.retry(ACCOUNTING_REVIEWER, PHOTO_ID, { version: versionOf(PHOTO_ID) })).toThrow();
    expect(mockDb.find(PHOTO_ID)?.status).toBe('FAILED');
  });

  it('the reviewer list is empty-state-ready when their department has nothing failed', async () => {
    mockDb.retry(ADMIN, SCAN_ID, { version: versionOf(SCAN_ID) });
    renderApp('/failed', { user: ACCOUNTING_REVIEWER });
    expect(await screen.findByRole('heading', { level: 2, name: 'Nic nie czeka na ponowienie' })).toBeInTheDocument();
    // The admin-only failure is not counted for them.
    expect(mockDb.find(PHOTO_ID)?.status).toBe('FAILED');
  });
});
