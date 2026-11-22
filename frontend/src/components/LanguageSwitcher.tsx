import { useTranslation } from 'react-i18next';

import { changeLanguage, currentLanguage, type Language } from '../lib/i18n';
import { SegmentedControl, type SegmentedOption } from './SegmentedControl';

// Language names are written in their own language, so they are not translated.
const OPTIONS: readonly SegmentedOption<Language>[] = [
  { value: 'pl', label: 'PL', srDescription: 'polski', lang: 'pl' },
  { value: 'en', label: 'EN', srDescription: 'English', lang: 'en' },
];

export function LanguageSwitcher() {
  // useTranslation re-renders this component when the language changes.
  const { t } = useTranslation();

  return (
    <SegmentedControl
      legend={t('language.label')}
      options={OPTIONS}
      value={currentLanguage()}
      onChange={(language) => {
        void changeLanguage(language);
      }}
    />
  );
}
