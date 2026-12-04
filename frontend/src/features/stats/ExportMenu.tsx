// "Export approved invoices" in the header of the statistics: one button, the two formats
// in its menu, for the period the page shows. The file is fetched (an error becomes a
// notification, never a page of raw JSON) and handed to the browser as a download.
import { useMutation } from '@tanstack/react-query';
import { ChevronDown, Download, FileCode, FileSpreadsheet } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { downloadInvoiceExport, type ExportFormat } from '../../api/exports';
import { Button } from '../../components/ui/Button';
import { Menu, MenuContent, MenuItem, MenuLabel, MenuTrigger } from '../../components/ui/Menu';
import { toast } from '../../components/ui/toast-store';
import { errorMessage } from '../../lib/codes';
import { formatDate } from '../../lib/format';
import { currentLanguage } from '../../lib/i18n';
import type { DayRange } from './range';

const FORMATS = [
  { format: 'csv', icon: FileSpreadsheet },
  { format: 'xml', icon: FileCode },
] as const satisfies readonly { format: ExportFormat; icon: unknown }[];

export function ExportMenu({ range }: { range: DayRange }) {
  const { t } = useTranslation('stats');
  const language = currentLanguage();
  const download = useMutation({
    mutationFn: (format: ExportFormat) => downloadInvoiceExport(format, range),
    onSuccess: ({ skipped }, format) => {
      // The file is complete except for invoices the server could not write: say how many.
      if (skipped > 0) {
        toast({ tone: 'warning', title: t('export.skipped', { count: skipped, format: format.toUpperCase() }) });
      }
    },
    onError: (error) => {
      toast({ tone: 'danger', title: t('export.failed'), description: errorMessage(error) });
    },
  });

  return (
    <Menu>
      <MenuTrigger asChild>
        <Button icon={Download} loading={download.isPending}>
          {t('export.button')}
          <ChevronDown aria-hidden="true" className="-mr-1 size-4 text-fg-muted" />
        </Button>
      </MenuTrigger>
      <MenuContent className="w-80 max-w-[calc(100vw-1rem)]">
        <MenuLabel className="text-sm whitespace-nowrap text-fg-muted">
          {t('export.period', { from: formatDate(range.from, language), to: formatDate(range.to, language) })}
        </MenuLabel>
        {FORMATS.map(({ format, icon: Icon }) => (
          <MenuItem
            key={format}
            className="py-2"
            disabled={download.isPending}
            onSelect={() => {
              download.mutate(format);
            }}
          >
            <Icon aria-hidden="true" className="size-5 shrink-0 text-fg-muted" />
            <span className="flex flex-col leading-tight">
              <span className="font-medium">{t(`export.${format}`)}</span>
              <span className="text-sm text-fg-muted">{t(`export.${format}Hint`)}</span>
            </span>
          </MenuItem>
        ))}
      </MenuContent>
    </Menu>
  );
}
