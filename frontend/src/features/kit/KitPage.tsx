// Development-only catalogue of the UI kit (route /dev/kit, not in production builds):
// every component in its states, in the current theme and language, for screenshot
// reviews. Texts here are samples, not product copy, so they are not translated.
import { Check, FileUp, Inbox, Trash2 } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { useTranslation } from 'react-i18next';

import { DOCUMENT_STATUSES, FIELD_STATES } from '../../api/enums';
import { ApiError } from '../../api/errors';
import { Page } from '../../components/Page';
import { Badge, FieldStateBadge, StatusBadge } from '../../components/ui/Badge';
import { Button } from '../../components/ui/Button';
import { Dialog, DialogActions, DialogClose, DialogContent, DialogTrigger } from '../../components/ui/Dialog';
import { Checkbox, SelectField, TextAreaField, TextField } from '../../components/ui/Field';
import { Notice } from '../../components/ui/Notice';
import { Pagination } from '../../components/ui/Pagination';
import { EmptyState, ErrorState, LoadingState, Skeleton } from '../../components/ui/States';
import { buttonClasses } from '../../components/ui/styles';
import {
  SortableHeaderCell,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeaderCell,
  TableRow,
  TableScroller,
  type SortDirection,
} from '../../components/ui/Table';
import { Tab, TabList, TabPanel, Tabs } from '../../components/ui/Tabs';
import { TextLink } from '../../components/ui/TextLink';
import { toast } from '../../components/ui/toast-store';
import { enumLabel, findingMessage } from '../../lib/codes';
import { formatAmount, formatDate } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';

function Section({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="flex flex-col gap-4 rounded-lg border border-border bg-surface p-5 sm:p-6">
      <h2 id={id} className="text-lg font-semibold">
        {title}
      </h2>
      {children}
    </section>
  );
}

const ROWS = [
  { id: 'a', name: 'invoice-pdf-0002.pdf', seller: 'Biuro Kosiec sp. z o.o.', gross: '3212.25', date: '2026-09-22', status: 'NEEDS_REVIEW' as const },
  { id: 'b', name: 'invoice-ksef-0001.xml', seller: 'Hurtownia Papieru Lumen S.A.', gross: '12840.00', date: '2026-11-02', status: 'APPROVED' as const },
  { id: 'c', name: 'invoice-image-0001-phone.jpg', seller: '—', gross: '', date: '2026-11-22', status: 'FAILED' as const },
];

export function KitPage() {
  const { t } = useTranslation(['common', 'contract']);
  const language = currentLanguage();
  const [sort, setSort] = useState<SortDirection>('descending');
  const [loading, setLoading] = useState(false);

  return (
    <Page
      headingId="kit-heading"
      title="Komponenty: faktura-korygujaca-KOR-2026-11-0000123456789-Biuro-Kosiec.xml"
      documentTitle="UI kit"
      description="Katalog komponentów panelu (tylko w trybie deweloperskim). Długi tytuł sprawdza łamanie słów w nagłówku."
      actions={
        <>
          <Button icon={FileUp} variant="primary">
            Prześlij dokument
          </Button>
          <Button>Eksportuj</Button>
        </>
      }
    >
      <Section id="kit-buttons" title="Przyciski i linki">
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="primary" icon={Check}>
            {enumLabel('DocumentAction', 'approve')}
          </Button>
          <Button>{enumLabel('DocumentAction', 'approve_with_corrections')}</Button>
          <Button variant="ghost">{t('actions.cancel')}</Button>
          <Button variant="dangerSubtle" icon={Trash2}>
            {enumLabel('DocumentAction', 'reject')}
          </Button>
          <Button variant="danger">Usuń na stałe</Button>
          <Button
            variant="primary"
            loading={loading}
            onClick={() => {
              setLoading(true);
              setTimeout(() => {
                setLoading(false);
              }, 1500);
            }}
          >
            {loading ? 'Zapisywanie…' : 'Zapisz (ładowanie)'}
          </Button>
          <Button disabled>Niedostępny</Button>
          <Button size="sm">Mały</Button>
        </div>
        <p className="max-w-prose">
          Link w tekście: <TextLink to="/">przejdź do skrzynki</TextLink>, a obok zwykły tekst akapitu, żeby
          sprawdzić odstęp pierścienia fokusu.
        </p>
        <div className="flex flex-wrap items-center gap-4">
          <TextLink to="/" standalone>
            {t('notFound.backToInbox')}
          </TextLink>
          <a href="#kit-buttons" className={buttonClasses({ variant: 'secondary' })}>
            Link jako przycisk
          </a>
        </div>
      </Section>

      <Section id="kit-status" title="Statusy i stany pól">
        <div className="flex flex-wrap gap-2">
          {DOCUMENT_STATUSES.map((status) => (
            <StatusBadge key={status} status={status} />
          ))}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {FIELD_STATES.map((state) => (
            <FieldStateBadge key={state} state={state} />
          ))}
          <span className="ml-2 flex items-center gap-1">
            {FIELD_STATES.map((state) => (
              <FieldStateBadge key={state} state={state} compact />
            ))}
          </span>
        </div>
        <div className="flex flex-wrap gap-2">
          <Badge>Neutralny</Badge>
          <Badge tone="info">Informacja</Badge>
          <Badge tone="progress">W toku</Badge>
          <Badge tone="success">Sukces</Badge>
          <Badge tone="warning">Uwaga</Badge>
          <Badge tone="danger">Błąd</Badge>
        </div>
        <p className="max-w-prose text-[0.9375rem]">
          {findingMessage({ code: 'totals', kind: 'gross_mismatch', params: { value: '3212.25', expected: '3221.25' } }, language)}
        </p>
      </Section>

      <Section id="kit-form" title="Formularz">
        <div className="grid gap-5 md:grid-cols-2">
          <TextField label="Numer faktury" defaultValue="150/09/26" hint="Dokładnie tak, jak na dokumencie." />
          <TextField label="NIP sprzedawcy" defaultValue="159697047" error={t('contract:errors.fieldTypes.string_pattern_mismatch')} />
          <SelectField label="Powód odrzucenia" defaultValue="illegible">
            {(['duplicate', 'not_for_organization', 'illegible', 'incorrect_content', 'unsupported_document', 'other'] as const).map(
              (reason) => (
                <option key={reason} value={reason}>
                  {enumLabel('RejectionReason', reason)}
                </option>
              ),
            )}
          </SelectField>
          <TextField label="Pole wyłączone" defaultValue="PLN" disabled />
          <TextAreaField label="Uzasadnienie" fieldClassName="md:col-span-2" placeholder="Np. oferta handlowa, nie faktura." />
          <Checkbox label="Zapłacona" hint="Zaznacz, gdy nic nie zostało do zapłaty." />
        </div>
      </Section>

      <Section id="kit-notices" title="Komunikaty">
        <Notice tone="info" title="Podgląd bez serwera">
          Dane pochodzą z atrapy API.
        </Notice>
        <Notice tone="success">Dokument zatwierdzono.</Notice>
        <Notice tone="warning">{t('live.unavailable')}</Notice>
        <Notice tone="danger" onDismiss={() => undefined}>
          {t('contract:errors.codes.document_version_conflict')}
        </Notice>
        <div className="flex flex-wrap gap-3">
          <Button onClick={() => toast({ tone: 'success', title: 'Dokument zatwierdzono', description: 'invoice-pdf-0002.pdf' })}>
            Powiadomienie: sukces
          </Button>
          <Button
            onClick={() =>
              toast({ tone: 'danger', title: t('document.changed'), description: t('contract:errors.codes.document_version_conflict') })
            }
          >
            Powiadomienie: błąd
          </Button>
          <Dialog>
            <DialogTrigger className={buttonClasses({ variant: 'dangerSubtle' })}>Otwórz okno dialogowe</DialogTrigger>
            <DialogContent title="Odrzucić dokument?" description="Odrzuconego dokumentu nie można później zatwierdzić.">
              <div className="mt-5">
                <SelectField label="Powód" defaultValue="not_for_organization">
                  <option value="not_for_organization">{enumLabel('RejectionReason', 'not_for_organization')}</option>
                  <option value="other">{enumLabel('RejectionReason', 'other')}</option>
                </SelectField>
              </div>
              <DialogActions>
                <DialogClose className={buttonClasses({ variant: 'ghost' })}>{t('actions.cancel')}</DialogClose>
                <DialogClose className={buttonClasses({ variant: 'danger' })}>{enumLabel('DocumentAction', 'reject')}</DialogClose>
              </DialogActions>
            </DialogContent>
          </Dialog>
        </div>
      </Section>

      <Section id="kit-table-title" title="Tabela">
        <TableScroller labelledBy="kit-table-title">
          <Table className="min-w-[40rem]">
            <TableHead>
              <TableRow>
                <TableHeaderCell>Plik</TableHeaderCell>
                <TableHeaderCell>Sprzedawca</TableHeaderCell>
                <TableHeaderCell className="text-right">Brutto</TableHeaderCell>
                <SortableHeaderCell
                  label="Data wystawienia"
                  direction={sort}
                  onSort={() => {
                    setSort(sort === 'ascending' ? 'descending' : 'ascending');
                  }}
                />
                <TableHeaderCell>Status</TableHeaderCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {ROWS.map((row) => (
                <TableRow key={row.id}>
                  <TableCell>
                    <TextLink to={`/documents/${row.id}`}>{row.name}</TextLink>
                  </TableCell>
                  <TableCell>{row.seller}</TableCell>
                  <TableCell className="text-right tabular-nums">{row.gross ? formatAmount(row.gross, language) : '—'}</TableCell>
                  <TableCell className="whitespace-nowrap">{formatDate(row.date, language)}</TableCell>
                  <TableCell>
                    <StatusBadge status={row.status} />
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableScroller>
        <Pagination page={2} pageSize={25} pageCount={25} total={68} hasNext onPrevious={() => undefined} onNext={() => undefined} />
      </Section>

      <Section id="kit-tabs" title="Zakładki">
        <Tabs defaultValue="document">
          <TabList aria-label="Widok dokumentu">
            <Tab value="document">Dokument</Tab>
            <Tab value="data">Dane</Tab>
            <Tab value="history">Historia</Tab>
          </TabList>
          <TabPanel value="document">Podgląd pliku.</TabPanel>
          <TabPanel value="data">Odczytane dane.</TabPanel>
          <TabPanel value="history">Historia etapów.</TabPanel>
        </Tabs>
      </Section>

      <Section id="kit-states" title="Stany widoku">
        <div className="grid gap-5 lg:grid-cols-2">
          <EmptyState icon={Inbox} headingLevel={3} title="Brak dokumentów" body="Prześlij pierwszy dokument albo poczekaj na nowe." action={<Button variant="primary" icon={FileUp}>Prześlij dokument</Button>} />
          <div className="flex flex-col gap-5">
            <ErrorState headingLevel={3} error={new ApiError({ status: 0, code: 'network_error' })} onRetry={() => undefined} />
            <LoadingState>
              <Skeleton className="h-11 w-full" />
              <Skeleton className="h-11 w-full" />
              <Skeleton className="h-11 w-3/4" />
            </LoadingState>
          </div>
        </div>
      </Section>
    </Page>
  );
}
