import type { APIRoute } from 'astro';
import { locales } from '@/i18n/content';

const paths = ['', 'privacy/', 'terms/', 'voiceprints/'];

export const GET: APIRoute = ({ site }) => {
  const base = site ?? new URL('http://localhost:4321');
  const urls = locales.flatMap((locale) => paths.map((path) => new URL(`/${locale}/${path}`, base).href));
  const body = `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls
    .map((url) => `  <url><loc>${url}</loc></url>`)
    .join('\n')}\n</urlset>`;

  return new Response(body, {
    headers: { 'Content-Type': 'application/xml; charset=utf-8' },
  });
};
