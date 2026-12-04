// The pieces every invoice field is made of: its state (icon + text), the sentences of the
// rules that failed for it, and the labelled control or value.
import { CircleAlert, CircleX, Info, PencilLine } from 'lucide-react';
import { useId, useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import type { FieldState } from '../../api/enums';
import { cn } from '../../components/ui/cn';
import type { FieldControlProps } from '../../components/ui/Field';
import { FIELD_STATE_STYLE, TONE_CLASSES, TONE_TEXT, type Tone } from '../../components/ui/tones';
import { enumLabel, findingMessage } from '../../lib/codes';
import { currentLanguage } from '../../lib/i18n';
import type { DetailFindingFragment } from './documentDetail.generated';
import type { FieldInfo } from './fieldStates';

/**
 * What a confirmed state rests on, as a sentence (contract 1.2): the KSeF XML, the
 * document text, or the check that vouched for the value. Null when there is nothing to say.
 */
export function useEvidence(info: Pick<FieldInfo, 'state' | 'basis' | 'rule'> | undefined): string | null {
  const { t } = useTranslation('contract');
  if (info?.state !== 'confirmed' || info.basis === null) return null;
  if (info.basis === 'rule') {
    return info.rule ? t('fieldStateBasisHint.rule', { rule: enumLabel('FindingCode', info.rule) }) : null;
  }
  return t(`fieldStateBasisHint.${info.basis}`);
}

interface FieldStateTagProps {
  state: FieldState;
  /** What a confirmed state rests on (`useEvidence`): the hover hint and part of the tag's text. */
  evidence?: string | null;
  /** Another tone than the state's own, e.g. amber where every remaining problem is a warning. */
  tone?: Tone;
  /** Makes the tag a toggle that shows the evidence (`controls`: the id of the note it opens). */
  toggle?: { expanded: boolean; controls: string; onToggle: () => void };
  id?: string;
  className?: string;
}

/**
 * The state of a field as an icon and a word. Confirmed fields stay quiet (muted text):
 * attention goes to the fields that need a person. The evidence of a confirmed value is
 * the tag's hover hint and part of its accessible text; on screen it shows on demand
 * (`EvidenceNote`), so the form does not grow a line per field.
 */
export function FieldStateTag({ state, evidence = null, tone, toggle, id, className }: FieldStateTagProps) {
  const { t } = useTranslation('contract');
  const style = FIELD_STATE_STYLE[state];
  const Icon = style.icon;
  const shownTone = tone ?? style.tone;
  const quiet = state === 'confirmed';
  const classes = cn(
    'inline-flex items-center gap-1 text-[0.8125rem] leading-5 font-medium whitespace-nowrap',
    quiet ? 'text-fg-muted' : TONE_TEXT[shownTone],
    className,
  );
  const interactive = toggle !== undefined && evidence !== null;
  const content = (
    <>
      <Icon aria-hidden="true" className={cn('size-3.5 shrink-0', TONE_TEXT[shownTone])} />
      <span className={cn(interactive && 'underline decoration-dotted decoration-1 underline-offset-[3px]')}>
        {enumLabel('FieldState', state)}
      </span>
      {evidence ? <span className="sr-only">. {evidence}</span> : null}
    </>
  );
  const title = evidence ?? t(`fieldStateHint.${state}`);
  if (interactive) {
    return (
      <button
        type="button"
        id={id}
        title={title}
        aria-expanded={toggle.expanded}
        aria-controls={toggle.controls}
        onClick={toggle.onToggle}
        // A 24 px target without moving the line the tag sits on.
        className={cn(classes, '-my-0.5 min-h-6 cursor-pointer rounded-sm hover:text-fg')}
      >
        {content}
      </button>
    );
  }
  return (
    <span id={id} title={title} className={classes}>
      {content}
    </span>
  );
}

/**
 * Where a confirmed value was found, as a quiet line. `echo`: screen readers already hear
 * it with the state tag of the focused control, so the line is hidden from them.
 */
function EvidenceNote({ id, text, echo = false, className }: { id?: string; text: string; echo?: boolean; className?: string }) {
  return (
    <p id={id} aria-hidden={echo ? true : undefined} className={cn('text-sm text-fg-muted', className)}>
      {text}
    </p>
  );
}

/**
 * One finding as a sentence: a failed rule in a quiet danger frame (distinct from a typing
 * error), or an informational one (`new_supplier_account`) in the calm info tone.
 */
export function FindingMessage({
  finding,
  id,
  className,
  tone = 'danger',
}: {
  finding: DetailFindingFragment;
  id?: string;
  className?: string;
  tone?: 'danger' | 'info';
}) {
  useTranslation('contract');
  const Icon = tone === 'info' ? Info : CircleX;
  return (
    <p id={id} className={cn('flex items-start gap-2 rounded-md border px-3 py-2 text-sm', TONE_CLASSES[tone], className)}>
      <Icon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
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
  const evidence = useEvidence(info);
  const id = `field-${useId()}`;
  const ids = {
    state: info?.state ? `${id}-state` : undefined,
    findings: info?.findings.map((_, index) => `${id}-finding-${String(index)}`) ?? [],
    notes: info?.notes.map((_, index) => `${id}-note-${String(index)}`) ?? [],
    changed: changedFrom !== undefined ? `${id}-changed` : undefined,
    hint: hint ? `${id}-hint` : undefined,
    error: error ? `${id}-error` : undefined,
  };
  const describedBy = [ids.state, ...ids.findings, ...ids.notes, ids.changed, ids.hint, ids.error].filter(Boolean).join(' ') || undefined;
  return (
    <div className={cn('group/field flex min-w-0 flex-col gap-1.5', className)}>
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5">
        <label htmlFor={id} className="text-sm font-medium text-fg">
          {label}
          {required ? null : <span className="font-normal text-fg-muted"> {t('form.optional')}</span>}
        </label>
        {info?.state ? <FieldStateTag state={info.state} evidence={evidence} id={ids.state} /> : null}
      </div>
      {children({
        id,
        'aria-describedby': describedBy,
        'aria-invalid': error ? true : undefined,
        'aria-required': required ? true : undefined,
      })}
      {/* Where the value was confirmed, while the person works on the field (keyboard and
          touch alike: the control has focus). */}
      {evidence ? <EvidenceNote text={evidence} echo className="hidden group-focus-within/field:block" /> : null}
      {info?.findings.map((finding, index) => (
        <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} id={ids.findings[index]} />
      ))}
      {info?.notes.map((finding, index) => (
        <FindingMessage key={finding.code} finding={finding} id={ids.notes[index]} tone="info" />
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
  /** Long text whose line breaks matter (a justification, a summary). */
  multiline?: boolean;
}

/**
 * A read-only field: a term and its value in a description list. The state and the rule
 * sentences describe the value (`aria-describedby`), as in the form. There is no control
 * to focus, so the state tag of a confirmed value opens its evidence itself.
 */
export function ViewField({ label, value, info, correctedFrom, wide, numeric, multiline }: ViewFieldProps) {
  const { t } = useTranslation('document');
  const evidence = useEvidence(info);
  const [showEvidence, setShowEvidence] = useState(false);
  const id = `view-${useId()}`;
  const stateId = info?.state ? `${id}-state` : undefined;
  const findingIds = info?.findings.map((_, index) => `${id}-finding-${String(index)}`) ?? [];
  const noteIds = info?.notes.map((_, index) => `${id}-note-${String(index)}`) ?? [];
  const describedBy = [stateId, ...findingIds, ...noteIds].filter(Boolean).join(' ') || undefined;
  return (
    <div className={cn('flex min-w-0 flex-col gap-1', wide && '@lg:col-span-2')}>
      <dt className="flex flex-wrap items-baseline justify-between gap-x-3 text-sm text-fg-muted">
        <span>{label}</span>
        {info?.state ? (
          <FieldStateTag
            state={info.state}
            evidence={evidence}
            id={stateId}
            toggle={{
              expanded: showEvidence,
              controls: `${id}-evidence`,
              onToggle: () => {
                setShowEvidence((shown) => !shown);
              },
            }}
          />
        ) : null}
      </dt>
      <dd className="flex flex-col gap-1.5">
        <span
          aria-describedby={describedBy}
          className={cn('break-words text-fg', numeric && 'tabular-nums', multiline && 'whitespace-pre-line', value === null && 'text-fg-muted')}
        >
          {value ?? t('form.empty')}
        </span>
        {evidence ? <EvidenceNote id={`${id}-evidence`} text={evidence} className={showEvidence ? undefined : 'hidden'} /> : null}
        {info?.findings.map((finding, index) => (
          <FindingMessage key={`${finding.code}-${finding.kind ?? ''}`} finding={finding} id={findingIds[index]} />
        ))}
        {info?.notes.map((finding, index) => (
          <FindingMessage key={finding.code} finding={finding} id={noteIds[index]} tone="info" />
        ))}
        {correctedFrom !== undefined ? <ChangedNote from={correctedFrom} approved /> : null}
      </dd>
    </div>
  );
}
