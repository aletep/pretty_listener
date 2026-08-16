import path from 'node:path';

import {
  compareReleaseVersions,
  readValidatedDownloadArchive,
  readValidatedDownloadRelease,
} from './downloads';

export function releaseBuildRoots() {
  const landingRoot = path.resolve(
    process.env.PRETTY_LISTENER_LANDING_ROOT ?? process.cwd(),
  );
  const repositoryRoot = path.resolve(
    process.env.PRETTY_LISTENER_REPOSITORY_ROOT ?? path.join(landingRoot, '../..'),
  );
  return { landingRoot, repositoryRoot };
}

export function readBuildDownloadRelease(options: { required?: boolean } = {}) {
  const roots = releaseBuildRoots();
  return readValidatedDownloadRelease({
    directory: path.join(roots.landingRoot, 'release-downloads'),
    productRoot: roots.repositoryRoot,
    required: options.required,
  });
}

export async function readBuildDownloadReleases(
  options: { required?: boolean } = {},
) {
  const roots = releaseBuildRoots();
  const current = await readValidatedDownloadRelease({
    directory: path.join(roots.landingRoot, 'release-downloads'),
    productRoot: roots.repositoryRoot,
    required: options.required,
  });
  if (!current) return [];
  const archived = await readValidatedDownloadArchive({
    directory: path.join(roots.landingRoot, 'release-archive'),
    productRoot: roots.repositoryRoot,
  });
  const nonHistorical = archived.find(
    (item) => compareReleaseVersions(item.version, current.version) >= 0,
  );
  if (nonHistorical) {
    throw new Error(
      `Archived release ${nonHistorical.version} must precede current release ${current.version}`,
    );
  }
  return [current, ...archived];
}
