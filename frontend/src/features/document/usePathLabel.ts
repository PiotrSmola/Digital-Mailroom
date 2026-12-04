import { useTranslation } from 'react-i18next';

import type { DocType } from '../../api/enums';
import type { FieldKey } from './fields';
import { pathSegments } from './fieldStates';

type SectionKey = 'seller' | 'buyer' | 'payment';

/** The fields of trainee requests and customer e-mails (`record.*` in the document namespace). */
export const RECORD_FIELDS = [
  'fullName',
  'traineeNumber',
  'courseCode',
  'requestKind',
  'justification',
  'requestDate',
  'sender',
  'subject',
  'category',
  'urgency',
  'summary',
] as const;
export type RecordField = (typeof RECORD_FIELDS)[number];

const isRecordField = (key: unknown): key is RecordField => (RECORD_FIELDS as readonly unknown[]).includes(key);

/**
 * A readable name for a contract path, by the document's type. Invoices:
 * `seller.nip` -> "Sprzedawca: NIP", `lines[1].netValue` -> "Pozycja 2: wartość netto",
 * `totalGross` -> "Razem brutto". Trainee requests and e-mails: `courseCode` -> "Kod kursu".
 * A path the panel does not know is shown as it is, never as a translation key.
 */
export function usePathLabel(docType: DocType | null = 'invoice'): (path: string) => string {
  const { t, i18n } = useTranslation('document');
  const known = (key: string) => i18n.exists(key, { ns: 'document' });
  const record = (key: unknown): string | null => (isRecordField(key) ? t(`record.${key}`) : null);
  return (path) => {
    const segments = pathSegments(path);
    const [head, second, third] = segments;
    if (docType !== null && docType !== 'invoice') return record(head) ?? path;
    const field = (key: unknown) => {
      const name = String(key);
      return known(`fields.${name}`) ? t(`fields.${name as FieldKey}`) : record(key) ?? name;
    };
    if (head === 'lines' && typeof second === 'number') {
      const row = t('lines.title', { position: second + 1 });
      return third === undefined ? row : `${row}: ${field(third)}`;
    }
    if (head === 'lines') return t('sections.lines');
    if (head === 'rateTotals' && typeof second === 'number') {
      const row = t('rates.row', { n: second + 1 });
      return third === undefined ? row : `${row}: ${field(third)}`;
    }
    if (head === 'rateTotals') return t('sections.rates');
    if ((head === 'seller' || head === 'buyer') && second !== undefined) {
      return `${t(`sections.${head as SectionKey}`)}: ${field(second)}`;
    }
    if (head === 'payment' && second !== undefined) return field(second);
    return field(head);
  };
}
