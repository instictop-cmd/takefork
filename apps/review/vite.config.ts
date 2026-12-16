import fs from 'node:fs';
import path from 'node:path';
import { defineConfig, type Plugin } from 'vite';
import react from '@vitejs/plugin-react';

/**
 * Optional development helper. When `npm run dev` is used, navigation requests are
 * reverse-proxied to a running local TakeFork API so the UI receives the same
 * session cookie + `<meta name="takefork-token">` injection it gets in production.
 * If no API is running, Vite serves the normal index.html and the UI shows an
 * offline message. Override the target with TAKEFORK_API=http://127.0.0.1:<port>.
 */
const API_TARGET = process.env.TAKEFORK_API ?? 'http://127.0.0.1:8765';

function takeforkDevSession(): Plugin {
  return {
    name: 'takefork-dev-session',
    configureServer(server) {
      server.middlewares.use(async (req, res, next) => {
        const rawUrl = req.url ?? '/';
        const pathname = rawUrl.split('?')[0];
        if (req.method !== 'GET' || !(pathname === '/' || pathname.startsWith('/p/'))) {
          next();
          return;
        }
        try {
          const apiRes = await fetch(`${API_TARGET}/`, { headers: { Accept: 'text/html' } });
          if (!apiRes.ok) {
            next();
            return;
          }
          const apiHtml = await apiRes.text();
          const token = /<meta\s+name="takefork-token"\s+content="([^"]*)"/i.exec(apiHtml)?.[1] ?? '';
          const setCookies =
            typeof apiRes.headers.getSetCookie === 'function' ? apiRes.headers.getSetCookie() : [];
          if (setCookies.length > 0) {
            res.setHeader('Set-Cookie', setCookies);
          }
          const templatePath = path.resolve(server.config.root, 'index.html');
          let template = fs.readFileSync(templatePath, 'utf8');
          template = template.replace(
            /<meta\s+name="takefork-token"\s+content="[^"]*"\s*\/?>/i,
            `<meta name="takefork-token" content="${token}" />`,
          );
          const transformed = await server.transformIndexHtml(rawUrl, template);
          res.statusCode = 200;
          res.setHeader('Content-Type', 'text/html; charset=utf-8');
          res.end(transformed);
        } catch {
          // API not running: fall through to Vite's normal HTML (UI shows offline state).
          next();
        }
      });
    },
  };
}

export default defineConfig({
  base: '/',
  plugins: [react(), takeforkDevSession()],
  server: {
    port: 5173,
    strictPort: false,
    proxy: {
      '/v1': {
        target: API_TARGET,
        changeOrigin: true,
        configure(proxy) {
          // The API validates Host and rejects unexpected Origin headers; the dev
          // browser origin (localhost:5173) is not the API origin, so strip it here.
          proxy.on('proxyReq', (proxyReq) => {
            proxyReq.removeHeader('origin');
            proxyReq.removeHeader('referer');
          });
        },
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    target: 'es2022',
  },
});
