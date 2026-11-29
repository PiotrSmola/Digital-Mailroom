import { useTranslation } from 'react-i18next';

import type { DetailCustomerEmailFragment, DetailTraineeRequestFragment } from './documentDetail.generated';

type Data = DetailCustomerEmailFragment | DetailTraineeRequestFragment;
type Row = readonly [label: string, value: string | null];

export function OtherDocumentData({ data }: { data: Data }) {
  const { t } = useTranslation('document');
  const rows: readonly Row[] = data.__typename === 'TraineeRequest'
    ? [
        [t('record.fullName'), data.fullName],
        [t('record.traineeNumber'), data.traineeNumber],
        [t('record.courseCode'), data.courseCode],
        [t('record.requestKind'), data.requestKind],
        [t('record.justification'), data.justification],
        [t('record.requestDate'), data.requestDate],
      ]
    : [
        [t('record.sender'), data.sender],
        [t('record.subject'), data.subject],
        [t('record.category'), data.category],
        [t('record.urgency'), data.urgency],
        [t('record.summary'), data.summary],
      ];

  return (
    <dl className="grid gap-4 rounded-lg border border-border bg-surface p-4 sm:grid-cols-2">
      {rows.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-sm text-fg-muted">{label}</dt>
          <dd className="whitespace-pre-wrap break-words">{value ?? '—'}</dd>
        </div>
      ))}
    </dl>
  );
}
