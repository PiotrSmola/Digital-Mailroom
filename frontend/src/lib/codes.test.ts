import { describe, expect, it } from 'vitest';

import { ApiError } from '../api/errors';
import { enumLabel, errorMessage, fieldErrorMessage, findingMessage, formatFindingParams, vatRateLabel } from './codes';
import { changeLanguage } from './i18n';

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
  it('distinguishes a first bank account from a change and shows the previous accounts', () => {
    const account = '61109010140000071219812874';
    const previous = '62248980712084818733301700';
    expect(findingMessage({ code: 'new_bank_account', kind: null, params: { account, known_accounts: '' } }, 'pl'))
      .toContain(`Sprawdź rachunek ${account}`);
    const comparison = findingMessage({ code: 'new_bank_account', kind: null, params: { account, known_accounts: previous } }, 'pl');
    expect(comparison).toContain(account);
    expect(comparison).toContain(previous);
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
