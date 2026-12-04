// What the document page says around a decision: why there is no data (by status first,
// then by type), the supplier's first-account note only while a decision is still to come,
// and what reclassifying into another department does to the assignment (D5).
import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import i18n from '../../lib/i18n';
import { ACCOUNTING_REVIEWER, ADMIN, findPageHeading, renderApp } from '../../test/render';
import { mockDb } from '../../test/server';
import { noDataText } from './DocumentDetail';

const RULE_FAILED_PDF = '0b8c4aff-1755-571b-afbf-a413d22621a7';
const UNKNOWN = 'd8af4877-7fed-5590-bc22-8229935d8a32';

describe('why there is no data', () => {
  const t = i18n.getFixedT('pl', 'document');
  const text = (status: string, docType: string | null) => noDataText({ status, docType } as never, t);

  it('says "still on its way" while the pipeline works, whatever the type', () => {
    for (const status of ['RECEIVED', 'TEXT_READY', 'CLASSIFIED', 'EXTRACTED']) {
      expect(text(status, 'trainee_request')).toBe('Dane pojawią się po ich odczytaniu.');
    }
  });

  it('says "rejected without data" for a rejected document of any type', () => {
    expect(text('REJECTED', 'customer_email')).toBe('Dokument odrzucono bez odczytanych danych.');
    expect(text('REJECTED', 'unknown')).toBe('Dokument odrzucono bez odczytanych danych.');
  });

  it('in review, by type', () => {
    expect(text('NEEDS_REVIEW', 'unknown')).toMatch(/^Typu dokumentu nie rozpoznano/);
    expect(text('NEEDS_REVIEW', 'trainee_request')).toMatch(/^Nie odczytano danych z tego dokumentu/);
    expect(text('FAILED', 'invoice')).toMatch(/^Danych nie odczytano, bo przetwarzanie zatrzymało się/);
  });
});

describe("the supplier's first account", () => {
  it('is noted while the invoice waits for a decision', async () => {
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    expect(screen.getAllByText(/nie ma jeszcze zatwierdzonych faktur/).length).toBeGreaterThan(0);
  });

  it('is not noted on an approved invoice (no future tense after the decision)', async () => {
    mockDb.approve(ADMIN, RULE_FAILED_PDF, { version: 5 });
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));
    expect(screen.queryByText(/nie ma jeszcze zatwierdzonych faktur/)).not.toBeInTheDocument();
  });
});

describe('reclassifying an assigned review', () => {
  it('says the assignee and due date go when the type moves it to another department', async () => {
    mockDb.assignReview(ADMIN, RULE_FAILED_PDF, { assignmentVersion: 1, assigneeId: ACCOUNTING_REVIEWER.id, dueOn: '2026-12-31' });
    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('button', { name: 'Zmień typ' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zmienić typ dokumentu?' });
    const note = /Przypisanie i termin weryfikacji zostaną usunięte/;
    // Still an invoice: the same department, the assignment stays.
    expect(within(dialog).queryByText(note)).not.toBeInTheDocument();
    await user.click(within(dialog).getByRole('radio', { name: /Wiadomość od klienta/ }));
    expect(within(dialog).getByText(note)).toBeInTheDocument();
  });

  it('says nothing about an assignment that does not exist', async () => {
    const { user } = renderApp(`/documents/${UNKNOWN}`);
    await findPageHeading('zdjecie-dokumentu.jpg');
    await user.click(screen.getByRole('button', { name: 'Zmień typ' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zmienić typ dokumentu?' });
    await user.click(within(dialog).getByRole('radio', { name: /Faktura/ }));
    expect(within(dialog).queryByText(/Przypisanie i termin weryfikacji zostaną usunięte/)).not.toBeInTheDocument();
  });
});

describe('several supplier findings on one invoice', () => {
  it("shows another seller's account as a failure and the first-account note as information, both at the account", async () => {
    const document = mockDb.find(RULE_FAILED_PDF);
    if (!document) throw new Error('no fixture 06');
    const otherSeller = {
      code: 'bank_account_other_seller' as const,
      kind: null,
      field: 'payment.bankAccount',
      passed: false,
      params: { account: '62248980712084818733301700', known_nips: '3779358054' },
      stage: 'validate' as const,
    };
    document.findings.push(otherSeller);
    const state = document.fieldStates.find((entry) => entry.path === 'payment.bankAccount');
    if (!state) throw new Error('no state for the account');
    Object.assign(state, { state: 'rule_failed', basis: 'rule', rule: 'bank_account_other_seller', findings: [otherSeller] });

    const { user } = renderApp(`/documents/${RULE_FAILED_PDF}`);
    await findPageHeading('invoice-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Dane/ }));

    // At the field: the failure (danger) first, then the note (info); both describe the control.
    const account = screen.getByLabelText(/Numer rachunku/);
    expect(account).toHaveAccessibleDescription(/Niezgodne z regułą.*innego kontrahenta \(NIP 377-935-80-54\).*nie ma jeszcze zatwierdzonych faktur/);
    // In the summary: the failure as a field card, the note as an information notice.
    const summary = screen.getByRole('region', { name: 'Wynik sprawdzenia' });
    expect(within(summary).getByText('Numer rachunku', { selector: 'span' })).toBeInTheDocument();
    expect(within(summary).getByText(/innego kontrahenta/)).toBeInTheDocument();
    expect(within(summary).getByText(/nie ma jeszcze zatwierdzonych faktur/)).toBeInTheDocument();
    expect(within(summary).getByText(/niezgodności z regułami|niezgodność z regułą/)).toHaveTextContent('2');

    // Approving asks first, with the failure in the list and the note under it.
    await user.click(screen.getByRole('button', { name: 'Zatwierdź' }));
    const dialog = await screen.findByRole('dialog', { name: 'Zatwierdzić mimo uwag?' });
    expect(within(dialog).getByText(/innego kontrahenta/)).toBeInTheDocument();
    expect(within(dialog).getByText(/nie ma jeszcze zatwierdzonych faktur/)).toBeInTheDocument();
    expect(within(dialog).getByText(/potwierdzasz ten rachunek/)).toBeInTheDocument();
  });
});
