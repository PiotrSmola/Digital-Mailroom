import { useTranslation } from 'react-i18next';

import { LanguageSwitcher } from './LanguageSwitcher';
import { ThemeSwitcher } from './ThemeSwitcher';
import { cn } from './ui/cn';

interface DisplaySettingsProps {
  className?: string;
  /**
   * Visible captions above the switchers (the mobile menu, where the theme options show
   * icons only). Screen readers already get the names from the groups' legends.
   */
  captions?: boolean;
}

/** Theme and language switchers as one named group (header, mobile menu, sign-in). */
export function DisplaySettings({ className, captions = false }: DisplaySettingsProps) {
  const { t } = useTranslation();
  const caption = (text: string) =>
    captions ? (
      <span aria-hidden="true" className="text-sm font-medium text-fg-muted">
        {text}
      </span>
    ) : null;
  return (
    <div role="group" aria-label={t('header.settings')} className={cn('flex flex-wrap items-center gap-2', className)}>
      <div className="flex flex-col gap-1.5">
        {caption(t('theme.label'))}
        <ThemeSwitcher />
      </div>
      <div className="flex flex-col gap-1.5">
        {caption(t('language.label'))}
        <LanguageSwitcher />
      </div>
    </div>
  );
}
