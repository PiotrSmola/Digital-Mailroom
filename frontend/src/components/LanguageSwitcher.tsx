import { useTranslation } from 'react-i18next';

import { changeLanguage, isLanguage, type Language } from '../lib/i18n';
import { SegmentedControl, type SegmentedOption } from './SegmentedControl';

// Language names are written in their own language, so they are not translated.
const OPTIONS: readonly SegmentedOption<Language>[] = [
  { value: 'pl', label: 'PL', srDescription: 'polski', lang: 'pl' },
  { value: 'en', label: 'EN', srDescription: 'English', lang: 'en' },
];

export function LanguageSwitcher() {
  const { t, i18n } = useTranslation();
  const current = isLanguage(i18n.resolvedLanguage) ? i18n.resolvedLanguage : 'pl';

  return (
    <SegmentedControl
      legend={t('language.label')}
      options={OPTIONS}
      value={current}
      onChange={(language) => {
        void changeLanguage(language);
      }}
    />
  );
}
