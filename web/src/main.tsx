import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import App from './App';
import { applyFonts } from './lib/fonts';
import { startSplashMotionSync } from './lib/syncSplashMotion';

startSplashMotionSync();
applyFonts();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
