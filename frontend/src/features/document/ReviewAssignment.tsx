import { useId, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import type { ReviewAssignmentRequest } from '../../api/types';
import { isStaleDocumentError, useDocumentAction } from '../../api/useDocumentAction';
import { useCurrentUser } from '../../auth/session';
import { Button } from '../../components/ui/Button';
import { SelectField, TextField } from '../../components/ui/Field';
import { Notice } from '../../components/ui/Notice';
import { toast } from '../../components/ui/toast-store';
import { errorMessage } from '../../lib/codes';
import { formatDate } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailDocument } from './fieldStates';
import { SectionHeading } from './SectionHeading';

export function ReviewAssignment({ document, onSaved }: {
  document: DetailDocument;
  onSaved: (previousVersion: number, version: number) => void;
}) {
  const { t } = useTranslation('document');
  const user = useCurrentUser();
  const headingId = useId();
  const editButton = useRef<HTMLButtonElement>(null);
  const assigneeInput = useRef<HTMLSelectElement>(null);
  const [draft, setDraft] = useState<ReviewAssignmentRequest | null>(null);
  const [lostEditor, setLostEditor] = useState(false);
  const closeEditor = () => {
    setDraft(null);
    requestAnimationFrame(() => editButton.current?.focus());
  };
  const mutation = useDocumentAction({
    onSuccess: (result, input) => {
      if (input.action === 'assign') onSaved(input.request.version, result.version);
      closeEditor();
      toast({ tone: 'success', title: t('assignment.saved') });
    },
    onError: (error) => {
      if (isStaleDocumentError(error)) closeEditor();
    },
  });
  const assignment = document.reviewAssignment;
  if (draft && !assignment?.assigneeOptions) {
    setDraft(null);
    setLostEditor(true);
  }
  if (!assignment) return null;

  const { assignee, dueOn, overdue, assigneeOptions } = assignment;
  const taking = user.role !== 'admin' && !assignee;
  const changes = draft && (draft.assigneeId !== (assignee?.id ?? null) || draft.dueOn !== (dueOn ?? null));

  return (
    <section aria-labelledby={headingId} className="space-y-3 rounded-lg border border-border p-4">
      <SectionHeading level={2} id={headingId}>{t('assignment.title')}</SectionHeading>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <dl className="flex flex-wrap gap-x-6 gap-y-2">
          <div>
            <dt className="text-sm text-fg-muted">{t('assignment.assignee')}</dt>
            <dd>{assignee?.displayName ?? t('assignment.unassigned')}</dd>
          </div>
          <div>
            <dt className="text-sm text-fg-muted">{t('assignment.dueOn')}</dt>
            <dd>{dueOn ? <time dateTime={dueOn}>{formatDate(dueOn, currentLanguage())}</time> : t('assignment.noDueDate')}</dd>
          </div>
        </dl>
        {overdue ? <span className="font-medium text-danger">{t('assignment.overdue')}</span> : null}
        {assigneeOptions && !draft ? (
          <Button ref={editButton} onClick={() => {
            mutation.reset();
            setLostEditor(false);
            setDraft({ version: document.version, assigneeId: taking ? user.id : assignee?.id ?? null, dueOn: dueOn ?? null });
            requestAnimationFrame(() => assigneeInput.current?.focus());
          }}>
            {taking ? t('assignment.take') : t('assignment.edit')}
          </Button>
        ) : null}
      </div>
      {lostEditor ? <Notice tone="warning" role="status">{t('assignment.changed')}</Notice> : null}
      {assigneeOptions && draft ? (
        <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
          event.preventDefault();
          mutation.mutate({ action: 'assign', id: document.id, request: draft });
        }}>
          <SelectField
            ref={assigneeInput}
            label={t('assignment.assignee')}
            value={draft.assigneeId ?? ''}
            disabled={mutation.isPending}
            onChange={(event) => { setDraft({ ...draft, assigneeId: event.target.value || null }); }}
          >
            {!taking ? <option value="">{t('assignment.unassigned')}</option> : null}
            {assigneeOptions.map((option) => <option key={option.id} value={option.id}>{option.displayName}</option>)}
          </SelectField>
          <TextField
            label={t('assignment.dueOn')}
            type="date"
            value={draft.dueOn ?? ''}
            disabled={mutation.isPending}
            onChange={(event) => { setDraft({ ...draft, dueOn: event.target.value || null }); }}
          />
          <Button type="submit" variant="primary" disabled={!changes} loading={mutation.isPending}>{t('assignment.save')}</Button>
          <Button disabled={mutation.isPending} onClick={closeEditor}>{t('assignment.cancel')}</Button>
          {mutation.isError ? <Notice tone="danger" role="alert">{errorMessage(mutation.error)}</Notice> : null}
        </form>
      ) : null}
    </section>
  );
}
