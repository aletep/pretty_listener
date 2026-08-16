import { defineConfig } from 'astro/config';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import {
  assertPublicDownloadsAreEmpty,
  publishDownloadRelease,
} from './src/release/downloads.ts';

const landingRoot = fileURLToPath(new URL('./', import.meta.url));
const repositoryRoot = path.resolve(landingRoot, '../..');

const downloadPublisher = {
  name: 'pretty-listener-signed-downloads',
  hooks: {
    'astro:build:done': async ({ dir, logger }) => {
      await assertPublicDownloadsAreEmpty();
      const release = await publishDownloadRelease(dir, {
        directory: path.join(landingRoot, 'release-downloads'),
        archiveDirectory: path.join(landingRoot, 'release-archive'),
        productRoot: repositoryRoot,
      });
      logger.info(
        release
          ? `Published ${release.artifacts.length} signed downloads for ${release.version}`
          : 'No signed release staged; published no download binaries',
      );
    },
  },
};

export default defineConfig({
  output: 'static',
  integrations: [downloadPublisher],
  site: process.env.SITE_URL ?? 'http://localhost:4321',
  trailingSlash: 'always',
  build: {
    format: 'directory',
  },
});
