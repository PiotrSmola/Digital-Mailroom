import { describe, expect, it } from 'vitest';

import { RECORD_CODES } from '../api/enums';
import { ApiError } from '../api/errors';
import { enumLabel, errorMessage, fieldErrorMessage, findingMessage, formatFindingParams, groupedNip, recordCodeLabel, vatRateLabel } from './codes';
import i18n, { changeLanguage, LANGUAGES } from './i18n';

const normalise = (text: string) => text.replace(/\s/g, ' ');

describe('enum labels', () => {
  it('follow the language', async () => {
    expect(enumLabel('DocumentStatus', 'NEEDS_REVIEW')).toBe('Do sprawdzenia');
    await changeLanguage('en');
    expect(enumLabel('DocumentStatus', 'NEEDS_REVIEW')).toBe('Needs review');
  });

  it('VAT rate codes become readable', () => {
    expect(vatRateLabel('0 KR')).toBe('0% (kraj)');
    expect(vatRateLabel('99')).toBe('99');
  });
});

describe('errorMessage', () => {
  it('translates the code of an ApiError', () => {
    expect(errorMessage(new ApiError({ status: 409, code: 'document_version_conflict' }))).toMatch(/zmienił się/);
  });

  it('says when the next sign-in attempt is accepted (429 retryAfter)', async () => {
    const limited = (retryAfter?: number) =>
      errorMessage(new ApiError({ status: 429, code: 'too_many_requests', details: retryAfter ? { retryAfter } : {} }));
    expect(limited()).toBe('Za dużo nieudanych prób logowania. Odczekaj chwilę i spróbuj ponownie.');
    expect(limited(45)).toMatch(/za 45 s.$/);
    expect(limited(840)).toMatch(/za 14 min.$/);
    await changeLanguage('en');
    expect(limited(61)).toMatch(/in 2 min.$/);
  });

  it('gives anything else the generic message', () => {
    expect(errorMessage(new Error('boom'))).toBe('Serwer zwrócił nieoczekiwaną odpowiedź. Spróbuj ponownie.');
  });

  it('translates Pydantic field error types, with a fallback', () => {
    expect(fieldErrorMessage('missing')).toBe('To pole jest wymagane.');
    expect(fieldErrorMessage('some_new_type')).toBe('Niepoprawna wartość.');
  });
});

describe('finding sentences', () => {
  it('tells a supplier without approved invoices from a changed account, with the accounts approved earlier', () => {
    const account = '61109010140000071219812874';
    const previous = '62248980712084818733301700';
    expect(findingMessage({ code: 'new_supplier_account', kind: null, params: { account } }, 'pl')).toBe(
      'Ten kontrahent nie ma jeszcze zatwierdzonych faktur, więc rachunku 61 1090 1014 0000 0712 1981 2874 nie ma z czym porównać. Jego kolejne faktury będą porównywane z tym rachunkiem.',
    );
    const changed = findingMessage({ code: 'bank_account_changed', kind: null, params: { account, known_accounts: `${previous},${previous.replace('6', '7')}` } }, 'pl');
    expect(changed).toBe(
      'Rachunek 61 1090 1014 0000 0712 1981 2874 różni się od rachunków z zatwierdzonych wcześniej faktur tego kontrahenta: 62 2489 8071 2084 8187 3330 1700, 72 2489 8071 2084 8187 3330 1700. Przed zatwierdzeniem potwierdź zmianę u kontrahenta.',
    );
    expect(findingMessage({ code: 'bank_account_changed', kind: null, params: { account, known_accounts: previous } }, 'en'))
      .toContain("this supplier's earlier approved invoices");
  });

  it('says whose account or name it is, with the NIPs grouped', () => {
    const account = '61109010140000071219812874';
    expect(findingMessage({ code: 'bank_account_other_seller', kind: null, params: { account, known_nips: '3779358054,1596970473' } }, 'pl')).toBe(
      'Rachunek 61 1090 1014 0000 0712 1981 2874 widnieje na zatwierdzonych wcześniej fakturach innego kontrahenta (NIP 377-935-80-54, 159-697-04-73). Upewnij się, że faktura jest prawdziwa, zanim ją zatwierdzisz.',
    );
    expect(findingMessage({ code: 'seller_name_other_nip', kind: null, params: { name: 'Ubezpieczenia Budzyń S.A.', known_nips: '3779358054' } }, 'pl')).toBe(
      'Kontrahent „Ubezpieczenia Budzyń S.A.” występuje na zatwierdzonych wcześniej fakturach z innym NIP (377-935-80-54). Upewnij się, że to ta sama firma, zanim zatwierdzisz fakturę.',
    );
    expect(findingMessage({ code: 'seller_name_other_nip', kind: null, params: { name: 'Budzyń', known_nips: '3779358054' } }, 'en')).toBe(
      'The seller “Budzyń” appears on earlier approved invoices under another NIP (377-935-80-54). Make sure it is the same company before approving.',
    );
    // A NIP elsewhere is grouped too; anything that is not 10 digits stays as written.
    expect(findingMessage({ code: 'seller_nip', kind: 'checksum', params: { nip: '1234567890' } }, 'pl')).toContain('123-456-78-90');
    expect(groupedNip('PL123')).toBe('PL123');
  });

  it('never says an earlier approval was made by a person', () => {
    for (const language of LANGUAGES) {
      for (const code of ['bank_account_changed', 'new_supplier_account', 'bank_account_other_seller', 'seller_name_other_nip'] as const) {
        const sentence = findingMessage({ code, kind: null, params: { account: '61109010140000071219812874', known_accounts: '62248980712084818733301700', known_nips: '3779358054', name: 'X' } }, language);
        expect(sentence).not.toMatch(/przez osob|osobę|człowie|by a person|human|confirmed by/i);
      }
    }
  });

  it('names the allowed request kinds, categories and urgencies by their labels, in quotes', () => {
    expect(findingMessage({ code: 'request_kind', kind: 'not_allowed', params: { request_kind: 'transfer', allowed: 'access_extension,date_change,other' } }, 'pl'))
      .toBe('Rodzaj wniosku „transfer” nie jest obsługiwany. Dozwolone rodzaje: „Przedłużenie dostępu”, „Zmiana terminu”, „Inny wniosek”.');
    expect(findingMessage({ code: 'email_category', kind: 'not_allowed', params: { category: 'spam', allowed: 'enrolment,payments' } }, 'en'))
      .toBe('Email category “spam” is not supported. Allowed categories: “Enrolment”, “Payments”.');
    expect(findingMessage({ code: 'email_urgency', kind: 'not_allowed', params: { urgency: 'asap', allowed: 'low,normal,high' } }, 'pl'))
      .toBe('Poziom pilności „asap” nie jest obsługiwany. Dozwolone poziomy: „Niska”, „Zwykła”, „Wysoka”.');
  });

  it('labels the codes inside record data, keeping an unknown value as written', () => {
    expect(recordCodeLabel('requestKind', 'date_change', 'pl')).toBe('Zmiana terminu');
    expect(recordCodeLabel('emailCategory', 'enrolment', 'en')).toBe('Enrolment');
    expect(recordCodeLabel('urgency', 'high', 'pl')).toBe('Wysoka');
    expect(recordCodeLabel('urgency', 'whenever', 'pl')).toBe('whenever');
  });

  it.each(LANGUAGES)('has a label for every record code in %s', (language) => {
    const missing = Object.entries(RECORD_CODES).flatMap(([family, values]) =>
      values.filter((value) => !i18n.exists(`recordCodes.${family}.${value}`, { ns: 'contract', lng: language, fallbackLng: false })),
    );
    expect(missing).toEqual([]);
  });
  it('formats amounts and fills the sentence of (code, kind)', () => {
    const message = findingMessage({ code: 'totals', kind: 'gross_mismatch', params: { value: '3212.25', expected: '3221.25' } }, 'pl');
    expect(normalise(message)).toBe('Suma brutto 3212,25 zł nie równa się sumie netto i VAT (oczekiwano 3221,25 zł).');
  });

  it('formats dates and VAT rates', () => {
    expect(normalise(findingMessage({ code: 'due_date', kind: 'before_issue_date', params: { due_date: '2026-06-10', issue_date: '2026-10-06' } }, 'en'))).toBe(
      'The due date 10 Jun 2026 is before the issue date 6 Oct 2026.',
    );
    expect(findingMessage({ code: 'rate_totals', kind: 'duplicate_rate', params: { rate: 'zw' } }, 'pl')).toBe(
      'Stawka zw. (zwolnione) występuje w podsumowaniu więcej niż raz.',
    );
  });

  it('names an unsupported variant and the file element', () => {
    const message = findingMessage(
      { code: 'unsupported_variant', kind: 'correction', params: { reason: 'correction', element: 'Fa/RodzajFaktury', value: 'KOR' } },
      'pl',
    );
    expect(message).toBe(
      'To faktura korygująca: takich faktur system nie odczytuje automatycznie. Wpisz dane ręcznie albo odrzuć dokument. Element pliku: Fa/RodzajFaktury = KOR.',
    );
  });

  it('translates the document type of no_extractor_for_type', () => {
    expect(findingMessage({ code: 'no_extractor_for_type', kind: null, params: { doc_type: 'customer_email' } }, 'en')).toBe(
      'There is no automatic data reading for “Customer e-mail” yet.',
    );
  });

  it('falls back to the rule name for an unknown combination', () => {
    expect(findingMessage({ code: 'totals', kind: 'checksum', params: {} }, 'pl')).toBe('Reguła „Sumy faktury” zgłosiła uwagę.');
  });

  it('leaves params it does not know as they are and spaces lists', () => {
    expect(formatFindingParams({ code: 'line_positions', params: { positions: '1,3,2', other: 'x' } }, 'pl')).toEqual({
      positions: '1, 3, 2',
      other: 'x',
    });
  });
});
