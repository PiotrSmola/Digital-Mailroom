import './styles/index.css';
import './lib/i18n';

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, RouterProvider } from 'react-router';

import { startMocks } from '@mocks/start';
import { createQueryClient } from './api/queryClient';
import { AppProviders } from './app/AppProviders';
import { initTheme } from './lib/theme';
import { routes } from './routes';

initTheme();

const container = document.getElementById('root');
if (!container) throw new Error('Missing #root element in index.html');

// With VITE_API_MOCKS=1 the mock API must answer before the first request (the session
// probe); otherwise this resolves at once.
await startMocks();

const queryClient = createQueryClient();
const router = createBrowserRouter(routes);

createRoot(container).render(
  <StrictMode>
    <AppProviders queryClient={queryClient}>
      <RouterProvider router={router} />
    </AppProviders>
  </StrictMode>,
);
