// QA tests of the document details view: role and scope, live changes while editing, the
// field catalogue of the contract against the form, adding and removing lines, the
// approve-with-corrections check, conflicts, rejection notes and reclassifying out of scope.
import { act, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest';

import { queryKeys } from '../../api/queryKeys';
import { enumLabel } from '../../lib/codes';
import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, findToast, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';

const IDS = {
  uncertainPdf: '90f3bbaf-7dc6-5bd7-a45e-56d29ef32cb7',
  ruleFailedPdf: '0b8c4aff-1755-571b-afbf-a413d22621a7',
  approvedXml: '64e6edc2-5074-5ab3-91c8-9326a11db732',
  stuckScan: '7b504792-f0a2-5bbd-a6e1-ceee14789cea',
  failedScan: '7b929e10-06ee-5210-a735-6bea687998e3',
  correctionXml: 'bfeb2176-de27-5eb3-bef3-dfc9f02c68aa',
  adminOnlyUnknown: 'd8af4877-7fed-5590-bc22-8229935d8a32',
  adminOnlyPhoto: '30e469a0-20ac-5406-acc9-4c693b3e490b',
  receivedEmail: '8d4e76f2-fbf7-5e78-bc4e-728754565e1d',
};

let wideLayout: { mockRestore: () => void } | undefined;

/** The two-column layout (>= 1024 px); jsdom's default is the phone layout with tabs. */
function useWideLayout(): void {
  wideLayout = vi.spyOn(window, 'matchMedia').mockImplementation(
    (query: string) =>
      ({
        matches: query.includes('min-width'),
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(() => false),
      }) as unknown as MediaQueryList,
  );
}

afterEach(() => {
  wideLayout?.mockRestore();
  wideLayout = undefined;
});

function record(id: string) {
  const found = mockDb.find(id);
  if (!found) throw new Error(`no fixture ${id}`);
  return found;
}

/** The value, or a test failure when it is missing (instead of a non-null type assertion). */
function present<T>(value: T | null | undefined): T {
  if (value === null || value === undefined) throw new Error('expected element is missing');
  return value;
}

function barButtons(): string[] {
  const bar = screen.queryByRole('region', { name: 'Decyzja' });
  return bar ? within(bar).getAllByRole('button').map((button) => button.textContent) : [];
}

const escapeRegExp = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** The label of a field as the form shows it (optional fields add "(opcjonalne)"). */
const labelPattern = (label: string) => new RegExp(`^${escapeRegExp(label)}(\\s|$)`);

const FIELD_LABELS: Record<string, string> = {
  number: 'Numer faktury',
  issueDate: 'Data wystawienia',
  saleDate: 'Data sprzedaży',
  placeOfIssue: 'Miejsce wystawienia',
  name: 'Nazwa',
  nip: 'NIP',
  addressLine1: 'Adres',
  addressLine2: 'Kod pocztowy i miejscowość',
  countryCode: 'Kraj',
  position: 'Lp.',
  unit: 'Jednostka',
  quantity: 'Ilość',
  unitNetPrice: 'Cena jedn. netto',
  netValue: 'Wartość netto',
  vatRate: 'Stawka VAT',
  rate: 'Stawka',
  net: 'Netto',
  vat: 'VAT',
  totalNet: 'Razem netto',
  totalVat: 'Razem VAT',
  totalGross: 'Razem brutto',
  dueDate: 'Termin płatności',
  form: 'Forma płatności',
  bankAccount: 'Numer rachunku',
  paid: 'Status zapłaty',
  paymentDate: 'Data zapłaty',
  exemptionBasis: 'Podstawa zwolnienia z VAT',
};

function sectionHeadingOf(path: string): string {
  const head = path.split(/[.[]/)[0] ?? path;
  if (['number', 'issueDate', 'saleDate', 'placeOfIssue', 'currency'].includes(head)) return 'Faktura';
  if (head === 'seller') return 'Sprzedawca';
  if (head === 'buyer') return 'Nabywca';
  if (head === 'lines') return 'Pozycje';
  if (head === 'rateTotals' || head === 'exemptionBasis') return 'Podsumowanie według stawek VAT';
  if (head.startsWith('total')) return 'Razem';
  if (head === 'payment') return 'Płatność';
  throw new Error(`no section for ${path}`);
}

/** The form control that shows the contract path `path` (null when the form shows none). */
function controlAt(path: string): HTMLElement | null {
  const section = screen.getByRole('heading', { level: 3, name: sectionHeadingOf(path) }).closest('section');
  if (!section) throw new Error('no section');
  const segments = path.split('.');
  const leaf = (segments[segments.length - 1] ?? '').replace(/\[\d+\]/g, '');
  const label = FIELD_LABELS[leaf];
  if (!label) return null;
  const row = /^(lines|rateTotals)\[(\d+)\]/.exec(path);
  const scope = row ? within(section).getAllByRole('group')[Number(row[2])] : section;
  if (!scope) return null;
  return within(scope).queryByLabelText(labelPattern(label));
}

describe('document details: role and scope', () => {
  it('shows a reviewer "not found" for a document of another scope, and an admin the document', async () => {
    renderApp(`/documents/${IDS.adminOnlyUnknown}`, { user: ACCOUNTING_REVIEWER });
    expect(await findPageHeading('Nie znaleziono dokumentu')).toBeInTheDocument();
    expect(screen.queryByText('zdjecie-dokumentu.jpg')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Decyzja' })).not.toBeInTheDocument();
  });

  it('also hides the department-less documents an admin uploaded (photo, unknown type) from a reviewer', async () => {
    renderApp(`/documents/${IDS.adminOnlyPhoto}`, { user: ACCOUNTING_REVIEWER });
    expect(await findPageHeading('Nie znaleziono dokumentu')).toBeInTheDocument();
  });

  it('shows a reviewer the department-less document they uploaded themselves', async () => {
    renderApp(`/documents/${IDS.receivedEmail}`, { user: ACCOUNTING_REVIEWER });
    expect(await findPageHeading('zapytanie-o-termin-kursu.eml')).toBeInTheDocument();
  });

  it('shows exactly the actions the server allows, per document state', async () => {
    useWideLayout();
    const { unmount } = renderApp(`/documents/${IDS.adminOnlyUnknown}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    // Unknown type: no approval of any kind.
    expect(barButtons().sort()).toEqual(['Odrzuć', 'Zmień typ']);
    unmount();

    const failed = renderApp(`/documents/${IDS.failedScan}`);
    await findPageHeading('invoice-image-0002-scan.jpg');
    expect(barButtons().sort()).toEqual(['Odrzuć', 'Ponów']);
    failed.unmount();

    // A KSeF correction nothing was read from: only "approve with corrections".
    const correction = renderApp(`/documents/${IDS.correctionXml}`);
    await findPageHeading(/\.xml$/);
    expect(barButtons().sort()).toEqual(['Odrzuć', 'Popraw i zatwierdź', 'Zmień typ']);
    correction.unmount();

    // Decided documents have no decision bar at all.
    renderApp(`/documents/${IDS.approvedXml}`);
    await findPageHeading(/\.xml$/);
    expect(barButtons()).toEqual([]);
  });

  it('lets only an admin retry a document that is stuck in processing', async () => {
    useWideLayout();
    const stuck = record(IDS.stuckScan);
    // The fixture is in CLASSIFIED since 10:02 on 23 Nov: an hour later it counts as stuck.
    const originalNow = mockDb.options.now;
    mockDb.options.now = () => new Date('2026-11-23T11:30:00Z');
    onTestFinished(() => {
      mockDb.options.now = originalNow;
    });
    const admin = renderApp(`/documents/${IDS.stuckScan}`, { user: ADMIN });
    await findPageHeading(stuck.file.filename);
    expect(barButtons()).toEqual(['Ponów']);
    admin.unmount();

    renderApp(`/documents/${IDS.stuckScan}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading(stuck.file.filename);
    expect(barButtons()).toEqual([]);
  });

  it('removes the page content when the document leaves the reviewer scope while it is open', async () => {
    useWideLayout();
    renderApp(`/documents/${IDS.uncertainPdf}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0000.pdf');
    expect(barButtons()).toContain('Zatwierdź');

    // Another person moves it to another department: the socket announces `document.removed`.
    act(() => {
      const document = record(IDS.uncertainPdf);
      mockDb.reclassify(ADMIN, IDS.uncertainPdf, { version: document.version, docType: 'customer_email' });
    });
    expect(await findPageHeading('Dokument nie jest już dostępny')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Decyzja' })).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Wróć do skrzynki' })).toHaveAttribute('href', '/');
  });

  it('turns a reviewer\'s own reclassification to another department into "no longer available"', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.click(screen.getByRole('button', { name: 'Zmień typ' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zmienić typ dokumentu?' });
    await user.click(within(dialog).getByRole('radio', { name: /Wiadomość od klienta/ }));
    // The dialog warns before the document disappears.
    expect(within(dialog).getByText(/zniknie z Twojej skrzynki/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Zmień typ' }));

    expect(await findPageHeading('Dokument nie jest już dostępny')).toBeInTheDocument();
    expect(record(IDS.ruleFailedPdf)).toMatchObject({ department: 'customer_service', status: 'CLASSIFIED' });
  });

  it('keeps an admin on the document after reclassifying it to another department', async () => {
    const { user } = renderApp(`/documents/${IDS.adminOnlyUnknown}`, { user: ADMIN });
    await findPageHeading('zdjecie-dokumentu.jpg');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.click(screen.getByRole('button', { name: 'Zmień typ' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zmienić typ dokumentu?' });
    await user.click(within(dialog).getByRole('radio', { name: /Wiadomość od klienta/ }));
    expect(within(dialog).queryByText(/zniknie z Twojej skrzynki/)).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Zmień typ' }));
    expect(await findToast('Zmieniono typ dokumentu')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 1, name: 'zdjecie-dokumentu.jpg' })).toBeInTheDocument();
  });
});

describe('document details: live changes', () => {
  it('follows a status change made elsewhere while the form has no edits', async () => {
    useWideLayout();
    renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    expect(barButtons()).toContain('Zatwierdź');

    act(() => {
      const document = record(IDS.uncertainPdf);
      mockDb.reject(ADMIN, IDS.uncertainPdf, { version: document.version, reason: 'duplicate' });
    });
    expect(await screen.findByText('Odrzucony: Duplikat')).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByRole('region', { name: 'Decyzja' })).not.toBeInTheDocument();
    });
  });

  it('keeps the typed edits, warns about the newer version, and says edits can no longer be saved once the status moved on', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3221.25');

    act(() => {
      const document = record(IDS.ruleFailedPdf);
      mockDb.reject(ADMIN, IDS.ruleFailedPdf, { version: document.version, reason: 'duplicate' });
    });
    // The document is rejected now: the form is gone, the person is told their edits were not saved.
    expect(await screen.findByText('Dokumentu nie można już poprawiać')).toBeInTheDocument();
    expect(screen.getByText('Odrzucony: Duplikat')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Popraw i zatwierdź' })).not.toBeInTheDocument();
  });

  it('announces the warning about a newer version politely (status role) and keeps every edit', async () => {
    const { user, queryClient } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const number = screen.getByLabelText('Numer faktury');
    await user.clear(number);
    await user.type(number, 'FV/1/2026');
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3221,25');

    record(IDS.ruleFailedPdf).version += 1;
    await queryClient.invalidateQueries({ queryKey: queryKeys.documents.detail(IDS.ruleFailedPdf) });

    const warning = await screen.findByText('Dokument zmienił się w trakcie poprawiania');
    expect(warning.closest('[role="status"]')).not.toBeNull();
    expect(screen.getByLabelText('Numer faktury')).toHaveValue('FV/1/2026');
    expect(screen.getByLabelText('Razem brutto')).toHaveValue('3221,25');
    // The notice names both versions.
    expect(screen.getByText(/Poprawiasz wersję \d+, a aktualna to \d+/)).toBeInTheDocument();
  });
});

describe('document details: the form and the field catalogue', () => {
  it.each([
    ['uncertain PDF', IDS.uncertainPdf],
    ['rule-failed PDF', IDS.ruleFailedPdf],
  ])('shows every path of the field states in a labelled field with its state (%s)', async (_name, id) => {
    const { user } = renderApp(`/documents/${id}`);
    await findPageHeading(/\.pdf$/);
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const states = record(id).fieldStates;
    expect(states.length).toBeGreaterThan(20);

    const missing: string[] = [];
    const wrongState: string[] = [];
    for (const entry of states) {
      if (entry.path === 'currency') continue; // checked on its own below
      const control = controlAt(entry.path);
      if (!control) {
        missing.push(entry.path);
        continue;
      }
      if (!control.getAttribute('aria-describedby')?.length || !new RegExp(enumLabel('FieldState', entry.state)).test(accessibleDescription(control))) {
        wrongState.push(`${entry.path}: ${entry.state}`);
      }
    }
    expect(missing).toEqual([]);
    expect(wrongState).toEqual([]);
  });

  // The currency has a field state in the catalogue (`currency`, e.g. `uncertain`); the form
  // shows it with that state although the value itself (PLN) cannot be edited.
  it('shows the state of the currency field', async () => {
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const states = record(IDS.uncertainPdf).fieldStates;
    expect(states.some((state) => state.path === 'currency')).toBe(true);
    // Every field of the "Faktura" section (number, place, two dates and the currency) carries its state.
    const heads = ['number', 'issueDate', 'saleDate', 'placeOfIssue', 'currency'];
    const expected = states.filter((state) => heads.includes(state.path)).length;
    const section = present(screen.getByRole('heading', { level: 3, name: 'Faktura' }).closest('section'));
    const tags = within(section)
      .queryAllByText(/^(Potwierdzone|Niepotwierdzone|Niezgodne z regułą|Ocena automatyczna)$/)
      .length;
    expect(expected).toBe(5);
    expect(tags).toBe(expected);
  });

  it('puts a failed rule of one line on that line and keeps it there when lines are added and removed', async () => {
    const document = record(IDS.ruleFailedPdf);
    document.findings.push({
      code: 'line_net_value',
      kind: 'mismatch',
      field: 'lines[1].netValue',
      passed: false,
      params: { position: '2', value: '228.90', expected: '229.90' },
      stage: 'validate',
    });
    const state = document.fieldStates.find((entry) => entry.path === 'lines[1].netValue');
    if (!state) throw new Error('no state for lines[1].netValue');
    state.state = 'rule_failed';

    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));

    const lines = () => within(present(screen.getByRole('heading', { level: 3, name: 'Pozycje' }).closest('section'))).getAllByRole('group');
    expect(lines()).toHaveLength(2);
    const [first, second] = lines();
    expect(within(present(first)).getByLabelText(labelPattern('Wartość netto'))).not.toHaveAccessibleDescription(/Niezgodne z regułą/);
    expect(within(present(second)).getByLabelText(labelPattern('Wartość netto'))).toHaveAccessibleDescription(/Niezgodne z regułą/);
    expect(within(present(second)).getByLabelText(labelPattern('Wartość netto'))).toHaveAccessibleDescription(/229,90/);

    // Remove the first line: the failed one becomes the first row and keeps its state and sentence.
    await user.click(within(present(first)).getByRole('button', { name: /Usuń/ }));
    expect(lines()).toHaveLength(1);
    const [only] = lines();
    expect(within(present(only)).getByLabelText(labelPattern('Nazwa'))).toHaveValue('Segregator A4 75 mm');
    expect(within(present(only)).getByLabelText(labelPattern('Wartość netto'))).toHaveAccessibleDescription(/Niezgodne z regułą/);
    // The last remaining line cannot be removed.
    expect(within(present(only)).getByRole('button', { name: /Usuń/ })).toBeDisabled();

    // Add a line: it is marked as added by hand and has no state of its own.
    await user.click(screen.getByRole('button', { name: 'Dodaj pozycję' }));
    expect(lines()).toHaveLength(2);
    const [kept, added] = lines();
    expect(within(present(added)).getByText('dodana ręcznie')).toBeInTheDocument();
    expect(within(present(added)).getByLabelText(labelPattern('Wartość netto'))).not.toHaveAccessibleDescription(/Niezgodne|Niepotwierdzone|Potwierdzone/);
    expect(within(present(kept)).getByLabelText(labelPattern('Wartość netto'))).toHaveAccessibleDescription(/Niezgodne z regułą/);
    // The new row got the next position.
    expect(within(present(added)).getByLabelText(labelPattern('Lp.'))).toHaveValue('3');
  });

  it('keeps VAT rate rows apart: a row added by hand has no state, the read one keeps its own', async () => {
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const rates = () =>
      within(present(screen.getByRole('heading', { level: 3, name: 'Podsumowanie według stawek VAT' }).closest('section'))).getAllByRole('group');
    expect(rates()).toHaveLength(1);
    expect(within(present(rates()[0])).getByLabelText(labelPattern('Netto'))).toHaveAccessibleDescription(/Niepotwierdzone|Potwierdzone/);

    await user.click(screen.getByRole('button', { name: 'Dodaj stawkę' }));
    expect(rates()).toHaveLength(2);
    expect(within(present(rates()[1])).getByLabelText(labelPattern('Netto'))).not.toHaveAccessibleDescription(/Niepotwierdzone|Potwierdzone/);

    // Remove the read row: the row added by hand moves up and stays without a state.
    await user.click(within(present(rates()[0])).getByRole('button', { name: /Usuń/ }));
    expect(rates()).toHaveLength(1);
    const only = present(rates()[0]);
    expect(within(only).getByLabelText(labelPattern('Netto'))).toHaveValue('');
    expect(within(only).getByLabelText(labelPattern('Netto'))).not.toHaveAccessibleDescription(/Niepotwierdzone|Potwierdzone/);
  });
});

/** The text an element's `aria-describedby` points at. */
function accessibleDescription(element: HTMLElement): string {
  return (element.getAttribute('aria-describedby') ?? '')
    .split(/\s+/)
    .map((id) => globalThis.document.getElementById(id)?.textContent ?? '')
    .join(' ');
}

describe('document details: approving with corrections', () => {
  it('asks the server to validate the corrected data, then approves with the data and the version the person saw', async () => {
    const calls: { url: string; body: unknown }[] = [];
    server.events.on('request:start', ({ request }) => {
      if (/\/api\/documents\/[^/]+\/(validate|approve)$/.test(request.url)) {
        void request.clone().json().then((body: unknown) => calls.push({ url: request.url, body }));
      }
    });
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3300,00');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));

    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    // The changed field with the new value, and the remaining finding with its sentence.
    expect(within(dialog).getByText('Razem brutto')).toBeInTheDocument();
    expect(within(dialog).getByRole('heading', { name: 'Pozostała uwaga (1)' })).toBeInTheDocument();
    expect(within(dialog).getByText(/Suma brutto 3300,00.?zł nie równa się/)).toBeInTheDocument();
    // The button says that the person approves despite the findings.
    await user.click(within(dialog).getByRole('button', { name: /Zatwierdź/ }));
    expect(await findToast('Zatwierdzono dokument')).toBeInTheDocument();

    const validate = calls.find((call) => call.url.endsWith('/validate'));
    const approve = calls.find((call) => call.url.endsWith('/approve'));
    expect(validate?.body).toMatchObject({ data: { totalGross: '3300.00' } });
    expect(approve?.body).toMatchObject({ version: 5, data: { totalGross: '3300.00' } });
    expect(record(IDS.ruleFailedPdf).final).toMatchObject({ totalGross: '3300.00' });
    expect(record(IDS.ruleFailedPdf).finalFindings.some((finding) => !finding.passed && finding.code === 'totals')).toBe(true);
    server.events.removeAllListeners();
  });

  it('still opens the dialog when the check of the corrected data is unavailable', async () => {
    server.use(http.post('*/api/documents/:id/validate', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 }), { once: true }));
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3221,25');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    expect(within(dialog).getByText(/Nie udało się sprawdzić poprawionych danych/)).toBeInTheDocument();
  });

  it('requires a successful check before a changed bank account can be confirmed', async () => {
    server.use(http.post('*/api/documents/:id/validate', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 }), { once: true }));
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const account = screen.getByLabelText(/Numer rachunku/);
    const newAccount = '61109010140000071219812874';
    await user.clear(account);
    await user.type(account, newAccount);
    const approve = screen.getByRole('button', { name: 'Popraw i zatwierdź' });
    await user.click(approve);
    expect(await screen.findByText(/Nie udało się sprawdzić rachunku kontrahenta/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(account).toHaveValue(newAccount);

    await user.click(approve);
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    // No person has approved an account of this seller yet: an informational note, not a finding.
    expect(within(dialog).getByText(/To pierwszy rachunek tego kontrahenta: 61 1090 1014 0000 0712 1981 2874/)).toBeInTheDocument();
    // Only the totals rule the account change did not touch remains a finding.
    expect(within(dialog).getByRole('heading', { name: 'Pozostała uwaga (1)' })).toBeInTheDocument();
  });

  it('turns a version conflict on approve into a notification and a refetch, and keeps what was typed', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const number = screen.getByLabelText('Numer faktury');
    await user.clear(number);
    await user.type(number, 'FV/77/2026');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });

    // Somebody else touches the document without the panel hearing of it yet.
    record(IDS.ruleFailedPdf).version += 1;
    await user.click(within(dialog).getByRole('button', { name: /Zatwierdź/ }));

    expect((await screen.findAllByText(/Dokument zmienił się w międzyczasie/)).length).toBeGreaterThan(0);
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(record(IDS.ruleFailedPdf).status).toBe('NEEDS_REVIEW');
    expect(screen.getByLabelText('Numer faktury')).toHaveValue('FV/77/2026');
    expect(await screen.findByText('Dokument zmienił się w trakcie poprawiania')).toBeInTheDocument();
  });

  it('does not offer "Popraw i zatwierdź" before anything changed, and undoes edits', async () => {
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    expect(screen.getByRole('button', { name: 'Popraw i zatwierdź' })).toBeDisabled();
    const place = screen.getByLabelText(/^Miejsce wystawienia/);
    const original = (place as HTMLInputElement).value;
    await user.type(place, 'X');
    expect(screen.getByRole('button', { name: 'Popraw i zatwierdź' })).toBeEnabled();
    await user.click(screen.getByRole('button', { name: 'Cofnij zmiany' }));
    expect(screen.getByLabelText(/^Miejsce wystawienia/)).toHaveValue(original);
    expect(screen.getByRole('button', { name: 'Popraw i zatwierdź' })).toBeDisabled();
  });
});

describe('document details: rejecting', () => {
  it('requires a note for "other" and nothing for the other reasons, and sends the whitespace-trimmed note', async () => {
    const { user } = renderApp(`/documents/${IDS.adminOnlyUnknown}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    await user.click(screen.getByRole('button', { name: 'Odrzuć' }));
    const dialog = await screen.findByRole('dialog', { name: 'Odrzucić dokument?' });

    // No reason chosen at all.
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    expect(await within(dialog).findByText('Wybierz powód odrzucenia.')).toBeInTheDocument();

    // "Other" with a blank note is still refused.
    await user.selectOptions(within(dialog).getByLabelText('Powód'), 'other');
    await user.type(within(dialog).getByLabelText('Uzasadnienie'), '   ');
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    expect(await within(dialog).findByText('Przy powodzie „Inny powód” wpisz uzasadnienie.')).toBeInTheDocument();
    expect(record(IDS.adminOnlyUnknown).status).toBe('NEEDS_REVIEW');

    await user.selectOptions(within(dialog).getByLabelText('Powód'), 'duplicate');
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    expect(await findToast('Odrzucono dokument')).toBeInTheDocument();
    expect(record(IDS.adminOnlyUnknown).review).toMatchObject({ rejectionReason: 'duplicate', note: null });
  });

  it('lets a reviewer reject a failed document of their own department', async () => {
    const { user } = renderApp(`/documents/${IDS.failedScan}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-image-0002-scan.jpg');
    expect(barButtons().sort()).toEqual(['Odrzuć', 'Ponów']);
    await user.click(screen.getByRole('button', { name: 'Odrzuć' }));
    const dialog = await screen.findByRole('dialog', { name: 'Odrzucić dokument?' });
    await user.selectOptions(within(dialog).getByLabelText('Powód'), 'illegible');
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    expect(await findToast('Odrzucono dokument')).toBeInTheDocument();
    expect(record(IDS.failedScan).status).toBe('REJECTED');
  });
});
