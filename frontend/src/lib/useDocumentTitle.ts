import { useEffect } from 'react';
import { useTranslation } from 'react-i18next';

/**
 * Set the document title for the current view: "<view> · <app name>".
 * The app name comes from the locale (`app.name`); index.html only holds the static
 * fallback shown before the app has started.
 */
export function useDocumentTitle(viewTitle: string): void {
  const { t } = useTranslation();
  const appName = t('app.name');

  useEffect(() => {
    document.title = viewTitle ? `${viewTitle} · ${appName}` : appName;
  }, [viewTitle, appName]);
}
