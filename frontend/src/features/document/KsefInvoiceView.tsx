// A KSeF invoice laid out like a printed one (parties side by side, the line table, the
// VAT summary, the amount due): the readable stand-in for a page image, which XML files
// do not have.
import { useId } from 'react';
import { useTranslation } from 'react-i18next';

import { Table, TableBody, TableCell, TableHead, TableHeaderCell, TableRow, TableScroller } from '../../components/ui/Table';
import { paymentFormLabel, vatRateLabel } from '../../lib/codes';
import { formatAmount, formatDate, formatDecimal } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DetailInvoiceFragment } from './documentDetail.generated';
import { formatBankAccount, formatNip } from './fields';

function Party({ title, party }: { title: string; party: DetailInvoiceFragment['seller'] }) {
  const { t } = useTranslation('document');
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <h4 className="text-sm text-fg-muted">{title}</h4>
      <p className="font-semibold break-words text-fg">{party.name}</p>
      <p className="text-fg tabular-nums">
        {t('fields.nip')} {formatNip(party.nip)}
      </p>
      <p className="break-words text-fg">{party.addressLine1}</p>
      {party.addressLine2 ? <p className="break-words text-fg">{party.addressLine2}</p> : null}
      {party.countryCode !== 'PL' ? <p className="text-fg">{party.countryCode}</p> : null}
    </div>
  );
}

export function KsefInvoiceView({ invoice }: { invoice: DetailInvoiceFragment }) {
  const { t } = useTranslation('document');
  const language = currentLanguage();
  const id = useId();
  const linesId = `${id}-lines`;
  const ratesId = `${id}-rates`;
  const money = (value: string) => formatAmount(value, language);

  return (
    <article aria-labelledby={`${id}-title`} className="flex flex-col gap-5 rounded-md border border-border bg-surface p-4 sm:p-5">
      <header className="flex flex-col gap-2">
        <h3 id={`${id}-title`} className="text-lg font-semibold break-words text-fg">
          {t('ksef.title', { number: invoice.number })}
        </h3>
        <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-0.5 text-sm">
          <dt className="text-fg-muted">{t('fields.issueDate')}</dt>
          <dd className="text-fg">
            {formatDate(invoice.issueDate, language)}
            {invoice.placeOfIssue ? `, ${invoice.placeOfIssue}` : ''}
          </dd>
          <dt className="text-fg-muted">{t('fields.saleDate')}</dt>
          <dd className="text-fg">{formatDate(invoice.saleDate, language)}</dd>
        </dl>
      </header>

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <Party title={t('sections.seller')} party={invoice.seller} />
        <Party title={t('sections.buyer')} party={invoice.buyer} />
      </div>

      <div className="flex flex-col gap-2">
        <h4 id={linesId} className="text-sm font-semibold text-fg">
          {t('sections.lines')}
        </h4>
        <TableScroller labelledBy={linesId}>
          {/* Quantity and unit price go under the name, so the table fits a narrow column. */}
          <Table className="text-sm">
            <TableHead>
              <TableRow>
                <TableHeaderCell className="px-3">{t('ksef.lp')}</TableHeaderCell>
                <TableHeaderCell className="px-3">{t('fields.name')}</TableHeaderCell>
                <TableHeaderCell className="px-3 text-right">{t('fields.netValue')}</TableHeaderCell>
                <TableHeaderCell className="px-3">{t('ksef.vat')}</TableHeaderCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {invoice.lines.map((line, row) => (
                <TableRow key={`${String(line.position)}-${String(row)}`} className="align-top">
                  <TableCell className="px-3 tabular-nums">{line.position}</TableCell>
                  <TableCell className="px-3">
                    <span className="block">{line.name}</span>
                    {line.quantity || line.unitNetPrice ? (
                      <span className="block text-fg-muted tabular-nums">
                        {line.quantity ? formatDecimal(line.quantity, language) : ''}
                        {line.unit ? ` ${line.unit}` : ''}
                        {line.quantity && line.unitNetPrice ? ' × ' : ''}
                        {line.unitNetPrice ? money(line.unitNetPrice) : ''}
                      </span>
                    ) : null}
                  </TableCell>
                  <TableCell className="px-3 text-right whitespace-nowrap tabular-nums">{money(line.netValue)}</TableCell>
                  <TableCell className="px-3 whitespace-nowrap">{vatRateLabel(line.vatRate, language)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableScroller>
      </div>

      <div className="flex flex-col gap-2">
        <h4 id={ratesId} className="text-sm font-semibold text-fg">
          {t('sections.rates')}
        </h4>
        <TableScroller labelledBy={ratesId}>
          <Table className="text-sm">
            <TableHead>
              <TableRow>
                <TableHeaderCell className="px-3">{t('fields.rate')}</TableHeaderCell>
                <TableHeaderCell className="px-3 text-right">{t('fields.net')}</TableHeaderCell>
                <TableHeaderCell className="px-3 text-right">{t('fields.vat')}</TableHeaderCell>
              </TableRow>
            </TableHead>
            <TableBody>
              {invoice.rateTotals.map((total, row) => (
                <TableRow key={`${total.rate}-${String(row)}`}>
                  <TableCell className="px-3">{vatRateLabel(total.rate, language)}</TableCell>
                  <TableCell className="px-3 text-right tabular-nums">{money(total.net)}</TableCell>
                  <TableCell className="px-3 text-right tabular-nums">{money(total.vat)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableScroller>
        {invoice.exemptionBasis ? (
          <p className="text-sm text-fg-muted">
            {t('fields.exemptionBasis')}: <span className="text-fg">{invoice.exemptionBasis}</span>
          </p>
        ) : null}
      </div>

      <dl className="ml-auto grid w-full max-w-72 grid-cols-[1fr_auto] gap-x-4 gap-y-1 text-sm">
        <dt className="text-fg-muted">{t('fields.totalNet')}</dt>
        <dd className="text-right text-fg tabular-nums">{money(invoice.totalNet)}</dd>
        <dt className="text-fg-muted">{t('fields.totalVat')}</dt>
        <dd className="text-right text-fg tabular-nums">{money(invoice.totalVat)}</dd>
        <dt className="border-t border-border pt-1.5 font-semibold text-fg">{t('fields.totalGross')}</dt>
        <dd className="border-t border-border pt-1.5 text-right text-base font-semibold text-fg tabular-nums">{money(invoice.totalGross)}</dd>
      </dl>

      <dl className="grid grid-cols-1 gap-x-4 gap-y-1 border-t border-border pt-4 text-sm sm:grid-cols-[auto_1fr]">
        <dt className="text-fg-muted">{t('fields.dueDate')}</dt>
        <dd className="text-fg">{invoice.payment.dueDate ? formatDate(invoice.payment.dueDate, language) : '—'}</dd>
        <dt className="text-fg-muted">{t('fields.form')}</dt>
        <dd className="text-fg">{invoice.payment.form ? paymentFormLabel(invoice.payment.form) : '—'}</dd>
        <dt className="text-fg-muted">{t('fields.bankAccount')}</dt>
        <dd className="break-words text-fg tabular-nums">
          {invoice.payment.bankAccount ? formatBankAccount(invoice.payment.bankAccount) : '—'}
        </dd>
        <dt className="text-fg-muted">{t('fields.paid')}</dt>
        <dd className="text-fg">
          {invoice.payment.paid ? t('payment.paid') : t('payment.unpaid')}
          {invoice.payment.paymentDate ? `, ${formatDate(invoice.payment.paymentDate, language)}` : ''}
        </dd>
      </dl>
    </article>
  );
}
