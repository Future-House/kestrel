import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { ThemeProvider } from '@feathers/components/theme-provider';
import { TooltipProvider } from '@feathers/components/tooltip';
import { App } from './app/App';
import { SessionProvider } from './app/session';
import './index.css';

const root = document.getElementById('root');
if (!root) throw new Error('#root missing');

createRoot(root).render(
  <StrictMode>
    <ThemeProvider defaultTheme="system" storageKey="kestrel-ui-theme">
      <TooltipProvider delayDuration={300}>
        <SessionProvider>
          <App />
        </SessionProvider>
      </TooltipProvider>
    </ThemeProvider>
  </StrictMode>
);
