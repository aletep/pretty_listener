import type { APIRoute } from 'astro';
import { locales } from '@/i18n/content';
import { readBuildDownloadReleases } from '@/release/build-context';

const paths = ['', 'downloads/', 'downloads/versions/', 'privacy/', 'terms/', 'voiceprints/'];

export const GET: APIRoute = async ({ site }) => {
  const base = site ?? new URL('http://localhost:4321');
  const releases = await readBuildDownloadReleases();
  const localizedPaths = [
    ...paths,
    ...releases.map((release) => `downloads/${release.version}/`),
  ];
  const urls = locales.flatMap((locale) =>
    localizedPaths.map((path) => ({
      url: new URL(`/${locale}/${path}`, base).href,
      lastmod: path.startsWith('downloads/') && releases.length > 0
        ? (releases.find((release) => path === `downloads/${release.version}/`) ?? releases[0])
            .created_at.slice(0, 10)
        : undefined,
    })),
  );
  const body = `<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n${urls
    .map(({ url, lastmod }) => `  <url><loc>${url}</loc>${lastmod ? `<lastmod>${lastmod}</lastmod>` : ''}</url>`)
    .join('\n')}\n</urlset>`;

  return new Response(body, {
    headers: { 'Content-Type': 'application/xml; charset=utf-8' },
  });
};
