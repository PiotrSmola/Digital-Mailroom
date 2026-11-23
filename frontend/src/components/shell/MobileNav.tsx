import { Menu as MenuIcon } from 'lucide-react';
import { useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';

import { DisplaySettings } from '../DisplaySettings';
import { Dialog, DialogContent, DialogTrigger } from '../ui/Dialog';
import { MainNav } from './MainNav';

/**
 * Below 1024 px the side navigation moves into a menu panel opened from the header. It
 * also holds the display settings, which do not fit the narrow header.
 */
export function MobileNav() {
  const { t } = useTranslation();
  const [open, setOpen] = useState(false);
  // After following a link, focus goes to the new page's heading (AppShell), not back to
  // the menu button.
  const navigated = useRef(false);

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (next) navigated.current = false;
        setOpen(next);
      }}
    >
      <DialogTrigger className="-ml-1.5 grid size-11 shrink-0 place-items-center rounded-md text-fg hover:bg-surface-muted lg:hidden">
        <MenuIcon aria-hidden="true" className="size-6" />
        <span className="sr-only">{t('header.openMenu')}</span>
      </DialogTrigger>
      <DialogContent
        variant="sheet"
        title={t('header.menuTitle')}
        onCloseAutoFocus={(event) => {
          if (navigated.current) event.preventDefault();
        }}
      >
        <MainNav
          className="mt-4"
          onNavigate={() => {
            navigated.current = true;
            setOpen(false);
          }}
        />
        <div className="mt-6 border-t border-border pt-5">
          <DisplaySettings captions className="flex-col items-start gap-4" />
        </div>
      </DialogContent>
    </Dialog>
  );
}
