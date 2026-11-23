import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { markDocumentRemoved } from '../../api/liveUpdates';
import { queryKeys } from '../../api/queryKeys';
import { ACCOUNTING_REVIEWER, findPageHeading, renderApp } from '../../test/render';
import { mockDb, server } from '../../test/server';

const IDS = {
  uncertainPdf: '90f3bbaf-7dc6-5bd7-a45e-56d29ef32cb7',
  ruleFailedPdf: '0b8c4aff-1755-571b-afbf-a413d22621a7',
  approvedXml: '64e6edc2-5074-5ab3-91c8-9326a11db732',
  approvedCorrected: '5c8bd453-994e-58ee-845d-b32095d28fd9',
  failedScan: '7b929e10-06ee-5210-a735-6bea687998e3',
  correctionXml: 'bfeb2176-de27-5eb3-bef3-dfc9f02c68aa',
  unknown: 'd8af4877-7fed-5590-bc22-8229935d8a32',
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

describe('DocumentPage', () => {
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
    expect(screen.getByLabelText('Numer faktury')).toHaveAccessibleDescription(/Niepotwierdzone/);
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
    expect(within(dialog).getByText(/Poprawione dane przechodzą wszystkie kontrole bez uwag \(13\)/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Zatwierdź z poprawkami' }));

    expect(await screen.findByText('Zatwierdzono dokument')).toBeInTheDocument();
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

  it('approves as read without a confirmation when no rule failed', async () => {
    const { user } = renderApp(`/documents/${IDS.uncertainPdf}`);
    await findPageHeading('invoice-pdf-0000.pdf');
    await user.click(screen.getByRole('button', { name: 'Zatwierdź' }));
    expect(await screen.findByText('Zatwierdzono dokument')).toBeInTheDocument();
    expect(mockDb.find(IDS.uncertainPdf)?.review?.correctedFields).toEqual([]);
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
    expect(await screen.findByText('Odrzucono dokument')).toBeInTheDocument();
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
    expect(await screen.findByText('Zmieniono typ dokumentu')).toBeInTheDocument();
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
    expect((await screen.findAllByText(/Dokument zmienił się w międzyczasie/)).length).toBeGreaterThan(0);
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
