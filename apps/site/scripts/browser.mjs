// Shared Playwright helper: uses an installed Chrome/Chromium via playwright-core.
import { chromium } from 'playwright-core';
import { chromeExecutablePath } from './lib.mjs';

export async function launchBrowser({ args = [] } = {}) {
  return chromium.launch({
    executablePath: chromeExecutablePath(),
    headless: true,
    args: ['--no-first-run', '--no-default-browser-check', '--disable-background-networking', ...args],
  });
}
