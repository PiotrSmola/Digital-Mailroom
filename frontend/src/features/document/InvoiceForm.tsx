// The editable invoice (approve with corrections): every field with its state and the
// rules that failed for it, lines and VAT rate rows that can be added and removed, and
// exact sums as hints. The form state lives in DocumentDetail (FormProvider), so switching
// tabs or layouts never loses what the person typed.
import { Plus, Trash2 } from 'lucide-react';
import type { ReactNode } from 'react';
import { Controller, get, useFieldArray, useFormContext, useWatch, type FieldPath } from 'react-hook-form';
import { useTranslation } from 'react-i18next';

import { PAYMENT_FORMS, VAT_RATES } from '../../api/types';
import { Button } from '../../components/ui/Button';
import { cn } from '../../components/ui/cn';
import { Input, Select, type FieldControlProps } from '../../components/ui/Field';
import { fieldErrorMessage, paymentFormLabel, validationMessage, vatRateLabel } from '../../lib/codes';
import { formatAmount } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailInvoiceFragment } from './documentDetail.generated';
import { FindingMessage, InvoiceField } from './FieldParts';
import {
  formatFieldValue,
  INVOICE_FIELDS,
  LINE_FIELDS,
  PARTY_FIELDS,
  PAYMENT_FIELDS,
  RATE_FIELDS,
  TOTAL_FIELDS,
  type FieldKind,
  type FieldSpec,
} from './fields';
import type { FindingIndex } from './fieldStates';
import {
  emptyLine,
  emptyRateTotal,
  normalizeBankAccount,
  normalizeDecimal,
  normalizeNip,
  sumAmounts,
  toCents,
  type InvoiceFormValues,
} from './invoiceModel';
import { SectionHeading } from './SectionHeading';
import { valueAt } from './valueAt';

type Name = FieldPath<InvoiceFormValues>;

function asText(value: unknown): string {
  if (typeof value === 'string') return value;
  return typeof value === 'number' || typeof value === 'boolean' ? String(value) : '';
}

/** Whether a typed value still says the same as the value extraction read. */
function sameValue(kind: FieldKind, typed: unknown, read: unknown): boolean {
  const readText = asText(read);
  if (kind === 'paid') return Boolean(typed) === Boolean(read);
  const text = asText(typed);
  switch (kind) {
    case 'amount':
    case 'decimal': {
      const a = normalizeDecimal(text);
      if (a === readText) return true;
      const ca = toCents(a);
      return ca !== null && ca === toCents(readText);
    }
    case 'nip':
      return normalizeNip(text) === readText;
    case 'bankAccount':
      return normalizeBankAccount(text) === readText;
    case 'country':
      return text.trim().toUpperCase() === (readText || 'PL');
    default:
      return text.trim() === readText;
  }
}

interface FormContext {
  index: FindingIndex;
  /** What extraction read; null when there is nothing (typed in by hand). */
  extracted: DetailInvoiceFragment | null;
  values: InvoiceFormValues;
}

interface FieldProps extends FormContext {
  spec: FieldSpec;
  /** React Hook Form name (`lines.0.netValue`). */
  name: string;
  /** Contract path of the value as extraction read it (`lines[0].netValue`), null for a new row. */
  path: string | null;
  label?: string;
  hint?: ReactNode;
}

function FormFieldControl({ spec, name, path, label, hint, index, extracted, values }: FieldProps) {
  const { t } = useTranslation('document');
  const { register, control, formState } = useFormContext<InvoiceFormValues>();
  const language = currentLanguage();
  const formName = name as Name;
  const fieldError: { message?: string } | undefined = get(formState.errors, name);
  const message = fieldError?.message;
  const error = !message
    ? undefined
    : message.startsWith('server:')
      ? fieldErrorMessage(message.slice('server:'.length))
      : validationMessage(message);
  const info = path ? index.field(path) : undefined;
  const typed: unknown = valueAt(values, name.split('.').map((part) => (/^\d+$/.test(part) ? Number(part) : part)));
  const read: unknown = path && extracted ? valueAt(extracted, path) : undefined;
  const labels = { paid: t('payment.paid'), unpaid: t('payment.unpaid') };
  const changedFrom =
    path && extracted && !sameValue(spec.kind, typed, read)
      ? formatFieldValue(spec.kind, read, language, labels)
      : undefined;

  const renderControl = (controlProps: FieldControlProps) => {
    const common = { ...controlProps, className: 'tabular-nums' };
    switch (spec.kind) {
      case 'date':
        return <Input type="date" {...common} {...register(formName)} />;
      case 'amount':
      case 'decimal':
        return <Input inputMode="decimal" autoComplete="off" spellCheck={false} {...common} {...register(formName)} />;
      case 'position':
        return <Input inputMode="numeric" autoComplete="off" {...common} {...register(formName)} />;
      case 'nip':
      case 'bankAccount':
        return <Input inputMode="numeric" autoComplete="off" spellCheck={false} {...common} {...register(formName)} />;
      case 'country':
        return <Input autoComplete="off" spellCheck={false} maxLength={2} {...common} className="uppercase" {...register(formName)} />;
      case 'vatRate':
        return (
          <Select {...controlProps} {...register(formName)}>
            <option value="">{t('form.chooseRate')}</option>
            {VAT_RATES.map((rate) => (
              <option key={rate} value={rate}>
                {vatRateLabel(rate, language)}
              </option>
            ))}
          </Select>
        );
      case 'paymentForm':
        return (
          <Select {...controlProps} {...register(formName)}>
            <option value="">{t('form.notGiven')}</option>
            {PAYMENT_FORMS.map((form) => (
              <option key={form} value={form}>
                {paymentFormLabel(form)}
              </option>
            ))}
          </Select>
        );
      case 'paid':
        return (
          <Controller
            control={control}
            name={formName}
            render={({ field }) => (
              <Select
                {...controlProps}
                name={field.name}
                ref={field.ref}
                onBlur={field.onBlur}
                value={field.value ? 'true' : 'false'}
                onChange={(event) => {
                  field.onChange(event.target.value === 'true');
                }}
              >
                <option value="false">{labels.unpaid}</option>
                <option value="true">{labels.paid}</option>
              </Select>
            )}
          />
        );
      default:
        return <Input autoComplete="off" {...controlProps} {...register(formName)} />;
    }
  };

  return (
    <InvoiceField
      label={label ?? t(`fields.${spec.key}`)}
      info={info}
      error={error}
      hint={hint}
      changedFrom={changedFrom}
      required={spec.required}
      className={cn(spec.wide && '@lg:col-span-2')}
    >
      {renderControl}
    </InvoiceField>
  );
}

/** The number shown for a line: its typed position, or its place in the list while empty. */
function lineNumber(values: InvoiceFormValues, row: number): string {
  const position = values.lines[row]?.position.trim();
  return position === undefined || position === '' ? String(row + 1) : position;
}

const GRID = 'grid grid-cols-1 gap-x-5 gap-y-4 @lg:grid-cols-2';

function Section({ id, title, children, findings }: { id: string; title: string; children: ReactNode; findings?: ReactNode }) {
  return (
    <section aria-labelledby={id} className="flex flex-col gap-4 border-t border-border pt-5 first:border-t-0 first:pt-0">
      <SectionHeading id={id} level={3}>
        {title}
      </SectionHeading>
      {findings}
      {children}
    </section>
  );
}

function ContainerFindings({ index, path }: { index: FindingIndex; path: string | null }) {
  if (path === null) return null;
  const findings = index.at(path);
  if (findings.length === 0) return null;
  return (
    <div className="flex flex-col gap-2">
      {findings.map((finding) => (
        <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} />
      ))}
    </div>
  );
}

function LinesSection(context: FormContext) {
  const { t } = useTranslation('document');
  const { control } = useFormContext<InvoiceFormValues>();
  const { fields, append, remove } = useFieldArray({ control, name: 'lines' });
  const { values } = context;
  const nextPosition = () => {
    const positions = values.lines.map((line) => Number.parseInt(line.position, 10)).filter(Number.isFinite);
    return (positions.length ? Math.max(...positions) : 0) + 1;
  };
  return (
    <Section id="form-lines" title={t('sections.lines')} findings={<ContainerFindings index={context.index} path="lines" />}>
      <ol className="flex flex-col gap-4">
        {fields.map((field, row) => {
          const origin = values.lines[row]?.origin ?? null;
          const legendId = `line-${field.id}`;
          return (
            <li key={field.id}>
              <fieldset aria-labelledby={legendId} className="flex flex-col gap-4 rounded-lg border border-border p-4">
                <div className="flex items-center justify-between gap-3">
                  <h4 id={legendId} className="font-semibold text-fg">
                    {t('lines.title', { position: lineNumber(values, row) })}
                    {origin === null ? <span className="ml-2 text-sm font-normal text-fg-muted">{t('form.addedByHand')}</span> : null}
                  </h4>
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={Trash2}
                    disabled={fields.length <= 1}
                    onClick={() => {
                      remove(row);
                    }}
                  >
                    {t('lines.remove')}
                    <span className="sr-only"> {t('lines.title', { position: lineNumber(values, row) })}</span>
                  </Button>
                </div>
                <ContainerFindings index={context.index} path={origin === null ? null : `lines[${String(origin)}]`} />
                {LINE_FIELDS.filter((spec) => spec.wide).map((spec) => (
                  <FormFieldControl
                    key={spec.key}
                    {...context}
                    spec={spec}
                    name={`lines.${String(row)}.${spec.key}`}
                    path={origin === null ? null : `lines[${String(origin)}].${spec.key}`}
                  />
                ))}
                <div className="grid grid-cols-1 gap-x-5 gap-y-4 @md:grid-cols-2 @2xl:grid-cols-3">
                  {LINE_FIELDS.filter((spec) => !spec.wide).map((spec) => (
                    <FormFieldControl
                      key={spec.key}
                      {...context}
                      spec={spec}
                      name={`lines.${String(row)}.${spec.key}`}
                      path={origin === null ? null : `lines[${String(origin)}].${spec.key}`}
                    />
                  ))}
                </div>
              </fieldset>
            </li>
          );
        })}
      </ol>
      <Button
        icon={Plus}
        className="self-start"
        onClick={() => {
          append(emptyLine(nextPosition()), { shouldFocus: true, focusName: `lines.${String(fields.length)}.name` });
        }}
      >
        {t('lines.add')}
      </Button>
    </Section>
  );
}

function RatesSection(context: FormContext) {
  const { t } = useTranslation('document');
  const { control } = useFormContext<InvoiceFormValues>();
  const { fields, append, remove } = useFieldArray({ control, name: 'rateTotals' });
  const { values } = context;
  const language = currentLanguage();
  return (
    <Section id="form-rates" title={t('sections.rates')} findings={<ContainerFindings index={context.index} path="rateTotals" />}>
      <ol className="flex flex-col gap-4">
        {fields.map((field, row) => {
          const origin = values.rateTotals[row]?.origin ?? null;
          const rate = values.rateTotals[row]?.rate ?? '';
          const legendId = `rate-${field.id}`;
          const linesSum = rate
            ? sumAmounts(values.lines.filter((line) => line.vatRate === rate).map((line) => line.netValue))
            : null;
          const title = rate ? t('rates.title', { rate: vatRateLabel(rate, language) }) : t('rates.row', { n: row + 1 });
          return (
            <li key={field.id}>
              <fieldset aria-labelledby={legendId} className="flex flex-col gap-4 rounded-lg border border-border p-4">
                <div className="flex items-center justify-between gap-3">
                  <h4 id={legendId} className="font-semibold text-fg">
                    {title}
                  </h4>
                  <Button
                    variant="ghost"
                    size="sm"
                    icon={Trash2}
                    disabled={fields.length <= 1}
                    onClick={() => {
                      remove(row);
                    }}
                  >
                    {t('rates.remove')}
                    <span className="sr-only"> {title}</span>
                  </Button>
                </div>
                <ContainerFindings index={context.index} path={origin === null ? null : `rateTotals[${String(origin)}]`} />
                <div className="grid grid-cols-1 gap-x-5 gap-y-4 @md:grid-cols-3">
                  {RATE_FIELDS.map((spec) => (
                    <FormFieldControl
                      key={spec.key}
                      {...context}
                      spec={spec}
                      name={`rateTotals.${String(row)}.${spec.key}`}
                      path={origin === null ? null : `rateTotals[${String(origin)}].${spec.key}`}
                      hint={
                        spec.key === 'net' && linesSum !== null && rate
                          ? t('hints.linesNet', { amount: formatAmount(linesSum, language) })
                          : undefined
                      }
                    />
                  ))}
                </div>
              </fieldset>
            </li>
          );
        })}
      </ol>
      <Button
        icon={Plus}
        className="self-start"
        onClick={() => {
          append(emptyRateTotal(), { shouldFocus: true, focusName: `rateTotals.${String(fields.length)}.rate` });
        }}
      >
        {t('rates.add')}
      </Button>
      <div className={GRID}>
        <FormFieldControl
          {...context}
          spec={{ key: 'exemptionBasis', kind: 'text', wide: true }}
          name="exemptionBasis"
          path="exemptionBasis"
        />
      </div>
    </Section>
  );
}

interface InvoiceFormProps {
  index: FindingIndex;
  extracted: DetailInvoiceFragment | null;
}

/** The whole invoice as form sections. Lives inside a FormProvider of InvoiceFormValues. */
export function InvoiceForm({ index, extracted }: InvoiceFormProps) {
  const { t } = useTranslation('document');
  const { control } = useFormContext<InvoiceFormValues>();
  const values = useWatch({ control }) as InvoiceFormValues;
  const language = currentLanguage();
  const context: FormContext = { index, extracted, values };

  const ratesNet = sumAmounts(values.rateTotals.map((total) => total.net));
  const ratesVat = sumAmounts(values.rateTotals.map((total) => total.vat));
  const gross = sumAmounts([values.totalNet, values.totalVat]);
  const totalHints: Record<string, string | undefined> = {
    totalNet: ratesNet === null ? undefined : t('hints.ratesNet', { amount: formatAmount(ratesNet, language) }),
    totalVat: ratesVat === null ? undefined : t('hints.ratesVat', { amount: formatAmount(ratesVat, language) }),
    totalGross: gross === null ? undefined : t('hints.netPlusVat', { amount: formatAmount(gross, language) }),
  };

  return (
    <div className="@container flex flex-col gap-6">
      <Section id="form-invoice" title={t('sections.invoice')}>
        <div className={GRID}>
          {INVOICE_FIELDS.map((spec) => (
            <FormFieldControl key={spec.key} {...context} spec={spec} name={spec.key} path={spec.key} />
          ))}
          {/* Fixed by the contract (PLN only): read-only, but focusable, so its state and the
              hint are announced like any other field's. */}
          <InvoiceField label={t('fields.currency')} info={index.field('currency')} hint={t('hints.currency')} required>
            {(controlProps) => (
              <Input
                {...controlProps}
                aria-required={undefined}
                readOnly
                value="PLN"
                className="cursor-default border-dashed bg-surface-muted text-fg-muted"
              />
            )}
          </InvoiceField>
        </div>
      </Section>

      {(['seller', 'buyer'] as const).map((party) => (
        <Section key={party} id={`form-${party}`} title={t(`sections.${party}`)}>
          <div className={GRID}>
            {PARTY_FIELDS.map((spec) => (
              <FormFieldControl key={spec.key} {...context} spec={spec} name={`${party}.${spec.key}`} path={`${party}.${spec.key}`} />
            ))}
          </div>
        </Section>
      ))}

      <LinesSection {...context} />
      <RatesSection {...context} />

      <Section id="form-totals" title={t('sections.totals')}>
        <div className={GRID}>
          {TOTAL_FIELDS.map((spec) => (
            <FormFieldControl key={spec.key} {...context} spec={spec} name={spec.key} path={spec.key} hint={totalHints[spec.key]} />
          ))}
        </div>
      </Section>

      <Section id="form-payment" title={t('sections.payment')}>
        <div className={GRID}>
          {PAYMENT_FIELDS.map((spec) => (
            <FormFieldControl
              key={spec.key}
              {...context}
              spec={spec}
              name={`payment.${spec.key}`}
              path={`payment.${spec.key}`}
            />
          ))}
        </div>
      </Section>
    </div>
  );
}
