// Confirmations of the review actions: approve (with the changes and the findings that
// remain, before the person confirms), reject (a reason, a note for "other") and change
// type. Each sends the version the person saw; useDocumentAction handles conflicts.
import { zodResolver } from '@hookform/resolvers/zod';
import { ArrowRight, Ban, Check, PencilLine, Tags } from 'lucide-react';
import { useId, type RefObject } from 'react';
import { useForm, useWatch } from 'react-hook-form';
import { useTranslation } from 'react-i18next';
import { z } from 'zod';

import { DEPARTMENT_OF_TYPE, KNOWN_DOC_TYPES, REJECTION_REASONS, type Department, type KnownDocType, type RejectionReason } from '../../api/enums';
import { isApiError } from '../../api/errors';
import { isStaleDocumentError } from '../../api/useDocumentAction';
import type { RuleFieldState, User } from '../../api/types';
import { Button } from '../../components/ui/Button';
import { cn } from '../../components/ui/cn';
import { DialogActions, DialogClose, DialogContent } from '../../components/ui/Dialog';
import { SelectField, TextAreaField } from '../../components/ui/Field';
import { Notice } from '../../components/ui/Notice';
import { enumLabel, errorMessage, findingMessage, useEnumLabel } from '../../lib/codes';
import { currentLanguage } from '../../lib/i18n';
import type { DetailFindingFragment } from './documentDetail.generated';
import { FieldStateTag } from './FieldParts';
import { formatFieldValue, kindOfPath } from './fields';
import type { FieldChange } from './invoiceModel';
import { usePathLabel } from './usePathLabel';

/** An error worth showing in the dialog (stale answers get their own notification). */
function dialogError(error: unknown): string | null {
  if (!error || isStaleDocumentError(error)) return null;
  return errorMessage(error);
}

// ------------------------------------------------------------------- approve

interface ApproveDialogProps {
  mode: 'plain' | 'corrections';
  /** The fields that change (corrections only). */
  changes: readonly FieldChange[];
  /**
   * Failed findings: for corrections, what `POST /validate` says about the corrected data
   * (`validated`), or else those of the automatic reading; for a plain approval, the latter.
   */
  findings: readonly DetailFindingFragment[];
  /** Informational findings of the same check (`new_supplier_account`): said, never blocking. */
  notes?: readonly DetailFindingFragment[];
  /** The findings come from checking the corrected data. */
  validated: boolean;
  /** Rules that hold for the corrected data (when `validated`). */
  passedCount: number;
  /** The field states `POST /validate` gives for the corrected data (shown at the changed fields). */
  fieldStates?: readonly RuleFieldState[];
  /** Fields still `uncertain` that the person did not change. */
  uncertainLeft: number;
  /** Whether the document had extracted data (otherwise everything is typed in). */
  hasExtracted: boolean;
  pending: boolean;
  error: unknown;
  onConfirm: () => void;
  /** Where focus goes when the dialog closes, when not back to its opener (see `DialogContent`). */
  returnFocusTo?: RefObject<HTMLElement | null>;
}

/** Whether a finding points at a changed field (or at a section containing one). */
function touchedByChanges(finding: DetailFindingFragment, changes: readonly FieldChange[]): boolean {
  const field = finding.field;
  if (!field) return false;
  return changes.some((change) => change.path === field || change.path.startsWith(`${field}.`) || change.path.startsWith(`${field}[`));
}

export function ApproveDialog({
  mode,
  changes,
  findings,
  notes = [],
  validated,
  passedCount,
  fieldStates = [],
  uncertainLeft,
  hasExtracted,
  pending,
  error,
  onConfirm,
  returnFocusTo,
}: ApproveDialogProps) {
  const { t } = useTranslation('document');
  const pathLabel = usePathLabel();
  const language = currentLanguage();
  const changesId = useId();
  const findingsId = useId();
  const labels = { paid: t('payment.paid'), unpaid: t('payment.unpaid') };
  const show = (path: string, value: unknown) => formatFieldValue(kindOfPath(path), value, language, labels) ?? t('form.empty');
  const message = dialogError(error);
  const corrections = mode === 'corrections';
  // Approving takes the account into the seller's history: say so when it is in question.
  const confirmsAccount = findings.some((finding) => finding.code === 'bank_account_changed' || finding.code === 'bank_account_other_seller');
  // A plain approval with no failed rule asks only because fields are still unconfirmed.
  const onlyUncertain = !corrections && findings.length === 0;
  const stateOf = new Map(fieldStates.map((entry) => [entry.path, entry.state]));

  return (
    <DialogContent
      title={corrections ? t('approve.correctionsTitle') : onlyUncertain ? t('approve.uncertainTitle') : t('approve.title')}
      description={corrections ? t('approve.correctionsDescription') : t('approve.description')}
      className="max-w-xl"
      returnFocusTo={returnFocusTo}
    >
      <div className="mt-5 flex flex-col gap-5">
        {corrections && hasExtracted ? (
          changes.length > 0 ? (
            <section aria-labelledby={changesId} className="flex flex-col gap-2">
              <h3 id={changesId} className="font-semibold text-fg">
                {t('approve.changes', { count: changes.length })}
              </h3>
              <ul className="flex max-h-60 flex-col divide-y divide-border overflow-y-auto rounded-md border border-border">
                {changes.map((change) => {
                  const state = stateOf.get(change.path);
                  return (
                    <li key={change.path} className="flex flex-col gap-0.5 px-3 py-2 text-sm">
                      <span className="flex flex-wrap items-baseline justify-between gap-x-3">
                        <span className="font-medium text-fg">{pathLabel(change.path)}</span>
                        {/* What the rules say about the new value (from the check of the corrected data). */}
                        {/* Amber, like the remaining findings below: the same problem in one tone. */}
                        {state ? <FieldStateTag state={state} tone={state === 'rule_failed' ? 'warning' : undefined} /> : null}
                      </span>
                      <span className="flex flex-wrap items-center gap-x-2 text-fg-muted">
                        <span className="break-all">{show(change.path, change.before)}</span>
                        <ArrowRight aria-hidden="true" className="size-3.5 shrink-0" />
                        <span className="sr-only">{t('approve.changedTo')}</span>
                        <span className="font-medium break-all text-fg">{show(change.path, change.after)}</span>
                      </span>
                    </li>
                  );
                })}
              </ul>
            </section>
          ) : (
            <Notice tone="info">{t('approve.noChanges')}</Notice>
          )
        ) : null}

        {corrections && !validated ? <Notice tone="warning">{t('approve.notValidated')}</Notice> : null}

        {validated && findings.length === 0 ? (
          <Notice tone="success">{t('approve.allPass', { count: passedCount })}</Notice>
        ) : null}

        {findings.length > 0 ? (
          <section aria-labelledby={findingsId} className="flex flex-col gap-2">
            <h3 id={findingsId} className="font-semibold text-fg">
              {validated ? t('approve.remaining', { count: findings.length }) : t('approve.findings', { count: findings.length })}
            </h3>
            <p className="text-sm text-fg-muted">
              {confirmsAccount ? t('approve.confirmAccountNote') : validated ? t('approve.remainingNote') : t('approve.findingsNote')}
            </p>
            <ul className="flex flex-col gap-2">
              {findings.map((finding) => {
                const touched = corrections && !validated && touchedByChanges(finding, changes);
                return (
                  <li
                    key={`${finding.code}-${finding.kind ?? ''}-${finding.field ?? ''}`}
                    className="flex flex-col gap-1 rounded-md border border-warning-border bg-warning-subtle px-3 py-2 text-sm"
                  >
                    <span className="text-fg">{findingMessage(finding, language)}</span>
                    {touched ? (
                      <span className="flex items-center gap-1.5 font-medium text-fg">
                        <PencilLine aria-hidden="true" className="size-4 shrink-0 text-accent" />
                        {t('approve.findingTouched')}
                      </span>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </section>
        ) : null}

        {notes.map((note) => (
          <Notice key={`${note.code}-${note.field ?? ''}`} tone="info">
            {findingMessage(note, language)}
          </Notice>
        ))}

        {uncertainLeft > 0 ? (
          onlyUncertain ? (
            <Notice tone="warning">
              {t('approve.uncertainLeft', { count: uncertainLeft })} {t('approve.uncertainNote')}
            </Notice>
          ) : (
            <p className="text-sm text-fg-muted">{t('approve.uncertainLeft', { count: uncertainLeft })}</p>
          )
        ) : null}

        <div role="alert" className="empty:hidden">
          {message ? <Notice tone="danger">{message}</Notice> : null}
        </div>
      </div>
      <DialogActions>
        <DialogClose asChild>
          <Button>{t('actions.cancel')}</Button>
        </DialogClose>
        <Button variant="primary" icon={Check} loading={pending} onClick={onConfirm}>
          {corrections ? t('approve.confirmCorrections') : findings.length > 0 ? t('approve.confirmDespite') : t('approve.confirm')}
        </Button>
      </DialogActions>
    </DialogContent>
  );
}

// -------------------------------------------------------------------- reject

const NOTE_MAX = 2000;

const rejectSchema = z
  .object({
    reason: z.union([z.enum(REJECTION_REASONS), z.literal('')]).refine((value) => value !== '', 'reject.reasonRequired'),
    note: z.string().refine((value) => value.trim().length <= NOTE_MAX, 'reject.noteTooLong'),
  })
  .refine((values) => values.reason !== 'other' || values.note.trim().length > 0, {
    path: ['note'],
    message: 'reject.noteRequired',
  });

type RejectInput = z.input<typeof rejectSchema>;
type RejectValues = z.output<typeof rejectSchema>;
type RejectKey = 'reject.reasonRequired' | 'reject.noteTooLong' | 'reject.noteRequired';

interface RejectDialogProps {
  pending: boolean;
  error: unknown;
  onConfirm: (reason: RejectionReason, note: string | undefined) => void;
  returnFocusTo?: RefObject<HTMLElement | null>;
}

export function RejectDialog({ pending, error, onConfirm, returnFocusTo }: RejectDialogProps) {
  const { t } = useTranslation('document');
  const label = useEnumLabel();
  const {
    register,
    handleSubmit,
    control,
    formState: { errors },
  } = useForm<RejectInput, unknown, RejectValues>({ resolver: zodResolver(rejectSchema), defaultValues: { reason: '', note: '' } });
  const reason = useWatch({ control, name: 'reason' });
  const noteRequired = isApiError(error, 'note_required');
  const message = noteRequired ? null : dialogError(error);
  const fieldMessage = (key: string | undefined) => (key ? t(key as RejectKey, { max: NOTE_MAX }) : undefined);

  return (
    <DialogContent title={t('reject.title')} description={t('reject.description')} returnFocusTo={returnFocusTo}>
      <form
        noValidate
        className="mt-5 flex flex-col gap-4"
        onSubmit={(event) => {
          void handleSubmit((values) => {
            const note = values.note.trim();
            onConfirm(values.reason, note ? note : undefined);
          })(event);
        }}
      >
        <SelectField label={t('reject.reason')} required error={fieldMessage(errors.reason?.message)} {...register('reason')}>
          <option value="">{t('reject.chooseReason')}</option>
          {REJECTION_REASONS.map((code) => (
            <option key={code} value={code}>
              {label('RejectionReason', code)}
            </option>
          ))}
        </SelectField>
        <TextAreaField
          label={reason === 'other' ? t('reject.noteRequiredLabel') : t('reject.note')}
          hint={t('reject.noteHint')}
          required={reason === 'other'}
          maxLength={NOTE_MAX}
          error={fieldMessage(errors.note?.message) ?? (noteRequired ? t('reject.noteRequired') : undefined)}
          {...register('note')}
        />
        <div role="alert" className="empty:hidden">
          {message ? <Notice tone="danger">{message}</Notice> : null}
        </div>
        <DialogActions className="mt-2">
          <DialogClose asChild>
            <Button>{t('actions.cancel')}</Button>
          </DialogClose>
          <Button type="submit" variant="danger" icon={Ban} loading={pending}>
            {t('reject.confirm')}
          </Button>
        </DialogActions>
      </form>
    </DialogContent>
  );
}

// ---------------------------------------------------------------- reclassify

interface ReclassifyDialogProps {
  current: KnownDocType | null;
  /** The document's department now (null before classification or for `unknown`). */
  department?: Department | null;
  /** The review has an assignee or a due date, which a move to another department clears (D5). */
  assigned?: boolean;
  user: User;
  pending: boolean;
  error: unknown;
  onConfirm: (docType: KnownDocType) => void;
  returnFocusTo?: RefObject<HTMLElement | null>;
}

const reclassifySchema = z.object({
  docType: z.union([z.enum(KNOWN_DOC_TYPES), z.literal('')]).refine((value) => value !== '', 'reclassify.required'),
});

type ReclassifyInput = z.input<typeof reclassifySchema>;
type ReclassifyValues = z.output<typeof reclassifySchema>;

export function ReclassifyDialog({ current, department = null, assigned = false, user, pending, error, onConfirm, returnFocusTo }: ReclassifyDialogProps) {
  const { t } = useTranslation('document');
  const label = useEnumLabel();
  const legendId = useId();
  const errorId = useId();
  const {
    register,
    handleSubmit,
    control,
    formState: { errors },
  } = useForm<ReclassifyInput, unknown, ReclassifyValues>({ resolver: zodResolver(reclassifySchema), defaultValues: { docType: current ?? '' } });
  const chosen = useWatch({ control, name: 'docType' });
  const leavesScope = chosen !== '' && user.department !== null && DEPARTMENT_OF_TYPE[chosen] !== user.department;
  const clearsAssignment = assigned && chosen !== '' && department !== null && DEPARTMENT_OF_TYPE[chosen] !== department;
  const message = dialogError(error);

  return (
    <DialogContent title={t('reclassify.title')} description={t('reclassify.description')} returnFocusTo={returnFocusTo}>
      <form
        noValidate
        className="mt-5 flex flex-col gap-4"
        onSubmit={(event) => {
          void handleSubmit((values) => {
            onConfirm(values.docType);
          })(event);
        }}
      >
        <fieldset
          aria-labelledby={legendId}
          aria-describedby={errors.docType ? errorId : undefined}
          className="flex flex-col gap-2"
        >
          <legend id={legendId} className="mb-1 text-sm font-medium text-fg">
            {t('reclassify.type')}
          </legend>
          {KNOWN_DOC_TYPES.map((type) => (
            <label
              key={type}
              className={cn(
                'flex min-h-11 cursor-pointer items-start gap-3 rounded-md border px-3 py-2.5',
                chosen === type ? 'border-accent bg-accent-subtle' : 'border-border hover:bg-surface-muted',
              )}
            >
              <input type="radio" value={type} className="mt-1 size-4 shrink-0 accent-accent" {...register('docType')} />
              <span className="flex flex-col">
                <span className="font-medium text-fg">{label('DocType', type)}</span>
                <span className="text-sm text-fg-muted">
                  {t('reclassify.department', { department: enumLabel('Department', DEPARTMENT_OF_TYPE[type]) })}
                </span>
              </span>
            </label>
          ))}
          {errors.docType ? (
            <p id={errorId} className="text-sm text-danger">
              {t('reclassify.required')}
            </p>
          ) : null}
        </fieldset>
        {leavesScope ? (
          <Notice tone="warning">
            {t('reclassify.leavesScope', { department: enumLabel('Department', DEPARTMENT_OF_TYPE[chosen]) })}
          </Notice>
        ) : null}
        {clearsAssignment ? <Notice tone="info">{t('reclassify.clearsAssignment')}</Notice> : null}
        <div role="alert" className="empty:hidden">
          {message ? <Notice tone="danger">{message}</Notice> : null}
        </div>
        <DialogActions className="mt-2">
          <DialogClose asChild>
            <Button>{t('actions.cancel')}</Button>
          </DialogClose>
          <Button type="submit" variant="primary" icon={Tags} loading={pending}>
            {t('reclassify.confirm')}
          </Button>
        </DialogActions>
      </form>
    </DialogContent>
  );
}
