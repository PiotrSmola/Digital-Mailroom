import { useTranslation } from 'react-i18next';

import type { FieldKey } from './fields';
import { pathSegments } from './fieldStates';

type SectionKey = 'seller' | 'buyer' | 'payment';

/**
 * A readable name for a contract path: `seller.nip` -> "Sprzedawca: NIP",
 * `lines[1].netValue` -> "Pozycja 2: wartość netto", `totalGross` -> "Razem brutto".
 */
export function usePathLabel(): (path: string) => string {
  const { t } = useTranslation('document');
  return (path) => {
    const segments = pathSegments(path);
    const [head, second, third] = segments;
    const field = (key: unknown) => t(`fields.${String(key) as FieldKey}`);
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
