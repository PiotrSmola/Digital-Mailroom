import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { describe, expect, it } from 'vitest';

import { STAGE_ERROR_CODES } from '../../api/enums';
import { queryKeys } from '../../api/queryKeys';
import i18n, { LANGUAGES } from '../../lib/i18n';
import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';

// Fixtures: 08 (photo, failed in classify, no department: admins only) and 09 (scan,
// failed in extract, accounting). docs/api/fixtures/README.md.
const PHOTO_ID = '30e469a0-20ac-5406-acc9-4c693b3e490b';
const SCAN_ID = '7b929e10-06ee-5210-a735-6bea687998e3';
const PHOTO = 'invoice-image-0001-phone.jpg';
const SCAN = 'invoice-image-0002-scan.jpg';

/** jsdom applies no CSS, so the table (>= 768 px) and the cards are both present: use the table. */
async function findTable() {
  return within(await screen.findByRole('table', { name: /dokument(y|ów)? z błędem/ }));
}

function retryDirectly(id: string): void {
  const document = mockDb.find(id);
  if (!document) throw new Error(`no fixture ${id}`);
  mockDb.retry(ADMIN, id, { version: document.version });
}

describe('FailedPage', () => {
  it('lists failed documents with the stage, the reason, the attempts and the technical message for admins', async () => {
    renderApp('/failed', { user: ADMIN });

    await findPageHeading('Błędy');
    expect(await screen.findByRole('heading', { level: 2, name: '2 dokumenty z błędem' })).toBeInTheDocument();
    const table = await findTable();
    const rows = table.getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);

    // Most recent failure first: the photo (22 Nov) before the scan (21 Nov).
    const [photo, scan] = rows.map((row) => within(row));
    expect(photo?.getByRole('link', { name: PHOTO })).toHaveAttribute('href', `/documents/${PHOTO_ID}`);
    expect(photo?.getByText('Typ jeszcze nierozpoznany')).toBeInTheDocument();
    expect(photo?.getByText('Rozpoznanie typu')).toBeInTheDocument();
    expect(scan?.getByText('Faktura · Księgowość')).toBeInTheDocument();
    expect(scan?.getByText('Odczyt danych')).toBeInTheDocument();
    expect(scan?.getByText('Usługa odczytu automatycznego nie odpowiada')).toBeInTheDocument();
    expect(scan?.getByText('Ponów, gdy usługa znów działa.')).toBeInTheDocument();
    expect(scan?.getByText(/extract: model server .* did not answer/)).toHaveAttribute('lang', 'en');
    expect(scan?.getByText('4 próby')).toBeInTheDocument();
    expect(scan?.getByText('21 lis 2026, 12:18')).toHaveAttribute('datetime', '2026-11-21T11:18:21.005Z');
    expect(scan?.getByRole('button', { name: `Ponów: ${SCAN}` })).toBeInTheDocument();
  });

  it('shows a reviewer their department only, without the technical message', async () => {
    renderApp('/failed', { user: ACCOUNTING_REVIEWER });

    expect(await screen.findByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeInTheDocument();
    const table = await findTable();
    expect(table.getByRole('link', { name: SCAN })).toBeInTheDocument();
    expect(table.queryByRole('link', { name: PHOTO })).not.toBeInTheDocument();
    expect(screen.queryByText(/Komunikat techniczny/)).not.toBeInTheDocument();
  });

  it('retries with the version the user saw and removes the row once it left FAILED', async () => {
    let sent: unknown;
    server.events.on('request:start', ({ request }) => {
      if (request.url.endsWith(`/api/documents/${SCAN_ID}/retry`)) {
        void request.clone().json().then((body: unknown) => {
          sent = body;
        });
      }
    });
    const { user } = renderApp('/failed', { user: ADMIN });
    const table = await findTable();
    const button = table.getByRole('button', { name: `Ponów: ${SCAN}` });
    button.focus();

    await user.click(button);

    expect(await screen.findByText('Wznowiono przetwarzanie')).toBeInTheDocument();
    expect(screen.getByText(`${SCAN} wraca do etapu „Odczyt danych”.`)).toBeInTheDocument();
    expect(sent).toEqual({ version: 7 });
    expect(mockDb.find(SCAN_ID)?.status).toBe('CLASSIFIED');
    const heading = await screen.findByRole('heading', { level: 2, name: '1 dokument z błędem' });
    expect((await findTable()).queryByRole('link', { name: SCAN })).not.toBeInTheDocument();
    // The focused button went away with its row: the focus stays in the list.
    await waitFor(() => {
      expect(heading).toHaveFocus();
    });
    // The user's own retry is not announced a second time as a list change.
    expect(screen.queryByText(/Lista się zmieniła/)).not.toBeInTheDocument();
  });

  it('refreshes and warns when the document changed meanwhile (version conflict)', async () => {
    server.use(
      http.post(
        '*/api/documents/:id/retry',
        () => HttpResponse.json({ code: 'document_version_conflict', details: { status: 'FAILED', version: 8 } }, { status: 409 }),
        { once: true },
      ),
    );
    const { user } = renderApp('/failed', { user: ADMIN });
    const table = await findTable();

    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));

    expect(await screen.findByText('Dokument zmienił się w międzyczasie')).toBeInTheDocument();
    // Handled by the notification: no inline error next to the button.
    expect(screen.queryByText('Nie udało się ponowić.')).not.toBeInTheDocument();
  });

  it('treats "not stuck" as a stale answer: someone else already restarted the document', async () => {
    // Retried elsewhere a moment ago: CLASSIFIED and fresh, so a second retry is refused.
    server.use(
      http.post(
        '*/api/documents/:id/retry',
        () => {
          retryDirectly(SCAN_ID);
          return HttpResponse.json({ code: 'document_not_stuck', details: { status: 'CLASSIFIED' } }, { status: 409 });
        },
        { once: true },
      ),
    );
    const { user } = renderApp('/failed', { user: ADMIN });
    const table = await findTable();

    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));

    expect(await screen.findByText('Dokument zmienił się w międzyczasie')).toBeInTheDocument();
    expect(screen.getByText('Tego dokumentu nie można teraz ponowić: przetwarzanie trwa albo zmieniło się niedawno.')).toBeInTheDocument();
    // No inline error; the refetched list no longer has the row.
    expect(screen.queryByText(/Nie udało się ponowić/)).not.toBeInTheDocument();
    expect(await screen.findByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeInTheDocument();
    expect((await findTable()).queryByRole('link', { name: SCAN })).not.toBeInTheDocument();
  });

  it('shows other failures next to the button and keeps the row', async () => {
    server.use(
      http.post('*/api/documents/:id/retry', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 }), { once: true }),
    );
    const { user } = renderApp('/failed', { user: ADMIN });
    const table = await findTable();

    await user.click(table.getByRole('button', { name: `Ponów: ${SCAN}` }));

    const alert = (await screen.findAllByRole('alert')).find((element) => element.textContent.includes('Nie udało się ponowić'));
    expect(alert).toBeDefined();
    expect(table.getByRole('link', { name: SCAN })).toBeInTheDocument();
    expect(mockDb.find(SCAN_ID)?.status).toBe('FAILED');
  });

  it('announces changes made elsewhere politely', async () => {
    const { queryClient } = renderApp('/failed', { user: ADMIN });
    await screen.findByRole('heading', { level: 2, name: '2 dokumenty z błędem' });

    // Someone else retries a document; the live layer invalidates the list.
    retryDirectly(PHOTO_ID);
    await queryClient.invalidateQueries({ queryKey: queryKeys.failed.all });

    expect(await screen.findByRole('heading', { level: 2, name: '1 dokument z błędem' })).toBeInTheDocument();
    expect(screen.getByText('Lista się zmieniła: 1 dokument z błędem.')).toBeInTheDocument();
  });

  it('says so when nothing failed', async () => {
    retryDirectly(PHOTO_ID);
    retryDirectly(SCAN_ID);
    renderApp('/failed', { user: ADMIN });

    expect(await screen.findByRole('heading', { level: 2, name: 'Nic nie czeka na ponowienie' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Przejdź do skrzynki' })).toHaveAttribute('href', '/');
  });

  it('shows the error state with a way to try again', async () => {
    server.use(http.post('*/graphql', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 })));
    const { user } = renderApp('/failed', { user: ADMIN });

    expect(await screen.findByRole('heading', { level: 2, name: 'Nie udało się wczytać danych' })).toBeInTheDocument();
    server.resetHandlers();
    await user.click(screen.getByRole('button', { name: 'Spróbuj ponownie' }));

    expect(await screen.findByRole('heading', { level: 2, name: '2 dokumenty z błędem' })).toBeInTheDocument();
  });
});

describe('next-step hints of the Errors view', () => {
  it.each(LANGUAGES)('every stage error code has a hint that is not its label (%s)', (language) => {
    const t = i18n.getFixedT(language, 'failed');
    const label = i18n.getFixedT(language, 'contract');
    const repeated = STAGE_ERROR_CODES.filter(
      (code) => !i18n.exists(`hints.${code}`, { ns: 'failed', lng: language, fallbackLng: false }) || t(`hints.${code}`) === label(`enums.StageErrorCode.${code}`),
    );
    expect(repeated).toEqual([]);
  });

  it('tells what to do after a refused or failed delivery', () => {
    const t = i18n.getFixedT('pl', 'failed');
    expect(t('hints.webhook_timeout')).toBe('Ponów za chwilę; jeśli się powtarza, sprawdź system księgowy.');
    // Correcting is offered only when the receiver refused the data (HTTP 422): conditional.
    expect(t('hints.webhook_rejected')).toMatch(/^Jeśli przy dokumencie jest „Popraw i zatwierdź”/);
  });

  it.each(LANGUAGES)('suggests only what the view offers, and no server settings (%s)', (language) => {
    const t = i18n.getFixedT(language, 'failed');
    const hints = STAGE_ERROR_CODES.map((code) => t(`hints.${code}`));
    // Reviewers read these too: no configuration names.
    expect(hints.filter((hint) => /WEBHOOK_URL|LLM_PROVIDER|\.env/.test(hint))).toEqual([]);
    // A FAILED document cannot be reclassified, and invalid export data cannot be corrected.
    expect(t('hints.no_exporter_for_type')).not.toMatch(/zmień jego typ|change its type/i);
    expect(t('hints.export_invalid_data')).not.toMatch(/Popraw|Correct/);
  });
});
