// "Export approved invoices" in the header of the statistics: the period shown, both
// formats, the file fetched and handed to the browser, an error as a notification (never
// a page of raw JSON); and the mock's export endpoints.
import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { apiFetch } from '../../api/http';
import { attachmentName, downloadInvoiceExport, REVOKE_AFTER_MS, skippedCount } from '../../api/exports';
import i18n from '../../lib/i18n';
import type { MockDb } from '../../mocks/db';
import { exportInvoices } from '../../mocks/exports';
import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, findToast, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';

const FIXTURE = '/stats?from=2026-10-25&to=2026-11-23';

let saved: { href: string; download: string }[] = [];
let blobs: Blob[] = [];
let revoke = vi.fn();

beforeEach(() => {
  saved = [];
  blobs = [];
  // jsdom has neither object URLs nor downloads: record what the panel hands over.
  URL.createObjectURL = vi.fn((blob: Blob) => {
    blobs.push(blob);
    return `blob:mock/${String(blobs.length)}`;
  });
  revoke = vi.fn();
  URL.revokeObjectURL = revoke;
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    saved.push({ href: this.href, download: this.download });
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('export of approved invoices', () => {
  it('sits in the page header as one button with both formats for the period shown', async () => {
    const { user } = renderApp(FIXTURE);
    const heading = await findPageHeading('Statystyki');
    const header = heading.closest('header') ?? heading.parentElement?.parentElement;
    const button = screen.getByRole('button', { name: 'Eksportuj zatwierdzone faktury' });
    expect(header).toContainElement(button);
    // No raw links to the API any more.
    expect(screen.queryByRole('link', { name: /CSV|XML/ })).not.toBeInTheDocument();

    await user.click(button);
    const menu = await screen.findByRole('menu');
    expect(within(menu).getByText('Faktury przyjęte 25 paź 2026 – 23 lis 2026')).toBeInTheDocument();
    expect(within(menu).getAllByRole('menuitem').map((item) => item.textContent)).toEqual([
      'CSVDo arkusza kalkulacyjnego',
      'XMLDo systemu księgowego',
    ]);
    // Not modal: the page is not hidden from assistive technology behind the open menu
    // (axe: aria-hidden-focus).
    expect(document.getElementById('root') ?? document.body.firstElementChild).not.toHaveAttribute('aria-hidden');
    expect(document.querySelector('[aria-hidden="true"] a, [aria-hidden="true"] button:not([tabindex="-1"])')).toBeNull();
  });

  it('downloads the CSV of the period as a file named by the server', async () => {
    const requested: string[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.url.includes('/api/exports/')) requested.push(request.url);
    });
    const { user } = renderApp(FIXTURE);
    await findPageHeading('Statystyki');
    await user.click(screen.getByRole('button', { name: 'Eksportuj zatwierdzone faktury' }));
    await user.click(await screen.findByRole('menuitem', { name: /CSV/ }));

    await waitFor(() => {
      expect(saved).toEqual([{ href: 'blob:mock/1', download: 'invoices-2026-10-25-2026-11-23.csv' }]);
    });
    expect(new URL(requested[0] ?? '').search).toBe('?from=2026-10-25&to=2026-11-23');
    expect(await blobs[0]?.text()).toMatch(/^document_id,received_date,number,/);
    server.events.removeAllListeners('request:start');
  });

  it('reports a failure in a notification and leaves the page as it is', async () => {
    server.use(http.get('*/api/exports/invoices.xml', () => HttpResponse.json({ code: 'invalid_date_range' }, { status: 422 })));
    const { user, router } = renderApp(FIXTURE);
    await findPageHeading('Statystyki');
    await user.click(screen.getByRole('button', { name: 'Eksportuj zatwierdzone faktury' }));
    await user.click(await screen.findByRole('menuitem', { name: /XML/ }));

    expect(await findToast('Nie udało się pobrać eksportu')).toBeInTheDocument();
    expect(screen.getAllByText(/Nieprawidłowy zakres dat/)[0]).toBeInTheDocument();
    expect(saved).toEqual([]);
    expect(router.state.location.pathname).toBe('/stats');
  });

  it('is offered to the accounting reviewer too', async () => {
    renderApp(FIXTURE, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('Statystyki');
    expect(screen.getByRole('button', { name: 'Eksportuj zatwierdzone faktury' })).toBeInTheDocument();
  });

  it('reads the file name of Content-Disposition', () => {
    expect(attachmentName('attachment; filename="invoices-2026-11-01-2026-11-30.xml"')).toBe('invoices-2026-11-01-2026-11-30.xml');
    expect(attachmentName(null)).toBeNull();
    // A literal "%" that is not an escape: the name as written, not an exception.
    expect(attachmentName('attachment; filename="raport-100%.csv"')).toBe('raport-100%.csv');
  });

  it('keeps the download URL valid for a moment after the click, then revokes it', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout'] });
    try {
      mockDb.signInAs(ADMIN);
      await downloadInvoiceExport('csv', { from: '2026-11-01', to: '2026-11-30' });
      expect(revoke).not.toHaveBeenCalled();
      vi.advanceTimersByTime(REVOKE_AFTER_MS - 1);
      expect(revoke).not.toHaveBeenCalled();
      vi.advanceTimersByTime(1);
      expect(revoke).toHaveBeenCalledWith('blob:mock/1');
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('the mock export endpoints', () => {
  it('list the approved and exported invoices received in the range, oldest first', async () => {
    mockDb.signInAs(ADMIN);
    const response = await apiFetch('/api/exports/invoices.csv?from=2026-11-01&to=2026-11-30');
    expect(response.headers.get('Content-Disposition')).toBe('attachment; filename="invoices-2026-11-01-2026-11-30.csv"');
    const lines = (await response.text()).trimEnd().split('\r\n');
    expect(lines[0]?.split(',')[0]).toBe('document_id');
    const approved = mockDb
      .all()
      .filter((document) => document.docType === 'invoice' && (document.status === 'APPROVED' || document.status === 'EXPORTED'));
    expect(lines).toHaveLength(approved.length + 1);

    const xml = await (await apiFetch('/api/exports/invoices.xml?from=2026-11-01&to=2026-11-30')).text();
    expect(xml).toContain('<invoices xmlns="urn:digital-mailroom:export:invoices:1" from="2026-11-01" to="2026-11-30">');
    expect(xml.match(/<invoice /g)).toHaveLength(approved.length);
  });

  it('refuse a backwards or too long range, and anyone outside accounting', async () => {
    mockDb.signInAs(ADMIN);
    await expect(apiFetch('/api/exports/invoices.csv?from=2026-11-30&to=2026-11-01')).rejects.toMatchObject({ status: 422, code: 'invalid_date_range' });
    await expect(apiFetch('/api/exports/invoices.csv?from=2025-01-01&to=2026-11-01')).rejects.toMatchObject({ code: 'invalid_date_range' });
    // A reviewer of another department (not among the mock users): 403 forbidden.
    const otherReviewer = { requireUser: () => ({ ...ACCOUNTING_REVIEWER, department: 'trainee_office' as const }) } as unknown as MockDb;
    expect(() => exportInvoices(otherReviewer, new Request('http://x/api/exports/invoices.csv?from=2026-11-01&to=2026-11-30'), 'csv'))
      .toThrow(expect.objectContaining({ status: 403 }) as Error);
    mockDb.signInAs(null);
    await expect(apiFetch('/api/exports/invoices.csv?from=2026-11-01&to=2026-11-30', {}, false)).rejects.toMatchObject({ status: 401 });
  });
});

describe('invoices left out of an export (X-Export-Skipped)', () => {
  it('says how many after the download, calmly, and nothing when the file is complete', async () => {
    // An approved invoice with a repeated line position: the XML schema refuses it.
    const approved = mockDb.all().find((document) => document.status === 'APPROVED' && document.final && 'number' in document.final);
    if (!approved?.final || !('number' in approved.final)) throw new Error('no approved invoice');
    const [first] = approved.final.lines;
    if (!first) throw new Error('no line');
    approved.final.lines = [{ ...first, position: 1 }, { ...first, position: 1 }];

    const { user } = renderApp(FIXTURE);
    await findPageHeading('Statystyki');
    await user.click(screen.getByRole('button', { name: 'Eksportuj zatwierdzone faktury' }));
    await user.click(await screen.findByRole('menuitem', { name: /XML/ }));
    expect(await findToast('Pominięto 1 fakturę, której nie da się zapisać w pliku XML. Sprawdź ją w skrzynce.')).toBeInTheDocument();
    expect(saved).toHaveLength(1);

    // The CSV holds it: no notice.
    await user.click(screen.getByRole('button', { name: 'Eksportuj zatwierdzone faktury' }));
    await user.click(await screen.findByRole('menuitem', { name: /CSV/ }));
    await waitFor(() => {
      expect(saved).toHaveLength(2);
    });
    expect(screen.getAllByText(/^Pominięto/, { selector: 'div' })).toHaveLength(1);
  });

  it('reads the header as a count (absent or malformed is 0)', () => {
    expect(skippedCount('2')).toBe(2);
    expect(skippedCount(' 0 ')).toBe(0);
    expect(skippedCount(null)).toBe(0);
    expect(skippedCount('two')).toBe(0);
    expect(skippedCount('-1')).toBe(0);
  });

  it('the plural forms read naturally in Polish', () => {
    const t = i18n.getFixedT('pl', 'stats');
    expect(t('export.skipped', { count: 3, format: 'XML' })).toBe('Pominięto 3 faktury, których nie da się zapisać w pliku XML. Sprawdź je w skrzynce.');
    expect(t('export.skipped', { count: 5, format: 'CSV' })).toBe('Pominięto 5 faktur, których nie da się zapisać w pliku CSV. Sprawdź je w skrzynce.');
  });
});
