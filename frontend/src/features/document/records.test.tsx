// Trainee requests and customer e-mails on the document page (fixtures 15 and 16): every
// field by its label, codes as their labels, dates in the reader's language, the state of
// each field and the failed rule at its field, as in the invoice view; and the field
// named in the summary of the checks, never a translation key.
import { renderHook, screen, within } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';

import { AppProviders } from '../../app/AppProviders';
import i18n from '../../lib/i18n';
import { createTestQueryClient, findPageHeading, renderApp } from '../../test/render';
import { mockDb } from '../../test/server';
import { usePathLabel } from './usePathLabel';

const TRAINEE = '9f5bd7c8-b157-598e-9878-1903948df7c0';
const EMAIL = '64676837-4fd5-53d5-be9b-029f43e1ef7c';

/** The value and the state tag of the field labelled `label` in the data view. */
function field(label: string): HTMLElement {
  const term = screen.getAllByText(label, { selector: 'dt span' })[0];
  if (!term) throw new Error(`no field ${label}`);
  return term.closest('div') as HTMLElement;
}

async function openData(id: string, name: string) {
  const rendered = renderApp(`/documents/${id}`);
  await findPageHeading(name);
  await rendered.user.click(screen.getByRole('tab', { name: /Dane/ }));
  return rendered;
}

describe('a trainee request', () => {
  it('shows each field with its state, the request kind as a label and the date in Polish', async () => {
    await openData(TRAINEE, 'trainee_request-pdf-0002.pdf');
    expect(field('Imię i nazwisko')).toHaveTextContent('Justyna Majewska');
    expect(field('Imię i nazwisko')).toHaveTextContent('Potwierdzone');
    expect(field('Rodzaj wniosku')).toHaveTextContent('Zmiana terminu');
    expect(field('Rodzaj wniosku')).not.toHaveTextContent('date_change');
    expect(field('Rodzaj wniosku')).toHaveTextContent('Ocena automatyczna');
    expect(field('Data wniosku')).toHaveTextContent('22 paź 2026');
    expect(field('Data wniosku')).not.toHaveTextContent('2026-10-22');
  });

  it('puts the failed registry rule at the course code, with its state, and names the field in the summary', async () => {
    await openData(TRAINEE, 'trainee_request-pdf-0002.pdf');
    const course = field('Kod kursu');
    expect(course).toHaveTextContent('KAD-410');
    expect(course).toHaveTextContent('Niezgodne z regułą');
    expect(within(course).getByText(/nie jest zapisany na kurs KAD-410/)).toBeInTheDocument();

    const summary = screen.getByRole('region', { name: 'Wynik sprawdzenia' });
    expect(within(summary).getByText('Kod kursu', { selector: 'span' })).toBeInTheDocument();
    expect(summary).not.toHaveTextContent('fields.');
  });

  it('reads in English too', async () => {
    await i18n.changeLanguage('en');
    const { user } = renderApp(`/documents/${TRAINEE}`);
    await findPageHeading('trainee_request-pdf-0002.pdf');
    await user.click(screen.getByRole('tab', { name: /Data/ }));
    expect(screen.getByText('Date change')).toBeInTheDocument();
    expect(screen.getByText(/22 Oct 2026|Oct 22, 2026/)).toBeInTheDocument();
  });
});

describe('a customer e-mail', () => {
  it('labels the category and urgency, and puts the address rule at the sender', async () => {
    await openData(EMAIL, 'customer_email-eml-0002.eml');
    expect(field('Kategoria')).toHaveTextContent('Płatności');
    expect(field('Pilność')).toHaveTextContent('Wysoka');
    expect(field('Pilność')).not.toHaveTextContent('high');
    const sender = field('Nadawca');
    expect(sender).toHaveTextContent('joanna.jankowska@mail');
    expect(sender).toHaveTextContent('Niezgodne z regułą');
    expect(within(sender).getByText(/Adres e-mail nadawcy joanna\.jankowska@mail jest nieprawidłowy/)).toBeInTheDocument();
    expect(field('Temat')).toHaveTextContent('Potwierdzone');
  });

  it('names an unknown category in quotes and the allowed ones by their labels', async () => {
    const email = mockDb.find(EMAIL);
    if (!email?.extracted || !('category' in email.extracted)) throw new Error('no e-mail data');
    email.extracted.category = 'spam';
    email.findings.unshift({
      code: 'email_category',
      kind: 'not_allowed',
      field: 'category',
      passed: false,
      params: { category: 'spam', allowed: 'enrolment,payments,other' },
      stage: 'validate',
    });
    await openData(EMAIL, 'customer_email-eml-0002.eml');
    // The value as written (not a known code), and the rule's sentence at the field.
    expect(field('Kategoria')).toHaveTextContent('spam');
    expect(
      within(field('Kategoria')).getByText(
        'Kategoria wiadomości „spam” nie jest obsługiwana. Dozwolone kategorie: „Zapisy na kurs”, „Płatności”, „Inna sprawa”.',
      ),
    ).toBeInTheDocument();
  });
});

describe('usePathLabel', () => {
  const wrapper = ({ children }: { children: ReactNode }) => <AppProviders queryClient={createTestQueryClient()}>{children}</AppProviders>;

  it('names record fields by the document type, and invoice paths as before', () => {
    const { result: trainee } = renderHook(() => usePathLabel('trainee_request'), { wrapper });
    expect(trainee.current('courseCode')).toBe('Kod kursu');
    expect(trainee.current('traineeNumber')).toBe('Numer kursanta');
    const { result: email } = renderHook(() => usePathLabel('customer_email'), { wrapper });
    expect(email.current('sender')).toBe('Nadawca');
    const { result: invoice } = renderHook(() => usePathLabel('invoice'), { wrapper });
    expect(invoice.current('seller.nip')).toBe('Sprzedawca: NIP');
    expect(invoice.current('lines[1].netValue')).toBe('Pozycja 2: Wartość netto');
  });

  it('never shows a translation key for a path it does not know', () => {
    const { result } = renderHook(() => usePathLabel('trainee_request'), { wrapper });
    expect(result.current('somethingNew')).toBe('somethingNew');
    const { result: invoice } = renderHook(() => usePathLabel('invoice'), { wrapper });
    expect(invoice.current('courseCode')).toBe('Kod kursu');
    expect(invoice.current('mystery')).toBe('mystery');
  });
});
