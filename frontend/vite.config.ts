import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

/**
 * Vite 6 rejects requests whose Host header it does not recognise, which is a
 * sensible default — it stops a dev server being reached through an arbitrary
 * hostname. A cloudflared tunnel assigns a random subdomain each time it opens,
 * so the domain suffix is allowed rather than any specific host.
 *
 * Bound to 0.0.0.0 so the tunnel can reach the server at all.
 */
export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    allowedHosts: ['.trycloudflare.com', 'localhost', '127.0.0.1'],
  },
  preview: {
    host: '0.0.0.0',
    port: 5173,
    allowedHosts: ['.trycloudflare.com', 'localhost', '127.0.0.1'],
  },
});
