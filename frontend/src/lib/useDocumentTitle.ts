import { useEffect } from 'react';

const APP_TITLE = 'Digital Mailroom';

/** Set the document title for the current view: "<view> · Digital Mailroom". */
export function useDocumentTitle(viewTitle: string): void {
  useEffect(() => {
    document.title = viewTitle ? `${viewTitle} · ${APP_TITLE}` : APP_TITLE;
  }, [viewTitle]);
}
