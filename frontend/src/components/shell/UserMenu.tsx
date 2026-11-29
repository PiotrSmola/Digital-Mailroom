import { ChevronDown, LogOut } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router';

import { useCurrentUser, useSession } from '../../auth/session';
import { enumLabel } from '../../lib/codes';
import { Menu, MenuContent, MenuItem, MenuLabel, MenuSeparator, MenuTrigger } from '../ui/Menu';

function initials(name: string): string {
  const parts = name.trim().split(/\s+/);
  return ((parts[0]?.[0] ?? '') + (parts.length > 1 ? (parts.at(-1)?.[0] ?? '') : '')).toUpperCase();
}

/** The account menu: who is signed in, their role and department, and signing out. */
export function UserMenu() {
  const { t } = useTranslation();
  useTranslation('contract');
  const user = useCurrentUser();
  const { signOut } = useSession();
  const navigate = useNavigate();

  return (
    <Menu>
      {/* The name comes from the screen-reader text ("Account: Anna Nowak"), which contains
          the visible name, so voice control by the visible words still works. */}
      <MenuTrigger
        className="flex min-h-11 min-w-11 items-center gap-2 rounded-md px-1.5 text-fg hover:bg-surface-muted data-[state=open]:bg-surface-muted sm:px-2"
      >
        <span aria-hidden="true" className="grid size-8 shrink-0 place-items-center rounded-full border border-border-strong bg-surface-muted text-sm font-semibold">
          {initials(user.displayName)}
        </span>
        <span aria-hidden="true" className="max-w-56 truncate font-medium max-sm:hidden">
          {user.displayName}
        </span>
        <span className="sr-only">{t('user.menu', { name: user.displayName })}</span>
        <ChevronDown aria-hidden="true" className="size-4 shrink-0 text-fg-muted max-sm:hidden" />
      </MenuTrigger>
      <MenuContent>
        <MenuLabel className="flex flex-col gap-0.5">
          <span className="font-semibold text-fg">{user.displayName}</span>
          <span className="text-sm break-all text-fg-muted">{user.email}</span>
        </MenuLabel>
        <MenuLabel className="pt-0">
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-sm">
            <dt className="text-fg-muted">{t('user.role')}</dt>
            <dd className="text-fg">{enumLabel('UserRole', user.role)}</dd>
            <dt className="text-fg-muted">{t('user.department')}</dt>
            <dd className="text-fg">
              {user.department ? enumLabel('Department', user.department) : t('user.allDepartments')}
            </dd>
          </dl>
        </MenuLabel>
        <MenuSeparator />
        <MenuItem
          onSelect={() => {
            void signOut().then(() => navigate('/login', { replace: true }));
          }}
        >
          <LogOut aria-hidden="true" className="size-4 shrink-0" />
          {t('user.signOut')}
        </MenuItem>
      </MenuContent>
    </Menu>
  );
}
