import 'i18next';

import type { resources } from './lib/i18n';

// Typed translation keys: `t('inbox:title')` and `t('nav.inbox')` (common) are checked
// against the Polish resources.
declare module 'i18next' {
  interface CustomTypeOptions {
    defaultNS: 'common';
    resources: (typeof resources)['pl'];
  }
}
