// The data of a trainee request or a customer e-mail, read-only: each field with its state,
// the rules that failed for it (as in the invoice view), codes as their labels and dates
// in the reader's language.
import { useTranslation } from 'react-i18next';

import type { RecordCodeFamily } from '../../api/enums';
import { recordCodeLabel } from '../../lib/codes';
import { formatDate } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailCustomerEmailFragment, DetailTraineeRequestFragment } from './documentDetail.generated';
import { ViewField } from './FieldParts';
import type { FindingIndex } from './fieldStates';
import type { RecordField } from './usePathLabel';

type Data = DetailCustomerEmailFragment | DetailTraineeRequestFragment;

interface RowSpec {
  key: RecordField;
  /** How the value is shown: as written, a date, or a code with its label. */
  kind: 'text' | 'date' | RecordCodeFamily;
  /** Long text: the full width of the grid. */
  wide?: boolean;
  numeric?: boolean;
}

const TRAINEE_ROWS: readonly RowSpec[] = [
  { key: 'fullName', kind: 'text' },
  { key: 'traineeNumber', kind: 'text', numeric: true },
  { key: 'courseCode', kind: 'text' },
  { key: 'requestKind', kind: 'requestKind' },
  { key: 'requestDate', kind: 'date' },
  { key: 'justification', kind: 'text', wide: true },
];

const EMAIL_ROWS: readonly RowSpec[] = [
  { key: 'sender', kind: 'text' },
  { key: 'subject', kind: 'text' },
  { key: 'category', kind: 'emailCategory' },
  { key: 'urgency', kind: 'urgency' },
  { key: 'summary', kind: 'text', wide: true },
];

export function OtherDocumentData({ data, index }: { data: Data; index: FindingIndex }) {
  const { t } = useTranslation(['document', 'contract']);
  const language = currentLanguage();
  const rows = data.__typename === 'TraineeRequest' ? TRAINEE_ROWS : EMAIL_ROWS;
  const values = data as unknown as Partial<Record<RecordField, string | null>>;

  const display = (spec: RowSpec, value: string | null | undefined): string | null => {
    if (value === null || value === undefined || value === '') return null;
    if (spec.kind === 'text') return value;
    if (spec.kind === 'date') return formatDate(value, language);
    return recordCodeLabel(spec.kind, value, language);
  };

  return (
    <div className="@container rounded-lg border border-border bg-surface p-4">
      <dl className="grid grid-cols-1 gap-x-5 gap-y-4 @lg:grid-cols-2">
        {rows.map((spec) => {
          const info = index.field(spec.key);
          return (
            <ViewField
              key={spec.key}
              label={t(`record.${spec.key}`)}
              value={display(spec, values[spec.key])}
              info={info}
              // A rule's sentence needs the whole width to stay readable.
              wide={spec.wide === true || (info?.findings.length ?? 0) > 0}
              numeric={spec.numeric}
              multiline={spec.wide}
            />
          );
        })}
      </dl>
    </div>
  );
}
