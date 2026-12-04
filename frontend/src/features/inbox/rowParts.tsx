// Pieces shared by the table rows and the cards: the file icon, the facts of a row as
// display text, and the "New" marker.
import { File, FileCode, FileImage, FileText, Mail, type LucideIcon } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { Badge } from '../../components/ui/Badge';
import { cn } from '../../components/ui/cn';
import { enumLabel } from '../../lib/codes';
import { formatAmount, formatDateTime } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { Row, RowMark } from './useLiveRows';

type FileKind = 'pdf' | 'image' | 'xml' | 'email' | 'other';

function kindOf(contentTypeOrName: string): FileKind {
  const value = contentTypeOrName.toLowerCase();
  if (value === 'application/pdf' || value.endsWith('.pdf')) return 'pdf';
  if (value.startsWith('image/') || /\.(jpe?g|png)$/.test(value)) return 'image';
  if (value.includes('xml')) return 'xml';
  if (value === 'message/rfc822' || value.endsWith('.eml')) return 'email';
  return 'other';
}

const FILE_ICONS: Record<FileKind, LucideIcon> = {
  pdf: FileText,
  image: FileImage,
  xml: FileCode,
  email: Mail,
  other: File,
};

/**
 * The kind of file as an icon (decorative: the name and type are in the text), from a
 * content type or, before upload, the file name.
 */
export function FileKindIcon({ contentType, className }: { contentType: string; className?: string }) {
  const { [kindOf(contentType)]: Icon } = FILE_ICONS;
  return <Icon aria-hidden="true" className={cn('size-5 shrink-0 text-fg-muted', className)} />;
}

/** A value with its role for screen readers ("Seller: Biuro Kosiec"); on screen the value alone. */
export interface RoleText {
  role: string;
  text: string;
}

/**
 * Display texts of one row, already formatted for the current language. Who the document
 * is from and its reference depend on the type (`Document.summary`): an invoice's seller
 * and number, an e-mail's sender and subject, a trainee and their trainee number.
 */
export function useRowText() {
  const { t } = useTranslation(['inbox', 'contract']);
  const language = currentLanguage();
  return (row: Row) => {
    const summary = row.summary;
    const name = summary?.counterpartyName ?? null;
    const reference = summary?.reference ?? null;
    let counterparty: RoleText | null;
    let number: RoleText | null;
    switch (row.docType) {
      case 'customer_email':
        counterparty = name ? { role: t('list.roles.sender'), text: name } : null;
        number = reference ? { role: t('list.roles.subject'), text: reference } : null;
        break;
      case 'trainee_request':
        counterparty = name ? { role: t('list.roles.trainee'), text: name } : null;
        number = reference ? { role: '', text: t('list.traineeNumber', { number: reference }) } : null;
        break;
      default:
        counterparty = name ? { role: t('list.roles.seller'), text: name } : null;
        number = reference ? { role: '', text: t('list.number', { number: reference }) } : null;
    }
    return {
      docType: row.docType ? enumLabel('DocType', row.docType) : t('list.unclassified'),
      department: row.department ? enumLabel('Department', row.department) : t('list.noDepartment'),
      counterparty,
      number,
      gross: summary?.totalGross ? formatAmount(summary.totalGross, language, summary.currency ?? 'PLN') : null,
      received: formatDateTime(row.receivedAt, language),
    };
  };
}

/** A value with its role read first by screen readers (the column header is neutral). */
export function WithRole({ value }: { value: RoleText }) {
  return (
    <>
      {value.role ? <span className="sr-only">{value.role}: </span> : null}
      {value.text}
    </>
  );
}

/** A missing value: a dash on screen, words for screen readers. */
export function NoValue() {
  const { t } = useTranslation('inbox');
  return (
    <>
      <span aria-hidden="true" className="text-fg-muted">
        —
      </span>
      <span className="sr-only">{t('list.none')}</span>
    </>
  );
}

export function NewMarker({ mark }: { mark: RowMark | undefined }) {
  const { t } = useTranslation('inbox');
  if (mark !== 'new') return null;
  return (
    <Badge tone="info" className="ml-2 py-0 text-xs">
      {t('list.new')}
    </Badge>
  );
}

/** Background of a row that just appeared or changed; fades back when the mark ends. */
export function markClasses(mark: RowMark | undefined): string {
  return cn('transition-[background-color] duration-1000', mark ? 'bg-accent-subtle' : undefined);
}
