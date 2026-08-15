import { defineConfig } from 'astro/config';
import {
  assertPublicDownloadsAreEmpty,
  publishDownloadRelease,
} from './src/release/downloads.ts';

const downloadPublisher = {
  name: 'pretty-listener-signed-downloads',
  hooks: {
    'astro:build:done': async ({ dir, logger }) => {
      await assertPublicDownloadsAreEmpty();
      const release = await publishDownloadRelease(dir);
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
