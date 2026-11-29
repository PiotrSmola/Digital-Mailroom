// The invoice read-only (approved, exported, or still being processed): the same sections
// as the form, as description lists, with each field's state, the rules that failed for
// it, and what a reviewer corrected.
import { Fragment, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { vatRateLabel } from '../../lib/codes';
import { currentLanguage } from '../../lib/i18n';
import type { DetailInvoiceFragment } from './documentDetail.generated';
import { FindingMessage, ViewField } from './FieldParts';
import {
  formatFieldValue,
  INVOICE_FIELDS,
  LINE_FIELDS,
  PARTY_FIELDS,
  PAYMENT_FIELDS,
  RATE_FIELDS,
  TOTAL_FIELDS,
  type FieldSpec,
} from './fields';
import type { FindingIndex } from './fieldStates';
import { SectionHeading } from './SectionHeading';
import { valueAt } from './valueAt';

interface InvoiceViewProps {
  /** The data shown (`final ?? extracted`). */
  invoice: DetailInvoiceFragment;
  /** What extraction read, for the values a reviewer corrected. */
  extracted: DetailInvoiceFragment | null;
  correctedFields: readonly string[];
  index: FindingIndex;
}

const DL_GRID = 'grid grid-cols-1 gap-x-5 gap-y-4 @lg:grid-cols-2';

export function InvoiceView({ invoice, extracted, correctedFields, index }: InvoiceViewProps) {
  const { t } = useTranslation('document');
  const language = currentLanguage();
  const labels = { paid: t('payment.paid'), unpaid: t('payment.unpaid') };
  const corrected = new Set(correctedFields);

  const field = (spec: FieldSpec, path: string, label?: string) => (
    <ViewField
      key={path}
      label={label ?? t(`fields.${spec.key}`)}
      value={formatFieldValue(spec.kind, valueAt(invoice, path), language, labels)}
      info={index.field(path)}
      correctedFrom={
        corrected.has(path) ? formatFieldValue(spec.kind, valueAt(extracted, path), language, labels) : undefined
      }
      wide={spec.wide}
      numeric={spec.kind === 'nip' || spec.kind === 'bankAccount' || spec.kind === 'amount' || spec.kind === 'decimal'}
    />
  );

  const section = (id: string, title: string, children: ReactNode, containerPath?: string) => (
    <section aria-labelledby={id} className="flex flex-col gap-4 border-t border-border pt-5 first:border-t-0 first:pt-0">
      <SectionHeading id={id} level={3}>
        {title}
      </SectionHeading>
      {containerPath
        ? index.at(containerPath).map((finding) => <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} />)
        : null}
      {children}
    </section>
  );

  return (
    <div className="@container flex flex-col gap-6">
      {section(
        'view-invoice',
        t('sections.invoice'),
        <dl className={DL_GRID}>
          {INVOICE_FIELDS.map((spec) => field(spec, spec.key))}
          {field({ key: 'currency', kind: 'text' }, 'currency')}
        </dl>,
      )}
      {(['seller', 'buyer'] as const).map((party) => (
        <Fragment key={party}>
          {section(`view-${party}`, t(`sections.${party}`), <dl className={DL_GRID}>{PARTY_FIELDS.map((spec) => field(spec, `${party}.${spec.key}`))}</dl>)}
        </Fragment>
      ))}
      {section(
        'view-lines',
        t('sections.lines'),
        <ol className="flex flex-col gap-3">
          {invoice.lines.map((line, row) => (
            <li key={`${String(line.position)}-${String(row)}`} className="flex flex-col gap-3 rounded-lg border border-border p-4">
              <h4 className="font-semibold text-fg">{t('lines.title', { position: line.position })}</h4>
              {index.at(`lines[${String(row)}]`).map((finding) => (
                <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} />
              ))}
              <dl className="grid grid-cols-1 gap-x-5 gap-y-3 @md:grid-cols-2 @2xl:grid-cols-3">
                {LINE_FIELDS.filter((spec) => spec.key !== 'position').map((spec) =>
                  field({ ...spec, wide: false }, `lines[${String(row)}].${spec.key}`),
                )}
              </dl>
            </li>
          ))}
        </ol>,
        'lines',
      )}
      {section(
        'view-rates',
        t('sections.rates'),
        <>
          <ol className="flex flex-col gap-3">
            {invoice.rateTotals.map((total, row) => (
              <li key={`${total.rate}-${String(row)}`} className="flex flex-col gap-3 rounded-lg border border-border p-4">
                <h4 className="font-semibold text-fg">{t('rates.title', { rate: vatRateLabel(total.rate, language) })}</h4>
                {index.at(`rateTotals[${String(row)}]`).map((finding) => (
                  <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} />
                ))}
                <dl className="grid grid-cols-1 gap-x-5 gap-y-3 @md:grid-cols-2">
                  {RATE_FIELDS.filter((spec) => spec.key !== 'rate').map((spec) => field(spec, `rateTotals[${String(row)}].${spec.key}`))}
                </dl>
              </li>
            ))}
          </ol>
          <dl className={DL_GRID}>{field({ key: 'exemptionBasis', kind: 'text', wide: true }, 'exemptionBasis')}</dl>
        </>,
        'rateTotals',
      )}
      {section(
        'view-totals',
        t('sections.totals'),
        <dl className="grid grid-cols-1 gap-x-5 gap-y-4 @md:grid-cols-3">{TOTAL_FIELDS.map((spec) => field(spec, spec.key))}</dl>,
      )}
      {section(
        'view-payment',
        t('sections.payment'),
        <dl className={DL_GRID}>{PAYMENT_FIELDS.map((spec) => field(spec, `payment.${spec.key}`))}</dl>,
      )}
    </div>
  );
}
