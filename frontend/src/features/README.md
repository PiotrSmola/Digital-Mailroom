# Building a view

How the views of the panel (Inbox, Document, Errors, Statistics) are built on the
foundation. Read `docs/api/README.md` first: it is the contract, and this file only says
how the panel uses it. Everything below already exists; a view adds its own files and
touches shared code only where this file says so.

## Where things live

| Path | What |
|---|---|
| `features/<view>/` | the view: page component, its hooks, its `*.graphql`, its tests |
| `locales/{pl,en}/<view>.json` | the view's texts (namespace `inbox`, `document`, `failed`, `stats`) |
| `routes.tsx` | routes are registered already: `/`, `/documents/:id`, `/failed`, `/stats` |
| `components/Page.tsx` | the frame of every view (heading, description, actions, spacing) |
| `components/ui/` | the UI kit; see the catalogue at `/dev/kit` (dev server only) |
| `api/` | REST calls, GraphQL client, query keys, live invalidation, `useDocumentAction` |
| `lib/codes.ts`, `lib/format.ts` | translating contract codes; formatting amounts, dates, sizes |
| `mocks/` | the mock API (MSW) used by the dev preview and by every test |

Each view owns its folder and its namespace files, so views can be built in parallel
without touching each other. Shared files (`components/ui`, `api`, `lib`, `mocks`,
`locales/*/common.json`, `locales/*/contract.json`) change only for something every view
needs; keep such changes small and mention them.

The placeholder page (`<View>Page.tsx` with `<ViewPlaceholder />`) documents what the view
reads and writes; replace its body, keep the export name.

## A view in five parts

### 1. Page frame

```tsx
export function FailedPage() {
  const { t } = useTranslation('failed');
  return (
    <Page headingId="failed-heading" title={t('title')} description={t('description')} actions={...}>
      ...content...
    </Page>
  );
}
```

`Page` renders the only `<h1>` (focus moves there after navigation), sets the document
title (`Błędy · Digital Mailroom`), and keeps the spacing rhythm: 24 px (`gap-6`) between
the header and the content and between top-level blocks. Use `<h2>` for sections inside.
Long values in the title (file names) wrap; do not truncate them.

### 2. Data: GraphQL operations and query hooks

- Write the operation in a `.graphql` file next to the code, e.g.
  `features/failed/failedDocuments.graphql`, and run `npm run codegen` (inside a container,
  see "Commands"). It writes `failedDocuments.generated.ts` next to it with the result and
  variable types and a typed `FailedDocumentsDocument`. Commit both; `codegen:check` in the
  gate fails when they drift. Never edit generated files or `src/api/generated/`.
- Select only the fields the view shows. Use fragments for shared row shapes inside the
  view's own `.graphql`.
- One hook per query, in the view folder:

```ts
export function useFailedDocuments(variables: FailedDocumentsQueryVariables) {
  return useQuery({
    queryKey: queryKeys.failed.list(variables),
    queryFn: ({ signal }) => gqlRequest(FailedDocumentsDocument, variables, signal),
    placeholderData: keepPreviousData, // paging keeps the old page until the new one is in
  });
}
```

- Query keys come from `api/queryKeys.ts` only. Live events invalidate by prefix:
  `['documents', 'list', ...]` (every list, including the navigation counts),
  `['documents', 'detail', id]`, `['failedDocuments', ...]`, `['stats', ...]`.
- **Detail queries keep the GraphQL result as their data**: `{ document: {...} | null }`
  under `queryKeys.documents.detail(id)`, with `version` selected. The live invalidation
  compares `document.version` with the event's version to ignore stale events.
- Paging: the contract pages forwards only (`page: {first, after}`). Keep the cursors of
  the pages visited in state to go back; reset to the first page when the filter changes;
  on `invalid_cursor` go back to the first page. `Pagination` renders the controls.
- Filters belong in the URL (`useSearchParams`), so reload and back/forward keep them.
  Query and hash changes do not move focus (only path changes do).

### 3. Live updates

Nothing to wire: the shell keeps the WebSocket open and turns events into invalidations
(`api/liveUpdates.ts`), batched (250 ms) and with statistics at most every 10 s. A view
only has to:

- not jump under the pointer: the Inbox keeps the current page and announces new rows
  politely (`aria-live="polite"`, "1 new document") instead of moving focus;
- in the detail view, check `useDocumentRemoved(id)` when `document` comes back null:
  "no longer available to you" (it moved out of the user's scope) versus "not found".
  `useDocumentAction` also marks it after a reviewer reclassifies a document into another
  department, so the acting tab says the same at once.

Every `hello` of the socket (the first one too) refetches all document queries, and a
status change refetches the lists even when the open detail already has that version.

### 4. Writes: actions and uploads

- Review actions go through `useDocumentAction()` (`api/useDocumentAction.ts`) and always
  send the `version` the user saw:

```ts
const action = useDocumentAction({ onSuccess: () => toast({ tone: 'success', title: t('approved') }) });
action.mutate({ action: 'approve', id, request: { version: document.version } });
```

  On success it refetches the document and the lists. On a stale answer
  (`document_version_conflict`, `document_not_*`) it refetches and shows a notification;
  the view shows the fresh state. Other errors stay in `action.error`: show them next to
  the action (`errorMessage(error)`), and map `details.errors[]` of
  `invalid_document_data` to form fields by path (`lines[0].netValue`) with
  `fieldErrorMessage(type)`.
- Show exactly the buttons in `availableActions`; do not re-derive them from the status.
  Since contract 1.1 that includes `retry` for an **admin** on a document stuck in a
  processing status (RECEIVED..EXTRACTED, unchanged for 15 minutes; fixtures 03 and 07,
  and in a live mock also 11 and 12), and `approve` without data for a known type other
  than invoice (`final` stays null). A stuck retry keeps the status (the stage is queued
  again; `resumedStage` says which); `409 document_not_stuck` is handled as a stale answer.
- Upload: `uploadDocument(file)`; `409 duplicate_document` carries the existing
  document's id (`error.documentId`) for a link. Invalidate `queryKeys.documents.lists`
  after a successful upload (the `document.created` event does it too, later).
- Forms: React Hook Form + Zod (`zodResolver`), with Zod messages as translation keys
  translated when shown (see `features/login/LoginPage.tsx`). Field components
  (`TextField`, `SelectField`, `TextAreaField`, `Checkbox`) take `error` and spread
  `register(...)`. Amounts stay strings end to end; never `Number()` them for display
  or for sending.
- Upload: the same bytes are a `409 duplicate_document` for good, also when the first
  upload was rejected; link to `error.documentId` (it may be outside the user's scope).

### Invoice data: the shared schema, validate, approve

`lib/invoiceSchema.ts` is **the** invoice schema of the panel; do not write another one.

- `invoiceFormSchema` (with `zodResolver`) validates the form values
  (`InvoiceFormValues`: every value a string as typed, `paid` a boolean). It accepts what
  people type (`1 234,50`, `PL 583-274-10-92`, an account with spaces) and guarantees
  that `toInvoiceInput(values)` is a valid `InvoiceInput`. Its messages are
  `validation.*` keys of the `contract` namespace: show them with
  `validationMessage(error.message)` (`lib/codes.ts`).
- `toInvoiceFormValues(final ?? extracted)` gives the starting values (`null`: an empty
  invoice to type in); `toInvoiceInput(values)` the body for approve and validate;
  `parseInvoiceForm(values)` both in one step, with contract paths for errors.
- Pieces for extending: `partyFormSchema`, `lineFormSchema`, `rateTotalFormSchema`,
  `paymentFormSchema`, `emptyLineValues`, `emptyRateTotalValues`. A row that keeps extra
  keys (e.g. `origin`, the extracted row it came from) extends the row schema, because
  Zod drops unknown keys: `invoiceFormSchema.extend({ lines: z.array(lineFormSchema.extend({
  origin: z.number().nullable() })).min(1, 'validation.minLines') })`.
- `invoiceInputSchema` is the request body exactly as openapi.yaml defines it (tests,
  checks before sending); `INVOICE_PATTERNS` are the contract's patterns.
- The schema checks formats only. Whether the invoice adds up is for the rules on the
  server: **before showing the confirmation of "approve with corrections", call
  `validateDocumentData(id, { data })`** (`POST /validate`, nothing is saved) and show in
  the dialog the changed fields plus the remaining failed findings (`findingMessage`) and
  field states of the answer. Approval is allowed anyway. Approving the same `data` stores
  exactly that answer as `Document.finalFindings` / `finalFieldStates`: select them to show
  an approved document's checks (empty when `final` equals `extracted`). A
  `422 invalid_document_data` from validate carries field errors like approve does; a
  stale answer (`409 document_not_reviewable`, `document_type_required`, ...) goes
  through `reportStaleDocument` (refetch and a notification) instead of opening the dialog.
- A plain "approve" asks first while a rule failed **or fields are still `uncertain`**, and
  goes straight through only when the checks confirmed everything.
- Field states and findings: a finding's `field` may point at an absent optional value
  (`payment.bankAccount` with `bank_account`/`missing`), which has no field-state row:
  show it at that field anyway (`FindingIndex.field` gives `state: null` with the
  findings). Since contract 1.2 a state says what it rests on (`basis` `xml` /
  `source_text` / `rule`, `start`/`end`, `rule`); select those fields with `path` and `state`.

### Preview of the original file

- PDFs and images: the page PNGs (`pages[].url` in an `<img>`, served inline).
- KSeF XML is always served as an attachment (`nosniff`, CSP sandbox): never put
  `file.url` in an `<iframe>`. Fetch it with `fetchDocumentText(file.url, signal)`
  (`api/documents.ts`, inside a query) and render the text in a `<pre>` (wrapping,
  scrollable), with a download link to `file.downloadUrl`. E-mails: a download link only.
- Files are cached `private, no-cache` with an ETag: the browser revalidates by itself.
  Keep the text under `queryKeys.documents.file(id)`, outside `detail(id)`: live events
  refetch the detail prefix, and the file never changes.

### 5. States

Every data area has a designed loading, empty and error state:

- loading: `LoadingState` with `Skeleton`s in the shape of the content (no spinners in the
  middle of the page);
- empty: `EmptyState` saying what the place is for and, if possible, an action (upload,
  clear filters);
- error: `ErrorState error={query.error} onRetry={() => void query.refetch()}`;
- background refetches keep showing the data (no skeleton flash).

## Texts and formatting

- All UI text comes from the view's namespace: `useTranslation('failed')`, keys added to
  **both** `pl` and `en` files with identical structure (the parity test fails
  otherwise). Polish is the source. Use plain sentence case and refer to automated reading
  as "odczytano automatycznie". Error messages say what happened and what to do.
- Contract codes are never shown raw and never translated in a view namespace:
  `enumLabel('DocType', doc.docType)`, `StatusBadge`, `FieldStateBadge`,
  `errorMessage(error)`, `findingMessage(finding)`, `vatRateLabel`, `paymentFormLabel`.
  A new code in the contract needs its key in `locales/*/contract.json`
  (`contract.test.ts` checks every enum of the schema).
- Formatting with `lib/format.ts` and `currentLanguage()`: `formatAmount` (decimal strings,
  exact), `formatDate` (`YYYY-MM-DD`), `formatDateTime` (Europe/Warsaw), `formatBytes`,
  `formatDuration`, `formatRatio`, `formatCount`. Data read from documents (names,
  numbers) is shown as is, not translated.

## Look and layout

- Only tokens: Tailwind classes backed by `styles/tokens.css` (`bg-surface`, `text-fg-muted`,
  `border-border`, status tones `*-neutral|progress|warning|success|danger`). No raw
  colours, no gradients, no shadows except overlays (`shadow-overlay`). Borders separate.
- Status is never colour alone: icon + text (`StatusBadge`), or text with the tone.
- Buttons: `Button` (`primary` for the one main action of an area, `secondary`, `ghost`,
  `danger`, `dangerSubtle`); links: `TextLink` (`standalone` for a link on its own line);
  a link that looks like a button: `buttonClasses(...)`.
- Responsive: design from 375 px up. Inbox: a table from 768 px (`TableScroller` +
  `Table`), cards below. Details: two columns (preview | data) from 1024 px, below that
  `Tabs` ("Dokument" / "Dane"). Touch targets at least 44 px (`size="sm"` buttons only in
  dense desktop tables). The side navigation is above 1024 px; below, the menu panel.
- Dialogs (`Dialog` + `DialogContent title description`) for confirmations (reject with a
  reason); focus handling is built in. Focus returns to the `DialogTrigger`, or, for a
  controlled dialog opened from state, to the element that had the focus when it opened
  (the button that set the state). When that element is gone by the time the dialog
  closes (a menu item, a row that re-rendered), pass `returnFocusTo={ref}`.
- `Badge` (and `StatusBadge`) stay on one line and truncate; pass `wrap` where a long
  translated label must be readable in full (narrow columns, error codes). Toasts (`toast(...)`) for results of actions,
  `Notice` for messages that stay in the page.

## Accessibility checklist

One `h1` (from `Page`), headings in order; every control labelled; errors tied with
`aria-describedby` (the field components do it); real `<table>` with `<th scope>`;
`aria-sort` on sorted columns (`SortableHeaderCell`); live changes announced politely
without moving focus; keyboard-only use works (try it); both themes and 200 % zoom keep
everything readable; `prefers-reduced-motion` is respected globally.

## Tests

- Vitest + Testing Library over the real mock API (`src/test/server.ts`, MSW in Node):
  `renderApp('/failed', { user: ACCOUNTING_REVIEWER })` renders the whole app signed in
  (`user: null` for no session, `primeSession: false` to go through `/api/auth/me`).
- Shape the data through `mockDb` (`src/test/server.ts`): `mockDb.find(id)`,
  `mockDb.all()`, `mockDb.signInAs(...)`; the pipeline is manual in tests:
  `mockDb.runPendingSteps()` (one stage) or `mockDb.settle()`. `mockDb.reset()` runs
  after every test.
- `MockDb` takes a `now` option (the clock for stuck documents); `mockDb.validate` and the
  rule port in `mocks/rules.ts` give the backend's findings (checked against the fixtures).
- Sign-in in the mock is rate-limited like the contract (5 failures per e-mail in 15
  minutes, then `429 too_many_requests`; `errorMessage` adds when to try again).
- Errors: `server.use(http.post('*/api/documents/:id/approve', () => HttpResponse.json({ code: 'internal_error' }, { status: 500 }), { once: true }))`.
- Query by role and name, assert what a user perceives (text, roles, states, focus).
- Fixtures (`docs/api/fixtures/documents`, admin view): 14 documents in every status;
  the accounting reviewer sees 10 of them (01-07, 09, 10, 11). `README.md` there lists
  what each one shows (rule failures, unsupported variant, failures, rejection...).
- Uploads in tests: `new File([...], 'name.pdf')` works (the setup swaps in Node's
  `File`/`FormData`).
- The mock follows the contract; if a view needs behaviour the mock lacks, add it to
  `mocks/db.ts`/`mocks/handlers.ts` exactly as the contract describes, with a test in
  `mocks/mocks.test.ts`. Never change `docs/api` from a view.

## Screenshots and end-to-end

- `scripts/e2e` runs Playwright (pinned image) against the panel on the mock API;
  `scripts/e2e --screenshots` also writes PNGs to `frontend/test-results/screenshots/`.
  Add your view to `e2e/screenshots.spec.ts` (375 and 1280 px, light and dark) and an axe
  check (`expectNoAxeViolations`) to `e2e/` for its main states.
- Look at every screenshot before calling a view done: both themes, both widths, long
  values, empty and error states.

## Commands

Everything runs in containers (nothing on the host):

```sh
bash scripts/dev-panel.sh          # preview on mocks: http://127.0.0.1:8090/ (admin@wektra.example / demo)
bash scripts/check.sh              # the whole gate (backend and frontend)
bash scripts/e2e.sh [--screenshots]

# A quick loop in the preview container (source is mounted):
docker compose -p digital-mailroom-mock -f compose.mock.yaml exec web-mock npm run codegen
docker compose -p digital-mailroom-mock -f compose.mock.yaml exec web-mock npx vitest run src/features/failed
docker compose -p digital-mailroom-mock -f compose.mock.yaml exec web-mock npm run lint
```

New npm dependencies only after agreeing on them (lockfile changes conflict between
parallel branches).
