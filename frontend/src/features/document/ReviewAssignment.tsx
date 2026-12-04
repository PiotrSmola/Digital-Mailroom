// Who handles a pending review and by when (docs/api/README.md, "Review assignments").
//
// - An admin assigns anyone who can see the document and sets the due date (a select).
// - A reviewer takes an unassigned review in one click ("Assign to me"), optionally with a
//   due date, then changes that date or releases the review.
// - A review someone else holds says who that is: the decision buttons are gone for this
//   reviewer (`availableActions`, contract D4).
// - Only while the review is pending (`reviewAssignment.pending`): once it is decided the
//   section is gone (the journal keeps who did what).
//
// The assignment has its own counter (`assignmentVersion`): saving it never changes the
// document's `version`, so corrections typed in the form stay valid.
import { CalendarClock, LockKeyhole, UserCheck, UserMinus } from 'lucide-react';
import { useEffect, useId, useRef, useState, type MouseEvent } from 'react';
import { useTranslation } from 'react-i18next';

import type { ReviewAssignmentRequest, User } from '../../api/types';
import { isStaleDocumentError, useDocumentAction } from '../../api/useDocumentAction';
import { useCurrentUser } from '../../auth/session';
import { Badge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { SelectField, TextField } from '../../components/ui/Field';
import { Notice } from '../../components/ui/Notice';
import { toast } from '../../components/ui/toast-store';
import { errorMessage } from '../../lib/codes';
import { formatDate } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailDocument } from './fieldStates';
import { SectionHeading } from './SectionHeading';

type Draft = Omit<ReviewAssignmentRequest, 'assignmentVersion'>;

/**
 * Whether another reviewer holds this pending review, so `user` has no decision to make
 * (contract D4: admins and the assignee keep theirs). A finished review holds nothing.
 */
export function heldElsewhere(document: Pick<DetailDocument, 'reviewAssignment'>, user: Pick<User, 'id' | 'role'>): boolean {
  const assignment = document.reviewAssignment;
  const assignee = assignment?.assignee;
  return (
    assignment?.pending === true &&
    user.role !== 'admin' &&
    assignee !== null &&
    assignee !== undefined &&
    assignee.id !== user.id
  );
}
type Outcome = 'saved' | 'taken' | 'released';

export function ReviewAssignment({ document }: { document: DetailDocument }) {
  const { t } = useTranslation('document');
  const user = useCurrentUser();
  const headingId = useId();
  const actionsRef = useRef<HTMLDivElement>(null);
  const firstInput = useRef<HTMLSelectElement & HTMLInputElement>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  // The assignment version at which someone else's change closed the editor: the notice
  // says so until the next change of the assignment, or until it is dismissed.
  const [lostAt, setLostAt] = useState<number | null>(null);
  const outcome = useRef<Outcome>('saved');
  /**
   * Which button opened the editor (its `data-opener`): the buttons are hidden while the
   * editor is open, and focus goes back to the same one when it closes.
   */
  const opener = useRef<string | null>(null);

  /** Focus back on the opener, or on the section's first button when it is gone (after a save). */
  const focusActions = () => {
    requestAnimationFrame(() => {
      const actions = actionsRef.current;
      const same = opener.current ? actions?.querySelector<HTMLElement>(`[data-opener="${opener.current}"]`) : null;
      (same ?? actions?.querySelector('button'))?.focus();
    });
  };
  const closeEditor = () => {
    setDraft(null);
    focusActions();
  };
  const mutation = useDocumentAction({
    onSuccess: () => {
      setDraft(null);
      focusActions();
      toast({ tone: 'success', title: t(`assignment.toast.${outcome.current}`) });
    },
    onError: (error) => {
      if (isStaleDocumentError(error)) setDraft(null);
    },
  });

  // Escape closes the editor (from any of its controls), as it closes a dialog.
  const formRef = useRef<HTMLFormElement>(null);
  const editing = draft !== null;
  const busy = mutation.isPending;
  useEffect(() => {
    if (!editing) return;
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || busy || !(event.target instanceof Node) || !formRef.current?.contains(event.target)) return;
      event.preventDefault();
      setDraft(null);
      focusActions();
    };
    window.document.addEventListener('keydown', onKey);
    return () => {
      window.document.removeEventListener('keydown', onKey);
    };
  }, [editing, busy]);

  const assignment = document.reviewAssignment;
  // The editor is gone when the person can no longer edit (someone else took the review).
  if (draft && !assignment?.assigneeOptions) {
    setDraft(null);
    setLostAt(document.assignmentVersion);
  }
  if (!assignment?.pending) return null;
  const lostEditor = lostAt === document.assignmentVersion;

  const { assignee, dueOn, overdue, assigneeOptions } = assignment;
  const isAdmin = user.role === 'admin';
  const mine = assignee?.id === user.id;
  const editable = Boolean(assigneeOptions);
  const heldByOther = heldElsewhere(document, user);
  const language = currentLanguage();

  const send = (request: Draft, kind: Outcome) => {
    outcome.current = kind;
    mutation.mutate({ action: 'assign', id: document.id, request: { ...request, assignmentVersion: document.assignmentVersion } });
  };
  const openEditor = (event: MouseEvent<HTMLButtonElement>) => {
    opener.current = event.currentTarget.dataset.opener ?? null;
    mutation.reset();
    setLostAt(null);
    setDraft({ assigneeId: isAdmin ? (assignee?.id ?? null) : user.id, dueOn: dueOn ?? null });
    requestAnimationFrame(() => firstInput.current?.focus());
  };

  const changed = draft !== null && (draft.assigneeId !== (assignee?.id ?? null) || draft.dueOn !== (dueOn ?? null));
  const taking = !isAdmin && !assignee;
  const pending = mutation.isPending;

  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-3 rounded-lg border border-border bg-surface p-4">
      <SectionHeading level={2} id={headingId}>
        {t('assignment.title')}
      </SectionHeading>
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
        <dl className="flex flex-wrap gap-x-8 gap-y-2">
          <div>
            <dt className="text-sm text-fg-muted">{t('assignment.assignee')}</dt>
            <dd className={assignee ? 'text-fg' : 'text-fg-muted'}>
              {assignee ? (mine ? t('assignment.you', { name: assignee.displayName }) : assignee.displayName) : t('assignment.unassigned')}
            </dd>
          </div>
          <div>
            <dt className="text-sm text-fg-muted">{t('assignment.dueOn')}</dt>
            <dd className="flex flex-wrap items-center gap-x-2 gap-y-1">
              {dueOn ? (
                <time dateTime={dueOn} className="text-fg">
                  {formatDate(dueOn, language)}
                </time>
              ) : (
                <span className="text-fg-muted">{t('assignment.noDueDate')}</span>
              )}
              {overdue ? (
                <Badge tone="danger" icon={CalendarClock}>
                  {t('assignment.overdue')}
                </Badge>
              ) : null}
            </dd>
          </div>
        </dl>
        {editable && !draft ? (
          <div ref={actionsRef} className="flex flex-wrap gap-2">
            {isAdmin ? (
              <Button data-opener="admin" onClick={openEditor}>
                {assignee ? t('assignment.edit') : t('assignment.assign')}
              </Button>
            ) : taking ? (
              <>
                <Button icon={UserCheck} loading={pending} onClick={() => { send({ assigneeId: user.id, dueOn: dueOn ?? null }, 'taken'); }}>
                  {t('assignment.takeSelf')}
                </Button>
                <Button data-opener="take-with-date" variant="ghost" icon={CalendarClock} disabled={pending} onClick={openEditor}>
                  {t('assignment.takeWithDate')}
                </Button>
              </>
            ) : (
              <>
                <Button data-opener="date" icon={CalendarClock} disabled={pending} onClick={openEditor}>
                  {dueOn ? t('assignment.changeDate') : t('assignment.setDate')}
                </Button>
                <Button variant="ghost" icon={UserMinus} loading={pending} onClick={() => { send({ assigneeId: null, dueOn: dueOn ?? null }, 'released'); }}>
                  {t('assignment.release')}
                </Button>
              </>
            )}
          </div>
        ) : null}
      </div>

      {heldByOther ? (
        <p className="flex items-start gap-2 text-sm text-fg-muted">
          <LockKeyhole aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
          <span>{t('assignment.heldBy', { name: assignee?.displayName ?? '' })}</span>
        </p>
      ) : null}
      {lostEditor ? (
        <Notice
          tone="warning"
          role="status"
          onDismiss={() => {
            setLostAt(null);
          }}
        >
          {t('assignment.changed')}
        </Notice>
      ) : null}
      {!draft && mutation.isError && !isStaleDocumentError(mutation.error) ? (
        <Notice tone="danger" role="alert">
          {errorMessage(mutation.error)}
        </Notice>
      ) : null}

      {assigneeOptions && draft ? (
        <form
          ref={formRef}
          aria-label={t('assignment.editorLabel')}
          className="flex flex-wrap items-end gap-3 border-t border-border pt-3"
          onSubmit={(event) => {
            event.preventDefault();
            send(draft, isAdmin ? 'saved' : taking ? 'taken' : 'saved');
          }}
        >
          {isAdmin ? (
            <SelectField
              ref={firstInput}
              label={t('assignment.assignee')}
              value={draft.assigneeId ?? ''}
              disabled={pending}
              fieldClassName="min-w-48"
              onChange={(event) => {
                setDraft({ ...draft, assigneeId: event.target.value || null });
              }}
            >
              <option value="">{t('assignment.nobody')}</option>
              {assigneeOptions.map((option) => (
                <option key={option.id} value={option.id}>
                  {option.displayName}
                </option>
              ))}
            </SelectField>
          ) : null}
          <TextField
            ref={isAdmin ? undefined : firstInput}
            label={isAdmin ? t('assignment.dueOn') : t('assignment.dueOnOptional')}
            type="date"
            value={draft.dueOn ?? ''}
            disabled={pending}
            onChange={(event) => {
              setDraft({ ...draft, dueOn: event.target.value || null });
            }}
          />
          <div className="flex flex-wrap gap-2">
            <Button type="submit" variant="primary" disabled={!changed && !taking} loading={pending}>
              {taking ? t('assignment.takeSelf') : t('assignment.save')}
            </Button>
            <Button disabled={pending} onClick={closeEditor}>
              {t('assignment.cancel')}
            </Button>
          </div>
          {mutation.isError && !isStaleDocumentError(mutation.error) ? (
            <Notice tone="danger" role="alert" className="basis-full">
              {errorMessage(mutation.error)}
            </Notice>
          ) : null}
        </form>
      ) : null}
    </section>
  );
}
