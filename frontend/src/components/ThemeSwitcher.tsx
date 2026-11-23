import { Monitor, Moon, Sun } from 'lucide-react';
import { useTranslation } from 'react-i18next';

import { useThemePreference, type ThemePreference } from '../lib/theme';
import { SegmentedControl, type SegmentedOption } from './SegmentedControl';

export function ThemeSwitcher() {
  const { t } = useTranslation();
  const [preference, setPreference] = useThemePreference();

  const options: SegmentedOption<ThemePreference>[] = [
    { value: 'system', label: t('theme.system'), icon: Monitor },
    { value: 'light', label: t('theme.light'), icon: Sun },
    { value: 'dark', label: t('theme.dark'), icon: Moon },
  ];

  return (
    <SegmentedControl
      legend={t('theme.label')}
      options={options}
      value={preference}
      onChange={setPreference}
    />
  );
}
