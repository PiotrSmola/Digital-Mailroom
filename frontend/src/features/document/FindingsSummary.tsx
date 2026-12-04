// The result of the automatic checks at a glance, above the data: how many rules failed or
// held, how many fields are in each state, the reasons that concern the whole document,
// and the field problems with a way to jump to each field.
import { CircleCheck, CircleX } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { FIELD_STATES, type DocType } from '../../api/enums';
import { cn } from '../../components/ui/cn';
import { Notice } from '../../components/ui/Notice';
import { linkClasses } from '../../components/ui/styles';
import { TONE_TEXT } from '../../components/ui/tones';
import { findingMessage } from '../../lib/codes';
import { currentLanguage } from '../../lib/i18n';
import { FieldStateTag } from './FieldParts';
import type { FindingIndex } from './fieldStates';
import { SectionHeading } from './SectionHeading';
import { usePathLabel } from './usePathLabel';

interface FindingsSummaryProps {
  index: FindingIndex;
  /** Whose results: the automatic reading, or the data a person approved (`finalFindings`). */
  target?: 'extracted' | 'final';
  /** Moves focus to the field at a contract path (editable form only). */
  onGoToField?: (path: string) => void;
  /** The document type: names the fields of the findings (invoice paths, or `record.*`). */
  docType?: DocType | null;
}

export function FindingsSummary({ index, target = 'extracted', onGoToField, docType = 'invoice' }: FindingsSummaryProps) {
  const { t } = useTranslation('document');
  const pathLabel = usePathLabel(docType);
  const language = currentLanguage();
  const fieldFindings = index.failed.filter((finding) => finding.field);
  const ruleFailures = index.failed.filter((finding) => finding.stage === 'validate').length;
  const hasChecks = ruleFailures > 0 || index.passedCount > 0;
  const hasStates = Object.keys(index.stateCounts).length > 0;
  if (!hasChecks && !hasStates && index.document.length === 0 && index.notes.length === 0) return null;
  const headingId = 'findings-summary-heading';

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3 rounded-lg border border-border bg-surface p-4">
      <SectionHeading id={headingId} level={3}>
        {target === 'final' ? t('summary.finalTitle') : t('summary.title')}
      </SectionHeading>

      {hasChecks || hasStates ? (
        <ul className="flex flex-wrap gap-x-5 gap-y-1.5 text-sm">
          {ruleFailures > 0 ? (
            <li className={cn('inline-flex items-center gap-1.5 font-medium', TONE_TEXT.danger)}>
              <CircleX aria-hidden="true" className="size-4 shrink-0" />
              {t('summary.failed', { count: ruleFailures })}
            </li>
          ) : null}
          {index.passedCount > 0 ? (
            <li className="inline-flex items-center gap-1.5 text-fg">
              <CircleCheck aria-hidden="true" className={cn('size-4 shrink-0', TONE_TEXT.success)} />
              {t('summary.passed', { count: index.passedCount })}
            </li>
          ) : null}
          {FIELD_STATES.filter((state) => index.stateCounts[state]).map((state) => (
            <li key={state} className="inline-flex items-center gap-1.5 text-fg">
              <FieldStateTag state={state} />
              <span className="tabular-nums">{t('summary.fields', { count: index.stateCounts[state] ?? 0 })}</span>
            </li>
          ))}
        </ul>
      ) : null}

      {index.document.map((finding) => (
        <Notice key={`${finding.code}-${finding.kind ?? ''}`} tone="warning">
          {findingMessage(finding, language)}
        </Notice>
      ))}

      {/* Informational: nothing to fix, but worth knowing before approving. */}
      {index.notes.map((finding) => (
        <Notice key={`${finding.code}-${finding.field ?? ''}`} tone="info">
          {findingMessage(finding, language)}
        </Notice>
      ))}

      {fieldFindings.length > 0 ? (
        <ul className="flex flex-col gap-2">
          {fieldFindings.map((finding) => {
            const field = finding.field ?? '';
            return (
              <li
                key={`${finding.code}-${finding.kind ?? ''}-${field}`}
                className="flex flex-col gap-1 rounded-md border border-danger-border bg-danger-subtle px-3 py-2 text-sm"
              >
                <span className="font-semibold text-fg">{pathLabel(field)}</span>
                <span className="text-fg">{findingMessage(finding, language)}</span>
                {onGoToField ? (
                  <button
                    type="button"
                    className={linkClasses({ standalone: true, className: 'min-h-10 self-start text-sm' })}
                    onClick={() => {
                      onGoToField(field);
                    }}
                  >
                    {t('summary.goToField')}
                    <span className="sr-only">: {pathLabel(field)}</span>
                  </button>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
