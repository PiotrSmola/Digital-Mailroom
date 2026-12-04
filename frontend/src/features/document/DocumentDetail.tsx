// The review screen of one document: facts and status, the preview next to the data
// (tabs below 1024 px), the stage history and the action bar.
//
// The invoice form lives here, above the layout, so switching tabs or crossing the
// breakpoint never loses typing. It starts from a snapshot of the document; live
// refetches replace the snapshot only while the form has no edits. With edits, the person
// keeps them and is told the document changed (approving then gets a version conflict,
// which useDocumentAction turns into a notification and a refetch).
import { zodResolver } from '@hookform/resolvers/zod';
import { useQueryClient } from '@tanstack/react-query';
import { Check, PencilLine, RotateCcw, RotateCw, Tags, Ban } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { FormProvider, useForm } from 'react-hook-form';
import { useTranslation } from 'react-i18next';

import { validateDocumentData } from '../../api/documents';
import type { InvoiceInput, ValidationResult } from '../../api/types';
import { isApiError, type ApiError } from '../../api/errors';
import { isStaleDocumentError, reportStaleDocument, useDocumentAction } from '../../api/useDocumentAction';
import { KNOWN_DOC_TYPES, PROCESSING_STATUSES, type KnownDocType } from '../../api/enums';
import { useCurrentUser } from '../../auth/session';
import { Button } from '../../components/ui/Button';
import { Dialog } from '../../components/ui/Dialog';
import { Notice } from '../../components/ui/Notice';
import { Tab, TabList, TabPanel, Tabs } from '../../components/ui/Tabs';
import { toast } from '../../components/ui/toast-store';
import { enumLabel, errorMessage } from '../../lib/codes';
import { ApproveDialog, ReclassifyDialog, RejectDialog } from './ActionDialogs';
import { DocumentPreview } from './DocumentPreview';
import { DocumentFacts, DocumentStatusNotice, isStuckRetry } from './DocumentStatusParts';
import { FindingsSummary } from './FindingsSummary';
import { indexFindings, isInfoFinding, pathSegments, type DetailDocument } from './fieldStates';
import { InvoiceForm } from './InvoiceForm';
import { changedFields, invoiceData, invoiceSchema, toFormPath, toFormValues, toInvoiceInput, type FieldChange, type InvoiceFormValues } from './invoiceModel';
import { InvoiceView } from './InvoiceView';
import { OtherDocumentData } from './OtherDocumentData';
import { heldElsewhere, ReviewAssignment } from './ReviewAssignment';
import { ReviewJournal } from './ReviewJournal';
import { SectionHeading } from './SectionHeading';
import { StageHistory } from './StageHistory';
import { useMediaQuery, WIDE_LAYOUT } from './useMediaQuery';

// Every dialog keeps the version the person decided on when it opened (for an approval,
// the snapshot the form and the findings shown come from): a live refetch behind the
// modal then shows up as a version conflict instead of being sent along.
type DialogState =
  | null
  | { kind: 'approve'; mode: 'plain'; version: number }
  | {
      kind: 'approve';
      mode: 'corrections';
      version: number;
      input: InvoiceInput;
      changes: FieldChange[];
      /** What the rules say about the corrected data; null when the check was not available. */
      validation: ValidationResult | null;
    }
  | { kind: 'reject'; version: number }
  | { kind: 'reclassify'; version: number };

type TabValue = 'document' | 'data';

const HEADING_ID = 'document-heading';

/** Focus the first invalid control of the form (after the data tab has rendered). */
function focusFirstInvalid(): void {
  requestAnimationFrame(() => {
    const control = window.document.querySelector<HTMLElement>('#document-data [aria-invalid="true"]');
    control?.focus();
  });
}

export function DocumentDetail({ document }: { document: DetailDocument }) {
  const { t } = useTranslation('document');
  const user = useCurrentUser();
  const queryClient = useQueryClient();
  const wide = useMediaQuery(WIDE_LAYOUT);
  const roomy = useMediaQuery('(min-width: 640px)');
  const [tab, setTab] = useState<TabValue>('document');
  const [dialog, setDialog] = useState<DialogState>(null);
  const [formError, setFormError] = useState<string | null>(null);
  // Where a dialog sends the focus when it closes: by default (null) back to the button that
  // opened it (the kit's Dialog does that). After a successful action that button may be
  // gone with the actions, so it is the page heading. A ref, because the dialog closes in
  // the same render that would pass a new prop.
  const focusAfterDialog = useRef<HTMLElement | null>(null);
  // Whether the retry the person started was a stuck one (status kept, stage queued again).
  const retryWasStuck = useRef(false);
  const [checking, setChecking] = useState(false);

  // The version the form (and the approval) is based on.
  const [snapshot, setSnapshot] = useState(document);
  const invoiceAtSnapshot = snapshot.final ?? snapshot.extracted;
  const form = useForm<InvoiceFormValues>({
    resolver: zodResolver(invoiceSchema),
    defaultValues: toFormValues(invoiceData(invoiceAtSnapshot)),
    mode: 'onTouched',
  });
  const isDirty = form.formState.isDirty;
  if (document.version > snapshot.version && !isDirty) {
    // No edits to keep: follow the live document (state adjusted while rendering).
    setSnapshot(document);
  }
  useEffect(() => {
    form.reset(toFormValues(invoiceData(invoiceAtSnapshot)));
  }, [invoiceAtSnapshot, form]);

  const actions = document.availableActions;
  const isInvoice = document.docType === 'invoice';
  const editable = isInvoice && actions.includes('approve_with_corrections');
  const stale = editable && isDirty && document.version > snapshot.version;
  // Another reviewer took the review: the decision is theirs (D4), whatever the form holds.
  const takenOver = heldElsewhere(document, user);
  const lostEdits = !editable && isDirty && snapshot.availableActions.includes('approve_with_corrections');
  // Informational notes ("approving confirms this account") speak about a decision still to
  // come: only while the document waits for one.
  const notes = { notes: document.status === 'NEEDS_REVIEW' || document.status === 'FAILED' };
  const liveIndex = indexFindings(document, notes);
  // After an approval with corrections the rules were re-run on `final`: show those.
  const hasFinalChecks = document.finalFindings.length > 0;
  const viewIndex = hasFinalChecks
    ? indexFindings({ findings: document.finalFindings, fieldStates: document.finalFieldStates }, notes)
    : liveIndex;
  const formHasFinalChecks = snapshot.finalFindings.length > 0;
  const formIndex = formHasFinalChecks
    ? indexFindings({ findings: snapshot.finalFindings, fieldStates: snapshot.finalFieldStates }, notes)
    : indexFindings(snapshot, notes);
  const shownData = document.final ?? document.extracted;
  // The findings of what the data tab shows (the form, or the approved data with its checks).
  const failedCount = (editable ? formIndex : viewIndex).failed.length;

  const action = useDocumentAction({
    onSuccess: (result, input) => {
      focusAfterDialog.current = window.document.getElementById(HEADING_ID);
      setDialog(null);
      // The person decided: edits are saved (approve) or deliberately left behind (reject,
      // reclassify), so the form is no longer "dirty" and follows the document. Otherwise
      // the view would say the edits were lost to someone else's change.
      form.reset(form.getValues());
      setFormError(null);
      switch (input.action) {
        case 'approve':
          toast({ tone: 'success', title: t('toast.approved') });
          break;
        case 'reject':
          toast({ tone: 'success', title: t('toast.rejected') });
          break;
        case 'retry':
          toast({
            tone: 'success',
            title: t('toast.retried'),
            description: result.resumedStage
              ? t(retryWasStuck.current ? 'toast.requeued' : 'toast.resumedAt', { stage: enumLabel('Stage', result.resumedStage) })
              : undefined,
          });
          break;
        case 'reclassify':
          toast({ tone: 'success', title: t('toast.reclassified'), description: t('toast.reclassifiedBody') });
          break;
      }
    },
    onError: (error, input) => {
      if (isStaleDocumentError(error)) {
        setDialog(null);
        return;
      }
      if (input.action === 'approve' && isApiError(error, 'invalid_document_data')) {
        setDialog(null);
        showServerFieldErrors(error);
        return;
      }
      // Errors of actions without a dialog (retry, a plain approve) are notifications;
      // a dialog shows its own.
      if (dialog === null) {
        toast({ tone: 'danger', title: t('toast.failed'), description: errorMessage(error) });
      }
    },
  });

  /** The server's field problems (`invalid_document_data`, paths relative to `data`) on the form. */
  function showServerFieldErrors(error: ApiError): void {
    for (const problem of error.details.errors ?? []) {
      form.setError(toFormPath(problem.path) as never, { type: 'server', message: `server:${problem.type}` });
    }
    setFormError(errorMessage(error));
    setTab('data');
    focusFirstInvalid();
  }

  const open = (next: DialogState) => {
    action.reset();
    focusAfterDialog.current = null;
    setDialog(next);
  };

  /** Fields still `uncertain` that the person did not change. */
  const uncertainLeft = (changes: readonly FieldChange[]) => {
    const changed = new Set(changes.map((change) => change.path));
    return snapshot.fieldStates.filter((entry) => entry.state === 'uncertain' && !changed.has(entry.path)).length;
  };

  // Approving sends the document to export and cannot be undone: it asks first while a
  // rule failed or fields are still unconfirmed, and goes straight through only for data
  // the checks fully confirmed.
  const approvePlain = () => {
    if (liveIndex.failed.length > 0 || uncertainLeft([]) > 0) {
      open({ kind: 'approve', mode: 'plain', version: snapshot.version });
    } else {
      action.mutate({ action: 'approve', id: document.id, request: { version: snapshot.version } });
    }
  };

  const approveWithCorrections = () => {
    setFormError(null);
    void form.handleSubmit(
      async (values) => {
        const input = toInvoiceInput(values);
        const changes = changedFields(invoiceData(snapshot.extracted), input);
        // What the rules say about the corrected data, shown before the person confirms.
        let validation: ValidationResult | null = null;
        setChecking(true);
        try {
          validation = await validateDocumentData(document.id, { data: input });
        } catch (error) {
          if (isApiError(error, 'invalid_document_data')) {
            showServerFieldErrors(error);
            return;
          }
          if (
            isStaleDocumentError(error) ||
            isApiError(error, 'document_type_required') ||
            isApiError(error, 'document_not_found')
          ) {
            // Someone else acted, changed the type, or the document left the person's scope:
            // approving would fail too. Show the current document instead of a confirmation
            // that cannot succeed.
            reportStaleDocument(queryClient, document.id, error);
            return;
          }
          if (input.payment.bankAccount && changes.some(({ path }) => path === 'payment.bankAccount' || path === 'seller.nip')) {
            setFormError(t('form.bankCheckUnavailable'));
            setTab('data');
            return;
          }
          // Without the check the dialog lists the findings of the automatic reading.
        } finally {
          setChecking(false);
        }
        open({ kind: 'approve', mode: 'corrections', version: snapshot.version, input, changes, validation });
      },
      () => {
        setFormError(t('form.invalid'));
        setTab('data');
        focusFirstInvalid();
      },
    )();
  };

  const confirmApprove = () => {
    if (dialog?.kind !== 'approve') return;
    action.mutate({
      action: 'approve',
      id: document.id,
      request: dialog.mode === 'corrections' ? { version: dialog.version, data: dialog.input } : { version: dialog.version },
    });
  };

  const goToField = (path: string) => {
    const segments = pathSegments(path);
    const [head, origin, leaf] = segments;
    let name: string;
    if (head === 'lines' || head === 'rateTotals') {
      const rows = form.getValues(head);
      const row = typeof origin === 'number' ? rows.findIndex((item) => item.origin === origin) : 0;
      if (row < 0) return;
      const first = head === 'lines' ? 'name' : 'rate';
      name = `${head}.${String(row)}.${typeof leaf === 'string' ? leaf : first}`;
    } else {
      name = segments.join('.');
    }
    setTab('data');
    requestAnimationFrame(() => {
      form.setFocus(name as never, { shouldSelect: false });
    });
  };

  // ------------------------------------------------------------------ the parts

  const preview = <DocumentPreview document={document} />;

  const data = (
    <div className="flex flex-col gap-5">
      <FindingsSummary
        index={editable ? formIndex : viewIndex}
        target={(editable ? formHasFinalChecks : hasFinalChecks) ? 'final' : 'extracted'}
        onGoToField={editable ? goToField : undefined}
        docType={document.docType ?? null}
      />
      {editable ? (
        <FormProvider {...form}>
          <form
            noValidate
            aria-labelledby="data-heading"
            className="flex flex-col gap-5"
            onSubmit={(event) => {
              event.preventDefault();
            }}
          >
            {snapshot.extracted ? null : <Notice tone="info">{t('form.typeIn')}</Notice>}
            <div role="alert" className="empty:hidden">
              {formError ? (
                <Notice
                  tone="danger"
                  onDismiss={() => {
                    setFormError(null);
                  }}
                >
                  {formError}
                </Notice>
              ) : null}
            </div>
            <InvoiceForm index={formIndex} extracted={invoiceData(snapshot.extracted)} />
          </form>
        </FormProvider>
      ) : shownData && 'number' in shownData ? (
        <InvoiceView invoice={shownData} extracted={invoiceData(document.extracted)} correctedFields={document.review?.correctedFields ?? []} index={viewIndex} />
      ) : shownData ? (
        <OtherDocumentData data={shownData} index={viewIndex} />
      ) : (
        <p className="rounded-lg border border-border bg-surface px-4 py-6 text-fg-muted">{noDataText(document, t)}</p>
      )}
    </div>
  );


  return (
    <div className="flex flex-col gap-6">
      <DocumentFacts document={document} />
      <DocumentStatusNotice document={document} />
      {/* Its own counter (`assignmentVersion`): saving an assignment leaves `version`, and
          so the form's snapshot and any corrections in it, untouched. */}
      <ReviewAssignment key={document.id} document={document} />

      {stale ? (
        <Notice tone="warning" role="status" title={t('stale.title')}>
          <p>{t('stale.body', { version: document.version, base: snapshot.version })}</p>
          <Button
            size="sm"
            icon={RotateCcw}
            className="mt-2 max-lg:min-h-11"
            onClick={() => {
              form.reset(toFormValues(invoiceData(document.final ?? document.extracted)));
              setSnapshot(document);
            }}
          >
            {t('stale.load')}
          </Button>
        </Notice>
      ) : null}
      {lostEdits ? (
        <Notice
          tone="warning"
          role="status"
          title={takenOver ? t('stale.takenOverTitle') : t('stale.lostTitle')}
          onDismiss={() => {
            form.reset(toFormValues(invoiceData(document.final ?? document.extracted)));
          }}
        >
          {takenOver ? t('stale.takenOverBody') : t('stale.lostBody')}
        </Notice>
      ) : null}

      {wide ? (
        <div className="grid grid-cols-[minmax(0,5fr)_minmax(0,7fr)] items-start gap-6">
          <section
            aria-labelledby="preview-heading"
            // The document stays in view while the data column scrolls (its own scroll when taller
            // than the window, above the action bar).
            className="sticky top-[calc(var(--dm-header-height)+1rem)] -mx-1 flex max-h-[calc(100dvh-var(--dm-header-height)-7rem)] flex-col gap-3 overflow-y-auto px-1 pb-1"
          >
            <SectionHeading id="preview-heading" level={2}>
              {t('tabs.document')}
            </SectionHeading>
            {preview}
          </section>
          <section id="document-data" aria-labelledby="data-heading" className="flex flex-col gap-3">
            <SectionHeading id="data-heading" level={2}>
              {t('tabs.data')}
            </SectionHeading>
            {data}
          </section>
        </div>
      ) : (
        <Tabs
          value={tab}
          onValueChange={(value) => {
            setTab(value as TabValue);
          }}
        >
          <TabList aria-label={t('tabs.label')}>
            <Tab value="document">{t('tabs.document')}</Tab>
            <Tab value="data">
              {t('tabs.data')}
              {failedCount > 0 ? (
                <>
                  <span
                    aria-hidden="true"
                    className="rounded-full border border-danger-border bg-danger-subtle px-1.5 text-[0.8125rem] leading-5 font-semibold text-danger tabular-nums"
                  >
                    {failedCount}
                  </span>
                  <span className="sr-only">, {t('tabs.findings', { count: failedCount })}</span>
                </>
              ) : null}
            </Tab>
          </TabList>
          <TabPanel value="document">
            <section aria-labelledby="preview-heading" className="flex flex-col gap-3">
              <SectionHeading id="preview-heading" level={2} className="sr-only">
                {t('tabs.document')}
              </SectionHeading>
              {preview}
            </section>
          </TabPanel>
          <TabPanel value="data">
            <section id="document-data" aria-labelledby="data-heading" className="flex flex-col gap-3">
              <SectionHeading id="data-heading" level={2} className="sr-only">
                {t('tabs.data')}
              </SectionHeading>
              {data}
            </section>
          </TabPanel>
        </Tabs>
      )}

      <ReviewJournal id={document.id} />
      <StageHistory document={document} />

      {actions.length > 0 ? (
        <div
          role="region"
          aria-label={t('actions.label')}
          className="sticky bottom-0 z-20 -mx-4 border-t border-border bg-surface px-4 py-3 sm:-mx-6 sm:px-6 lg:-mx-10 lg:px-10"
        >
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <p className="text-sm text-fg-muted max-sm:hidden" aria-live="polite">
              {editable && isDirty
                ? t('actions.dirty')
                : editable && snapshot.extracted
                  ? t('actions.pristine')
                  : actions.length === 1 && actions[0] === 'retry'
                    ? t('actions.retryHint')
                    : t('actions.hint')}
            </p>
            {/* Below 640 px: two equal columns, secondary actions above the approval. */}
            <div className="grid w-full grid-cols-2 gap-2 sm:flex sm:w-auto sm:flex-wrap sm:justify-end [&>*]:max-sm:w-full [&>*]:max-sm:px-2 [&>*:last-child:nth-child(odd)]:max-sm:col-span-2">
              {actions.includes('reclassify') ? (
                <Button icon={Tags} onClick={() => { open({ kind: 'reclassify', version: document.version }); }}>
                  {t('actions.reclassify')}
                </Button>
              ) : null}
              {actions.includes('reject') ? (
                <Button variant="dangerSubtle" icon={Ban} onClick={() => { open({ kind: 'reject', version: document.version }); }}>
                  {t('actions.reject')}
                </Button>
              ) : null}
              {editable && isDirty ? (
                <Button variant="ghost" icon={RotateCcw} onClick={() => { form.reset(); setFormError(null); }}>
                  {t('actions.undo')}
                </Button>
              ) : null}
              {actions.includes('retry') ? (
                <Button
                  variant="primary"
                  icon={RotateCw}
                  loading={action.isPending && action.variables.action === 'retry'}
                  onClick={() => {
                    retryWasStuck.current = isStuckRetry(document);
                    action.mutate({ action: 'retry', id: document.id, request: { version: document.version } });
                  }}
                >
                  {t('actions.retry')}
                </Button>
              ) : null}
              {/* Disabled while the form has corrections; on a phone it then gives its place to "undo". */}
              {actions.includes('approve') && !(editable && isDirty && !roomy) ? (
                <Button
                  variant={editable && isDirty ? 'secondary' : 'primary'}
                  icon={Check}
                  disabled={editable && isDirty}
                  loading={action.isPending && dialog === null && action.variables.action === 'approve'}
                  onClick={approvePlain}
                >
                  {t('actions.approve')}
                </Button>
              ) : null}
              {actions.includes('approve_with_corrections') && isInvoice ? (
                <Button
                  variant={isDirty || !snapshot.extracted ? 'primary' : 'secondary'}
                  icon={PencilLine}
                  disabled={!isDirty && Boolean(snapshot.extracted)}
                  loading={checking}
                  onClick={approveWithCorrections}
                >
                  {t('actions.approveWithCorrections')}
                </Button>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}

      <Dialog
        open={dialog !== null}
        onOpenChange={(isOpen) => {
          if (!isOpen) setDialog(null);
        }}
      >
        {dialog?.kind === 'approve' ? (
          <ApproveDialog
            mode={dialog.mode}
            changes={dialog.mode === 'corrections' ? dialog.changes : []}
            findings={
              dialog.mode === 'plain'
                ? liveIndex.failed
                : dialog.validation
                  ? dialog.validation.findings.filter((finding) => !finding.passed)
                  : formIndex.failed
            }
            notes={
              dialog.mode === 'corrections' && dialog.validation
                ? dialog.validation.findings.filter(isInfoFinding)
                : (dialog.mode === 'plain' ? liveIndex : formIndex).notes
            }
            validated={dialog.mode === 'corrections' && dialog.validation !== null}
            passedCount={dialog.mode === 'corrections' && dialog.validation ? dialog.validation.findings.filter((finding) => finding.passed && !isInfoFinding(finding)).length : 0}
            fieldStates={dialog.mode === 'corrections' && dialog.validation ? dialog.validation.fieldStates : []}
            uncertainLeft={dialog.mode === 'corrections' && dialog.validation ? 0 : uncertainLeft(dialog.mode === 'corrections' ? dialog.changes : [])}
            hasExtracted={Boolean(snapshot.extracted)}
            pending={action.isPending}
            error={action.error}
            onConfirm={confirmApprove}
            returnFocusTo={focusAfterDialog}
          />
        ) : null}
        {dialog?.kind === 'reject' ? (
          <RejectDialog
            returnFocusTo={focusAfterDialog}
            pending={action.isPending}
            error={action.error}
            onConfirm={(reason, note) => {
              action.mutate({ action: 'reject', id: document.id, request: { version: dialog.version, reason, ...(note ? { note } : {}) } });
            }}
          />
        ) : null}
        {dialog?.kind === 'reclassify' ? (
          <ReclassifyDialog
            returnFocusTo={focusAfterDialog}
            current={(KNOWN_DOC_TYPES as readonly string[]).includes(document.docType ?? '') ? (document.docType as KnownDocType) : null}
            department={document.department ?? null}
            assigned={Boolean(document.reviewAssignment?.assignee ?? document.reviewAssignment?.dueOn)}
            user={user}
            pending={action.isPending}
            error={action.error}
            onConfirm={(docType) => {
              action.mutate({ action: 'reclassify', id: document.id, request: { version: dialog.version, docType } });
            }}
          />
        ) : null}
      </Dialog>
    </div>
  );
}

/**
 * Why there is no data to show: the pipeline stopped, is still on its way, the document was
 * rejected without it, or (in review) the type is unknown or nothing was read.
 */
export function noDataText(document: Pick<DetailDocument, 'status' | 'docType'>, t: ReturnType<typeof useTranslation<'document'>>['t']): string {
  if (document.status === 'FAILED') return t('data.failed');
  if ((PROCESSING_STATUSES as readonly string[]).includes(document.status)) return t('data.notYet');
  if (document.status === 'REJECTED') return t('data.rejected');
  if (document.docType === 'unknown') return t('data.unknownType');
  if (document.docType && document.docType !== 'invoice') return t('data.notRead');
  return t('data.notYet');
}
