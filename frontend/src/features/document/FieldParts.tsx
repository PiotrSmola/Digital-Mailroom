// The pieces every invoice field is made of: its state (icon + text), the sentences of the
// rules that failed for it, and the labelled control or value.
import { CircleAlert, CircleX, PencilLine } from 'lucide-react';
import { useId, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import type { FieldState } from '../../api/enums';
import { cn } from '../../components/ui/cn';
import type { FieldControlProps } from '../../components/ui/Field';
import { FIELD_STATE_STYLE, TONE_CLASSES, TONE_TEXT } from '../../components/ui/tones';
import { enumLabel, findingMessage } from '../../lib/codes';
import { currentLanguage } from '../../lib/i18n';
import type { DetailFindingFragment } from './documentDetail.generated';
import type { FieldInfo } from './fieldStates';

/**
 * The state of a field as an icon and a word. Confirmed fields stay quiet (muted text):
 * attention goes to the fields that need a person.
 */
export function FieldStateTag({ state, id, className }: { state: FieldState; id?: string; className?: string }) {
  const { t } = useTranslation('contract');
  const { tone, icon: Icon } = FIELD_STATE_STYLE[state];
  const quiet = state === 'confirmed';
  return (
    <span
      id={id}
      title={t(`fieldStateHint.${state}`)}
      className={cn(
        'inline-flex items-center gap-1 text-[0.8125rem] leading-5 font-medium whitespace-nowrap',
        quiet ? 'text-fg-muted' : TONE_TEXT[tone],
        className,
      )}
    >
      <Icon aria-hidden="true" className={cn('size-3.5 shrink-0', TONE_TEXT[tone])} />
      {enumLabel('FieldState', state)}
    </span>
  );
}

/** One failed rule as a sentence, in a quiet danger frame (distinct from a typing error). */
export function FindingMessage({ finding, id, className }: { finding: DetailFindingFragment; id?: string; className?: string }) {
  useTranslation('contract');
  return (
    <p id={id} className={cn('flex items-start gap-2 rounded-md border px-3 py-2 text-sm', TONE_CLASSES.danger, className)}>
      <CircleX aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
      <span className="text-fg">{findingMessage(finding, currentLanguage())}</span>
    </p>
  );
}

interface InvoiceFieldProps {
  label: string;
  /** State and failed rules of the value as extraction read it (none for typed-in rows). */
  info?: FieldInfo;
  /** A typing error (already translated). */
  error?: string;
  /** Help under the control, e.g. a computed sum. */
  hint?: ReactNode;
  /** The value extraction read, when the person changed it (already formatted). */
  changedFrom?: string | null;
  required?: boolean;
  className?: string;
  children: (control: FieldControlProps) => ReactNode;
}

/**
 * An editable field: label and state on one line, the control, then what is known about
 * the value. The state, the rule sentences, the change note, the hint and the error all
 * describe the control (`aria-describedby`), so a screen reader hears them with it.
 */
export function InvoiceField({ label, info, error, hint, changedFrom, required, className, children }: InvoiceFieldProps) {
  const { t } = useTranslation('document');
  const id = `field-${useId()}`;
  const ids = {
    state: info ? `${id}-state` : undefined,
    findings: info?.findings.map((_, index) => `${id}-finding-${String(index)}`) ?? [],
    changed: changedFrom !== undefined ? `${id}-changed` : undefined,
    hint: hint ? `${id}-hint` : undefined,
    error: error ? `${id}-error` : undefined,
  };
  const describedBy = [ids.state, ...ids.findings, ids.changed, ids.hint, ids.error].filter(Boolean).join(' ') || undefined;
  return (
    <div className={cn('flex min-w-0 flex-col gap-1.5', className)}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <label htmlFor={id} className="text-sm font-medium text-fg">
          {label}
          {required ? null : <span className="font-normal text-fg-muted"> {t('form.optional')}</span>}
        </label>
        {info ? <FieldStateTag state={info.state} id={ids.state} /> : null}
      </div>
      {children({
        id,
        'aria-describedby': describedBy,
        'aria-invalid': error ? true : undefined,
        'aria-required': required ? true : undefined,
      })}
      {info?.findings.map((finding, index) => (
        <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} id={ids.findings[index]} />
      ))}
      {changedFrom !== undefined ? <ChangedNote id={ids.changed} from={changedFrom} /> : null}
      {hint ? (
        <p id={ids.hint} className="text-sm text-fg-muted">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={ids.error} className="flex items-start gap-1.5 text-sm text-danger">
          <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>{error}</span>
        </p>
      ) : null}
    </div>
  );
}

/** "Changed; read: <value>" under a field the person (or a reviewer before) corrected. */
export function ChangedNote({ from, id, approved = false }: { from: string | null; id?: string; approved?: boolean }) {
  const { t } = useTranslation('document');
  return (
    <p id={id} className="flex items-start gap-1.5 text-sm text-fg-muted">
      <PencilLine aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-accent" />
      <span>
        {approved ? t('form.corrected') : t('form.changed')}{' '}
        {from === null ? t('form.readEmpty') : t('form.readValue', { value: from })}
      </span>
    </p>
  );
}

interface ViewFieldProps {
  label: string;
  value: string | null;
  info?: FieldInfo;
  /** The value extraction read, when the approved one differs (already formatted). */
  correctedFrom?: string | null;
  wide?: boolean;
  /** Monospaced digits for numbers people compare digit by digit (NIP, account). */
  numeric?: boolean;
}

/** A read-only field: a term and its value in a description list. */
export function ViewField({ label, value, info, correctedFrom, wide, numeric }: ViewFieldProps) {
  const { t } = useTranslation('document');
  return (
    <div className={cn('flex min-w-0 flex-col gap-1', wide && '@lg:col-span-2')}>
      <dt className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm text-fg-muted">
        <span>{label}</span>
        {info ? <FieldStateTag state={info.state} /> : null}
      </dt>
      <dd className="flex flex-col gap-1.5">
        <span className={cn('break-words text-fg', numeric && 'tabular-nums', value === null && 'text-fg-muted')}>
          {value ?? t('form.empty')}
        </span>
        {info?.findings.map((finding) => (
          <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} />
        ))}
        {correctedFrom !== undefined ? <ChangedNote from={correctedFrom} approved /> : null}
      </dd>
    </div>
  );
}
