import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, onTestFinished, vi } from 'vitest';

import { markDocumentRemoved } from '../../api/liveUpdates';
import { queryKeys } from '../../api/queryKeys';
import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, findToast, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';

const IDS = {
  uncertainPdf: '90f3bbaf-7dc6-5bd7-a45e-56d29ef32cb7',
  ruleFailedPdf: '0b8c4aff-1755-571b-afbf-a413d22621a7',
  approvedXml: '64e6edc2-5074-5ab3-91c8-9326a11db732',
  approvedCorrected: '5c8bd453-994e-58ee-845d-b32095d28fd9',
  failedScan: '7b929e10-06ee-5210-a735-6bea687998e3',
  correctionXml: 'bfeb2176-de27-5eb3-bef3-dfc9f02c68aa',
  unknown: 'd8af4877-7fed-5590-bc22-8229935d8a32',
  extractedXml: 'b8443dbf-8dfc-5252-ae74-b357d30d5f00',
  classifiedScan: '7b504792-f0a2-5bbd-a6e1-ceee14789cea',
};

function record(id: string) {
  const found = mockDb.find(id);
  if (!found) throw new Error(`no fixture ${id}`);
  return found;
}

/** The bodies the panel sends to `POST /api/documents/{id}/<action>` during the test. */
function captureBodies(action: string): unknown[] {
  const bodies: unknown[] = [];
  const listener = ({ request }: { request: Request }) => {
    if (new RegExp(`/api/documents/[^/]+/${action}$`).test(request.url)) {
      void request.clone().json().then((body: unknown) => bodies.push(body));
    }
  };
  server.events.on('request:start', listener);
  onTestFinished(() => {
    server.events.removeListener('request:start', listener);
  });
  return bodies;
}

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

describe('DocumentPage', () => {
  it('lets a reviewer take a review and find it in their overdue queue', async () => {
    const { user, router } = renderApp(`/documents/${IDS.ruleFailedPdf}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-pdf-0002.pdf');
    const assignment = screen.getByRole('region', { name: 'Przypisanie sprawy' });
    // One click takes it; "with a due date" opens only the date (a reviewer assigns themselves).
    await user.click(within(assignment).getByRole('button', { name: 'Przypisz z terminem' }));
    const date = within(assignment).getByLabelText('Termin weryfikacji (opcjonalny)');
    await waitFor(() => {
      expect(date).toHaveFocus();
    });
    expect(within(assignment).queryByRole('combobox')).not.toBeInTheDocument();
    fireEvent.change(date, { target: { value: '2020-01-02' } });
    await user.click(within(assignment).getByRole('button', { name: 'Przypisz do mnie' }));
    expect(await within(assignment).findByText('Po terminie')).toBeInTheDocument();
    expect(within(assignment).getByText(`${ACCOUNTING_REVIEWER.displayName} (Ty)`)).toBeInTheDocument();
    const journal = screen.getByRole('region', { name: 'Dziennik zmian' });
    expect(await within(journal).findByText('Zmieniono przypisanie')).toBeInTheDocument();
    const row = within(journal).getByText('Osoba prowadząca').closest('div') as HTMLElement;
    expect(row).toHaveTextContent(`Nieprzypisanazmieniono na${ACCOUNTING_REVIEWER.displayName}`);

    await act(async () => { await router.navigate('/'); });
    await findPageHeading('Skrzynka');
    const queue = screen.getByRole('group', { name: 'Kolejka weryfikacji' });
    await user.click(within(queue).getByRole('button', { name: 'Moje sprawy' }));
    await user.click(within(queue).getByRole('button', { name: 'Po terminie' }));
    expect(await screen.findByRole('link', { name: 'invoice-pdf-0002.pdf' })).toBeInTheDocument();
    await waitFor(() => {
      expect(screen.queryByRole('link', { name: 'invoice-pdf-0000.pdf' })).not.toBeInTheDocument();
    });
    expect(new URLSearchParams(router.state.location.search).get('mine')).toBe('1');
    expect(new URLSearchParams(router.state.location.search).get('overdue')).toBe('1');
  });

  it('keeps unsaved invoice corrections when saving the assignment', async () => {
    useWideLayout();
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3221.25');
    const bodies = captureBodies('approve');
    const assignment = screen.getByRole('region', { name: 'Przypisanie sprawy' });
    await user.click(within(assignment).getByRole('button', { name: 'Przypisz sprawę' }));
    await user.selectOptions(within(assignment).getByRole('combobox'), ACCOUNTING_REVIEWER.id);
    await user.click(within(assignment).getByRole('button', { name: 'Zapisz' }));
    expect(await within(assignment).findByText(ACCOUNTING_REVIEWER.displayName)).toBeInTheDocument();
    // Only the assignment's own counter moved (contract D3): no "changed while editing".
    expect(record(IDS.ruleFailedPdf)).toMatchObject({ version: 5, assignmentVersion: 2 });
    expect(gross).toHaveValue('3221.25');
    expect(screen.queryByText('Dokument zmienił się w trakcie poprawiania')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    await user.click(within(dialog).getByRole('button', { name: 'Zatwierdź z poprawkami' }));
    await waitFor(() => {
      expect(mockDb.find(IDS.ruleFailedPdf)).toMatchObject({ status: 'APPROVED', final: { totalGross: '3221.25' } });
    });
    expect(bodies[0]).toMatchObject({ version: 5 });
  });

  it('shows the facts, the rule failure at its field and the field states (wide layout)', async () => {
    useWideLayout();
    renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');

    const facts = screen.getByLabelText('Informacje o dokumencie');
    expect(within(facts).getByText('Do sprawdzenia')).toBeInTheDocument();
    expect(within(facts).getByText('Księgowość')).toBeInTheDocument();

    const gross = screen.getByLabelText('Razem brutto');
    expect(gross).toHaveValue('3212.25');
    // State and rule sentence describe the control.
    expect(gross).toHaveAccessibleDescription(/Niezgodne z regułą.*Suma brutto 3212,25\s?zł nie równa się sumie netto i VAT \(oczekiwano 3221,25\s?zł\)/);
    expect(screen.getByLabelText('Numer faktury')).toHaveAccessibleDescription(/^Potwierdzone\. Wartość znaleziona w treści dokumentu/);
    expect(screen.getAllByLabelText('NIP')[0]).toHaveAccessibleDescription(/Potwierdzone/);

    expect(screen.getByRole('heading', { level: 2, name: 'Dokument' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Historia przetwarzania' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: /Strona 1 z 1 dokumentu invoice-pdf-0002\.pdf/ })).toBeInTheDocument();
    // Exactly the actions the server allows.
    const bar = screen.getByRole('region', { name: 'Decyzja' });
    expect(within(bar).getAllByRole('button').map((button) => button.textContent)).toEqual([
      'Zmień typ',
      'Odrzuć',
      'Zatwierdź',
      'Popraw i zatwierdź',
    ]);
    expect(within(bar).getByRole('button', { name: 'Popraw i zatwierdź' })).toBeDisabled();
  });

  it('corrects a field, shows the check of the corrected data and approves with the whole invoice', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');

    // Below 1024 px the data is in its own tab, with the number of findings.
    await user.click(screen.getByRole('tab', { name: 'Dane, 1 uwaga' }));
    const gross = screen.getByLabelText('Razem brutto');
    await user.clear(gross);
    await user.type(gross, '3221,25');
    expect(screen.getByText(/Zmieniono\. Odczytano: 3212,25/)).toBeInTheDocument();
    expect(screen.getByText(/Netto \+ VAT: 3221,25/)).toBeInTheDocument();

    const bar = screen.getByRole('region', { name: 'Decyzja' });
    await user.click(within(bar).getByRole('button', { name: 'Popraw i zatwierdź' }));

    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    expect(within(dialog).getByText('Razem brutto')).toBeInTheDocument();
    // Every rule holds now; the supplier's first account is said, in the calm info tone.
    expect(within(dialog).getByText(/Poprawione dane przechodzą wszystkie kontrole/)).toBeInTheDocument();
    expect(within(dialog).getByText(/To pierwszy rachunek tego kontrahenta/)).toBeInTheDocument();
    expect(within(dialog).queryByRole('heading', { name: /Pozostał/ })).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Zatwierdź z poprawkami' }));

    expect(await findToast('Zatwierdzono dokument')).toBeInTheDocument();
    await waitFor(() => {
      expect(mockDb.find(IDS.ruleFailedPdf)?.status).toBe('APPROVED');
    });
    const record = mockDb.find(IDS.ruleFailedPdf);
    expect(record?.final).toMatchObject({ totalGross: '3221.25', totalNet: '2618.90' });
    expect(record?.review?.correctedFields).toEqual(['totalGross']);
    expect(await screen.findByText(/Poprawiono 1 pole: Razem brutto/)).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Decyzja' })).not.toBeInTheDocument();
    // The buttons are gone: focus moves to the page heading.
    await waitFor(() => {
      expect(screen.getByRole('heading', { level: 1 })).toHaveFocus();
    });
  });

  it('keeps an invalid form from being sent and says which fields to fix', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.clear(screen.getByLabelText('Numer faktury'));
    await user.type(screen.getByLabelText('Razem netto'), 'x');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));

    expect(await screen.findByText(/Niektóre pola mają niepoprawny format/)).toBeInTheDocument();
    expect(screen.getByLabelText('Numer faktury')).toBeInvalid();
    expect(screen.getByLabelText('Razem netto')).toHaveAccessibleDescription(/Wpisz kwotę/);
    await waitFor(() => {
      expect(screen.getByLabelText('Numer faktury')).toHaveFocus();
    });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('asks before approving fields that are still unconfirmed, and says how many', async () => {
    const uncertain = record(IDS.uncertainPdf).fieldStates.filter((entry) => entry.state === 'uncertain').length;
    expect(uncertain).toBeGreaterThan(20);
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('button', { name: 'Zatwierdź' }));

    // No rule failed, so the question is only about the unconfirmed fields.
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić niepotwierdzone dane?' });
    expect(within(dialog).getByText(new RegExp(`^${String(uncertain)} (pól|pola) odczytan.+ niepotwierdzon`))).toBeInTheDocument();
    expect(record(IDS.uncertainPdf).status).toBe('NEEDS_REVIEW');
    await user.click(within(dialog).getByRole('button', { name: 'Zatwierdź' }));
    expect(await findToast('Zatwierdzono dokument')).toBeInTheDocument();
    expect(record(IDS.uncertainPdf).review?.correctedFields).toEqual([]);
  });

  it('approves at once, without a question, when the checks confirmed every field', async () => {
    for (const entry of record(IDS.uncertainPdf).fieldStates) entry.state = 'confirmed';
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('button', { name: 'Zatwierdź' }));
    expect(await findToast('Zatwierdzono dokument')).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(record(IDS.uncertainPdf).status).toBe('APPROVED');
  });

  it('approves a document of a type without a data schema with no data at all', async () => {
    // A customer e-mail (no data schema until stage 6): only the version is sent.
    const unknown = record(IDS.unknown);
    mockDb.reclassify(ADMIN, IDS.unknown, { version: unknown.version, docType: 'customer_email' });
    mockDb.settle();
    expect(record(IDS.unknown)).toMatchObject({ status: 'NEEDS_REVIEW', docType: 'customer_email' });
    const bodies = captureBodies('approve');

    const { user } = renderApp(`/documents/${IDS.unknown}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    expect(screen.getByText(/Nie odczytano danych z tego dokumentu/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Popraw i zatwierdź' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Zatwierdź' }));
    // The finding "no data reading for this type" is a reason to ask.
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić mimo uwag?' });
    await user.click(within(dialog).getByRole('button', { name: 'Zatwierdź mimo uwag' }));
    expect(await findToast('Zatwierdzono dokument')).toBeInTheDocument();

    await waitFor(() => {
      expect(bodies).toHaveLength(1);
    });
    expect(bodies[0]).toEqual({ version: record(IDS.unknown).version - 1 });
    expect(record(IDS.unknown)).toMatchObject({ status: 'APPROVED', final: null });
  });

  it('lets a person type in an invoice nothing was read from', async () => {
    const { user } = renderApp(`/documents/${IDS.correctionXml}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading(/\.xml$/);
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    expect(screen.getByText(/Danych z tego dokumentu nie odczytano automatycznie/)).toBeInTheDocument();
    const bar = screen.getByRole('region', { name: 'Decyzja' });
    expect(within(bar).queryByRole('button', { name: 'Zatwierdź' })).not.toBeInTheDocument();
    expect(within(bar).getByRole('button', { name: 'Popraw i zatwierdź' })).toBeEnabled();
    await user.click(within(bar).getByRole('button', { name: 'Popraw i zatwierdź' }));
    expect(await screen.findByText(/Niektóre pola mają niepoprawny format/)).toBeInTheDocument();
  });

  it('asks for a note when rejecting for "other" and shows the decision', async () => {
    const { user } = renderApp(`/documents/${IDS.unknown}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    await user.click(await screen.findByRole('button', { name: 'Odrzuć' }));
    const dialog = await screen.findByRole('dialog', { name: 'Odrzucić dokument?' });
    await user.selectOptions(within(dialog).getByLabelText('Powód'), 'other');
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    expect(await within(dialog).findByText('Przy powodzie „Inny powód” wpisz uzasadnienie.')).toBeInTheDocument();

    await user.type(within(dialog).getByLabelText('Uzasadnienie'), 'Reklama.');
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    expect(await findToast('Odrzucono dokument')).toBeInTheDocument();
    expect(await screen.findByText('Odrzucony: Inny powód')).toBeInTheDocument();
    expect(mockDb.find(IDS.unknown)?.review).toMatchObject({ rejectionReason: 'other', note: 'Reklama.' });
  });

  it('changes the type of an unrecognised document', async () => {
    const { user } = renderApp(`/documents/${IDS.unknown}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    expect(screen.getByText(/Wybierz typ ręcznie/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Zmień typ' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zmienić typ dokumentu?' });
    await user.click(within(dialog).getByRole('radio', { name: /Faktura/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Zmień typ' }));
    expect(await findToast('Zmieniono typ dokumentu')).toBeInTheDocument();
    expect(mockDb.find(IDS.unknown)).toMatchObject({ docType: 'invoice', status: 'CLASSIFIED' });
    expect(await screen.findByText('Dokument jest w trakcie przetwarzania')).toBeInTheDocument();
  });

  it('shows a failure with its history and retries it', async () => {
    useWideLayout();
    const { user } = renderApp(`/documents/${IDS.failedScan}`);
    await findPageHeading('invoice-image-0002-scan.jpg');
    expect(screen.getByText('Przetwarzanie zatrzymało się na etapie „Odczyt danych”')).toBeInTheDocument();
    const history = screen.getByRole('table');
    expect(within(history).getAllByRole('row')).toHaveLength(7);
    expect(within(history).getByText('Etap trwał zbyt długo')).toBeInTheDocument();
    expect(within(history).getAllByText('Nieudany')).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: 'Ponów' }));
    expect(await screen.findByText('Wznowiono przetwarzanie')).toBeInTheDocument();
    expect(screen.getByText('Dokument wrócił do etapu „Odczyt danych”.')).toBeInTheDocument();
    expect(mockDb.find(IDS.failedScan)?.status).toBe('CLASSIFIED');
  });

  it('shows an approved KSeF invoice read-only with its readable view and raw XML', async () => {
    useWideLayout();
    const { user } = renderApp(`/documents/${IDS.approvedXml}`);
    await findPageHeading(/\.xml$/);
    expect(screen.getByText(/Zatwierdzony automatycznie/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 3, name: 'Faktura nr 096/09/26' })).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Decyzja' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Otwórz oryginał/ })).not.toBeInTheDocument();

    await user.click(screen.getByText('Plik XML'));
    expect(await screen.findByLabelText('Plik XML', { selector: 'pre' })).toHaveTextContent('<P_2>096/09/26</P_2>');
  });

  it('marks what a reviewer corrected and shows the check of the approved data', async () => {
    useWideLayout();
    renderApp(`/documents/${IDS.approvedCorrected}`);
    await findPageHeading(/\.pdf$/);
    expect(screen.getByText(/Poprawiono 1 pole: Termin płatności/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Wynik sprawdzenia zatwierdzonych danych' })).toBeInTheDocument();
    expect(screen.getByText(/Poprawione przy zatwierdzaniu\. Odczytano: 10 lip 2026/)).toBeInTheDocument();
  });

  it('says when the document changed while it was being corrected, and keeps the edits', async () => {
    const { user, queryClient } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.clear(screen.getByLabelText('Razem brutto'));
    await user.type(screen.getByLabelText('Razem brutto'), '3221.25');

    // Someone else changes the document; the live event refetches it.
    const record = mockDb.find(IDS.ruleFailedPdf);
    if (!record) throw new Error('fixture missing');
    record.version += 1;
    await queryClient.invalidateQueries({ queryKey: queryKeys.documents.detail(IDS.ruleFailedPdf) });

    expect(await screen.findByText('Dokument zmienił się w trakcie poprawiania')).toBeInTheDocument();
    expect(screen.getByLabelText('Razem brutto')).toHaveValue('3221.25');

    await user.click(screen.getByRole('button', { name: 'Wczytaj aktualną wersję' }));
    await waitFor(() => {
      expect(screen.getByLabelText('Razem brutto')).toHaveValue('3212.25');
    });
    expect(screen.queryByText('Dokument zmienił się w trakcie poprawiania')).not.toBeInTheDocument();
  });

  it('turns a version conflict into a notification and the current data', async () => {
    server.use(
      http.post('*/api/documents/:id/approve', () =>
        HttpResponse.json({ code: 'document_version_conflict', details: { status: 'NEEDS_REVIEW', version: 9 } }, { status: 409 }),
        { once: true },
      ),
    );
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('button', { name: 'Zatwierdź' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić niepotwierdzone dane?' });
    await user.click(within(dialog).getByRole('button', { name: 'Zatwierdź' }));
    expect((await screen.findAllByText(/Dokument zmienił się w międzyczasie/)).length).toBeGreaterThan(0);
    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
  });

  it('maps field problems the server reports onto the form', async () => {
    server.use(
      http.post('*/api/documents/:id/validate', () =>
        HttpResponse.json(
          { code: 'invalid_document_data', details: { errors: [{ path: 'seller.nip', type: 'string_pattern_mismatch' }] } },
          { status: 422 },
        ),
        { once: true },
      ),
    );
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.clear(screen.getByLabelText('Razem brutto'));
    await user.type(screen.getByLabelText('Razem brutto'), '3221.25');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));
    expect(await screen.findByText('Niektóre pola mają niepoprawny format. Popraw zaznaczone pola.')).toBeInTheDocument();
    const nips = screen.getAllByLabelText('NIP');
    expect(nips[0]).toBeInvalid();
    expect(nips[0]).toHaveAccessibleDescription(/Niepoprawny format/);
  });

  it('tells "not found" from "no longer available to you"', async () => {
    renderApp('/documents/00000000-0000-0000-0000-000000000000');
    expect(await findPageHeading('Nie znaleziono dokumentu')).toBeInTheDocument();
  });

  it('says a document left the user\'s scope', async () => {
    // The document moved to another department while the panel was open.
    const record = mockDb.find(IDS.uncertainPdf);
    if (record) record.department = 'customer_service';
    markDocumentRemoved(IDS.uncertainPdf);
    renderApp(`/documents/${IDS.uncertainPdf}`, { user: ACCOUNTING_REVIEWER });
    expect(await findPageHeading('Dokument nie jest już dostępny')).toBeInTheDocument();
  });
});

describe('DocumentPage: stuck documents', () => {
  it.each([
    ['EXTRACTED KSeF XML', IDS.extractedXml, 'invoice-ksef_xml-0002.xml', 'Dane odczytane', 'Kontrola reguł'],
    ['CLASSIFIED scan', IDS.classifiedScan, 'invoice-image-0000-scan.jpg', 'Typ rozpoznany', 'Odczyt danych'],
  ])('tells an admin that the %s is stuck and queues its stage again', async (_name, id, filename, status, stage) => {
    // The fixtures are untouched since 23 Nov before 11:00 UTC: at 11:30 they count as stuck.
    const originalNow = mockDb.options.now;
    mockDb.options.now = () => new Date('2026-11-23T11:30:00Z');
    onTestFinished(() => {
      mockDb.options.now = originalNow;
    });
    const before = record(id);
    const { status: statusBefore, version: versionBefore } = before;
    const { user } = renderApp(`/documents/${id}`, { user: ADMIN });
    await findPageHeading(filename);

    expect(screen.getByText('Przetwarzanie utknęło')).toBeInTheDocument();
    expect(screen.getByText(new RegExp(`^Status „${status}” nie zmienił się od 23 lis 2026`))).toBeInTheDocument();
    expect(
      screen.getByText(`Ponów, aby zlecić etap „${stage}” jeszcze raz. Status dokumentu się nie zmieni, dopóki etap się nie zakończy.`),
    ).toBeInTheDocument();
    // Not the plain "being processed" notice.
    expect(screen.queryByText('Dokument jest w trakcie przetwarzania')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Ponów' }));
    expect(await screen.findByText('Wznowiono przetwarzanie')).toBeInTheDocument();
    expect(screen.getByText(`Etap „${stage}” zlecono jeszcze raz.`)).toBeInTheDocument();
    // Same status, a new version: the stage was queued again, nothing was resumed.
    expect(record(id)).toMatchObject({ status: statusBefore, version: versionBefore + 1 });
  });

  it('shows a reviewer only that the document is being processed', async () => {
    renderApp(`/documents/${IDS.extractedXml}`, { user: ACCOUNTING_REVIEWER });
    await findPageHeading('invoice-ksef_xml-0002.xml');
    expect(screen.getByText('Dokument jest w trakcie przetwarzania')).toBeInTheDocument();
    expect(screen.queryByText('Przetwarzanie utknęło')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Ponów' })).not.toBeInTheDocument();
  });
});

describe('DocumentPage: field states and findings at their fields', () => {
  it('shows the state the check gives each changed field in the approval dialog', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const gross = screen.getByLabelText('Razem brutto');
    const changeOf = (dialog: HTMLElement, label: string) => {
      const item = within(dialog).getByText(label).closest('li');
      if (!item) throw new Error(`no change for ${label}`);
      return item;
    };

    // The right total: the check confirms the new value.
    await user.clear(gross);
    await user.type(gross, '3221,25');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));
    let dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    expect(within(changeOf(dialog, 'Razem brutto')).getByText('Potwierdzone')).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Anuluj' }));

    // A wrong one: the rule still fails for it.
    await user.clear(gross);
    await user.type(gross, '3300,00');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));
    dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić z poprawkami?' });
    expect(within(changeOf(dialog, 'Razem brutto')).getByText('Niezgodne z regułą')).toBeInTheDocument();
    expect(within(changeOf(dialog, 'Razem brutto')).queryByText('Potwierdzone')).not.toBeInTheDocument();
  });

  it('puts a finding about an absent value at its empty field, and "go to field" lands there', async () => {
    // `bank_account`/`missing` points at a null leaf, which has no field-state row.
    const document = record(IDS.ruleFailedPdf);
    if (!document.extracted || !('payment' in document.extracted)) throw new Error('no invoice');
    document.extracted.payment.bankAccount = null;
    document.fieldStates = document.fieldStates.filter((entry) => entry.path !== 'payment.bankAccount');
    document.findings = [
      ...document.findings.filter((finding) => finding.code !== 'bank_account'),
      { code: 'bank_account', kind: 'missing', field: 'payment.bankAccount', passed: false, params: {}, stage: 'validate' },
    ];
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: 'Dane, 2 uwagi' }));

    const account = screen.getByLabelText(/^Numer rachunku/);
    expect(account).toHaveValue('');
    expect(account).toHaveAccessibleDescription(/Brak numeru rachunku do przelewu\./);
    // There is no state to show for a value that is not there.
    expect(account).not.toHaveAccessibleDescription(/Potwierdzone|Niepotwierdzone|Niezgodne z regułą/);

    const summary = screen.getByRole('heading', { name: 'Wynik sprawdzenia' }).closest('section');
    if (!summary) throw new Error('no summary');
    await user.click(within(summary).getByRole('button', { name: 'Przejdź do pola: Numer rachunku' }));
    await waitFor(() => {
      expect(screen.getByLabelText(/^Numer rachunku/)).toHaveFocus();
    });
  });

  it('puts a finding about an absent value at its field in the read-only view too', async () => {
    useWideLayout();
    const document = record(IDS.approvedCorrected);
    if (!document.final || !('payment' in document.final)) throw new Error('no invoice');
    document.final.payment.paymentDate = null;
    document.final.payment.paid = true;
    document.finalFieldStates = document.finalFieldStates.filter((entry) => entry.path !== 'payment.paymentDate');
    document.finalFindings = [
      ...document.finalFindings.filter((finding) => finding.code !== 'payment'),
      { code: 'payment', kind: 'paid_without_date', field: 'payment.paymentDate', passed: false, params: {}, stage: 'validate' },
    ];
    renderApp(`/documents/${IDS.approvedCorrected}`);
    await findPageHeading(/\.pdf$/);

    const term = screen.getAllByText('Data zapłaty').find((element) => element.closest('dt'));
    const value = term?.closest('div')?.querySelector('dd > span');
    if (!(value instanceof HTMLElement)) throw new Error('no value for the payment date');
    expect(value).toHaveTextContent('brak');
    expect(value).toHaveAccessibleDescription('Faktura jest oznaczona jako zapłacona, ale nie ma daty zapłaty.');
  });

  it('says what a confirmed state rests on: a passed check, the document text', async () => {
    // Fixture 06: the invoice number was found in the PDF text (`source_text` with offsets),
    // the NIPs are confirmed by their checksum rules (basis `rule`).
    expect(record(IDS.ruleFailedPdf).fieldStates.find((entry) => entry.path === 'number')).toMatchObject({
      state: 'confirmed',
      basis: 'source_text',
      start: 8,
      end: 17,
    });
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));

    expect(screen.getAllByLabelText('NIP')[0]).toHaveAccessibleDescription(
      /^Potwierdzone\. Wartość potwierdzona przez kontrolę „NIP sprzedawcy”\./,
    );
    expect(screen.getByLabelText('Numer faktury')).toHaveAccessibleDescription(/^Potwierdzone\. Wartość znaleziona w treści dokumentu\./);
    // An unconfirmed field has nothing to rest on.
    expect(screen.getByLabelText(/^Data sprzedaży/)).toHaveAccessibleDescription(/^Niepotwierdzone$/);
    // The same sentence is the hint of the tag for a pointer.
    const tag = screen.getAllByText('Potwierdzone')[0]?.closest('[title]');
    expect(tag).toHaveAttribute('title', expect.stringMatching(/^Wartość/));
  });

  it('shows the state of the currency, which cannot be edited but is reachable by Tab', async () => {
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const currency = screen.getByLabelText('Waluta');
    expect(currency).toHaveValue('PLN');
    expect(currency).toHaveAttribute('readonly');
    expect(currency).toHaveAccessibleDescription(/^Niepotwierdzone.*Przyjmujemy tylko faktury w złotych\. Fakturę w innej walucie odrzuć\.$/);
    // Reachable from the date of sale with Tab.
    screen.getByLabelText(/^Data sprzedaży/).focus();
    await user.tab();
    expect(currency).toHaveFocus();
  });

  it('shows the evidence of a confirmed value under the field while it has focus', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    const nip = screen.getAllByLabelText('NIP')[0];
    if (!nip) throw new Error('no NIP');
    const note = nip.parentElement?.querySelector('p[aria-hidden="true"]');
    expect(note).toHaveTextContent('Wartość potwierdzona przez kontrolę „NIP sprzedawcy”.');
    // Shown with focus only (CSS `group-focus-within`), and kept out of the accessibility
    // tree: the state tag already says it.
    expect(note).toHaveClass('hidden', 'group-focus-within/field:block');
    await user.click(nip);
    expect(nip).toHaveFocus();
  });

  it('opens the evidence of a confirmed value from its state tag in the read-only view', async () => {
    useWideLayout();
    // An automatically approved PDF: the states of the extracted data, found in the text.
    const document = record(IDS.approvedCorrected);
    document.finalFindings = [];
    document.finalFieldStates = [];
    const number = document.fieldStates.find((entry) => entry.path === 'number');
    if (!number) throw new Error('no state for number');
    Object.assign(number, { state: 'confirmed', basis: 'source_text', start: 10, end: 19, rule: null });
    const { user } = renderApp(`/documents/${IDS.approvedCorrected}`);
    await findPageHeading(/\.pdf$/);

    const toggle = screen.getByRole('button', { name: /^Potwierdzone\. Wartość znaleziona w treści dokumentu\.$/ });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    const note = globalThis.document.getElementById(toggle.getAttribute('aria-controls') ?? '');
    expect(note).toHaveClass('hidden');
    await user.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(note).not.toHaveClass('hidden');
    expect(note).toHaveTextContent('Wartość znaleziona w treści dokumentu.');
    // Only states with evidence are buttons: the unconfirmed ones stay plain tags.
    expect(screen.getAllByRole('button', { name: /^Potwierdzone/ })).toHaveLength(3);
  });
});

describe('DocumentPage: decisions', () => {
  it('counts on the data tab the findings of what the tab shows: the approved data', async () => {
    // Fixture 05: extraction failed a rule, the corrected data passed every check.
    renderApp(`/documents/${IDS.approvedCorrected}`);
    await findPageHeading(/\.pdf$/);
    expect(screen.getByRole('tab', { name: 'Dane' })).toBeInTheDocument();
  });

  it('does not say the edits were lost after the person rejected the document themselves', async () => {
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.clear(screen.getByLabelText('Razem brutto'));
    await user.type(screen.getByLabelText('Razem brutto'), '3221.25');

    await user.click(screen.getByRole('button', { name: 'Odrzuć' }));
    const dialog = await screen.findByRole('dialog', { name: 'Odrzucić dokument?' });
    await user.selectOptions(within(dialog).getByLabelText('Powód'), 'duplicate');
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    expect(await findToast('Odrzucono dokument')).toBeInTheDocument();
    expect(await screen.findByText('Odrzucony: Duplikat')).toBeInTheDocument();
    expect(screen.queryByText('Dokumentu nie można już poprawiać')).not.toBeInTheDocument();
  });

  it('opens no approval dialog when the check says the document can no longer be approved', async () => {
    server.use(
      http.post(
        '*/api/documents/:id/validate',
        () => HttpResponse.json({ code: 'document_not_reviewable', details: { status: 'APPROVED' } }, { status: 409 }),
        { once: true },
      ),
    );
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.clear(screen.getByLabelText('Razem brutto'));
    await user.type(screen.getByLabelText('Razem brutto'), '3221.25');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));

    expect((await screen.findAllByText('Dokument zmienił się w międzyczasie')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    // The typed correction is still there.
    expect(screen.getByLabelText('Razem brutto')).toHaveValue('3221.25');
  });

  it('approves with the version the person saw when the confirmation opened', async () => {
    const bodies = captureBodies('approve');
    const { user, queryClient } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    const seen = record(IDS.uncertainPdf).version;
    await user.click(screen.getByRole('button', { name: 'Zatwierdź' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić niepotwierdzone dane?' });

    // Behind the dialog the document changes and the view (with no edits) follows it.
    record(IDS.uncertainPdf).version = seen + 1;
    await queryClient.invalidateQueries({ queryKey: queryKeys.documents.detail(IDS.uncertainPdf) });
    await waitFor(() => {
      expect(within(screen.getByLabelText('Informacje o dokumencie')).getByText(String(seen + 1))).toBeInTheDocument();
    });

    await user.click(within(dialog).getByRole('button', { name: 'Zatwierdź' }));
    expect((await screen.findAllByText('Dokument zmienił się w międzyczasie')).length).toBeGreaterThan(0);
    expect(bodies).toEqual([{ version: seen }]);
    expect(record(IDS.uncertainPdf).status).toBe('NEEDS_REVIEW');
  });

  it('changes the type with the version the person saw when the dialog opened', async () => {
    const bodies = captureBodies('reclassify');
    const { user, queryClient } = renderApp(`/documents/${IDS.unknown}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    const seen = record(IDS.unknown).version;
    await user.click(screen.getByRole('button', { name: 'Zmień typ' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zmienić typ dokumentu?' });

    record(IDS.unknown).version = seen + 1;
    await queryClient.invalidateQueries({ queryKey: queryKeys.documents.detail(IDS.unknown) });
    await waitFor(() => {
      expect(within(screen.getByLabelText('Informacje o dokumencie')).getByText(String(seen + 1))).toBeInTheDocument();
    });

    await user.click(within(dialog).getByRole('radio', { name: /Faktura/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Zmień typ' }));
    expect((await screen.findAllByText('Dokument zmienił się w międzyczasie')).length).toBeGreaterThan(0);
    expect(bodies).toEqual([{ version: seen, docType: 'invoice' }]);
    expect(record(IDS.unknown).docType).toBe('unknown');
  });

  it.each([
    ['the type is now needed', 409, 'document_type_required'],
    ['the document is gone from the scope', 404, 'document_not_found'],
  ])('opens no approval dialog when %s (validate answers %s %s)', async (_name, status, code) => {
    server.use(http.post('*/api/documents/:id/validate', () => HttpResponse.json({ code }, { status }), { once: true }));
    const { user } = renderApp(`/documents/${IDS.ruleFailedPdf}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    await user.clear(screen.getByLabelText('Razem brutto'));
    await user.type(screen.getByLabelText('Razem brutto'), '3221.25');
    await user.click(screen.getByRole('button', { name: 'Popraw i zatwierdź' }));

    expect((await screen.findAllByText('Dokument zmienił się w międzyczasie')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByLabelText('Razem brutto')).toHaveValue('3221.25');
  });

  it('says in the decision bar what retrying a stuck document does when it is the only action', async () => {
    useWideLayout();
    const originalNow = mockDb.options.now;
    mockDb.options.now = () => new Date('2026-11-23T11:30:00Z');
    onTestFinished(() => {
      mockDb.options.now = originalNow;
    });
    renderApp(`/documents/${IDS.classifiedScan}`, { user: ADMIN });
    await findPageHeading('invoice-image-0000-scan.jpg');
    const bar = screen.getByRole('region', { name: 'Decyzja' });
    expect(within(bar).getByText('Ponów, aby zlecić zatrzymany etap jeszcze raz. Inne decyzje będą możliwe po przetworzeniu dokumentu.')).toBeInTheDocument();
  });

  it('rejects with the version the person saw when the dialog opened', async () => {
    const { user, queryClient } = renderApp(`/documents/${IDS.unknown}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    await user.click(screen.getByRole('button', { name: 'Odrzuć' }));
    const dialog = await screen.findByRole('dialog', { name: 'Odrzucić dokument?' });

    // Behind the dialog the document changes and the view refetches it.
    const newer = record(IDS.unknown).version + 1;
    record(IDS.unknown).version = newer;
    await queryClient.invalidateQueries({ queryKey: queryKeys.documents.detail(IDS.unknown) });
    await waitFor(() => {
      expect(within(screen.getByLabelText('Informacje o dokumencie')).getByText(String(newer))).toBeInTheDocument();
    });

    await user.selectOptions(within(dialog).getByLabelText('Powód'), 'duplicate');
    await user.click(within(dialog).getByRole('button', { name: 'Odrzuć dokument' }));
    // The change is caught as a conflict instead of being rejected unseen.
    expect((await screen.findAllByText('Dokument zmienił się w międzyczasie')).length).toBeGreaterThan(0);
    expect(record(IDS.unknown).status).toBe('NEEDS_REVIEW');
  });
});
