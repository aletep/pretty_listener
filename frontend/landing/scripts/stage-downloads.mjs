import { execFile } from 'node:child_process';
import {
  access,
  copyFile,
  link,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  rename,
  rm,
  stat,
  writeFile,
} from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { promisify } from 'node:util';
import {
  downloadArchiveDirectory,
  downloadStagingDirectory,
  compareReleaseVersions,
  expectedDownloadArtifacts,
  readAndroidApkMetadata,
  readProductVersion,
  readValidatedDownloadRelease,
  sha256File,
  verifyAndroidApkSignature,
  verifyDesktopManifestSignature,
} from '../src/release/downloads.ts';

const execFileAsync = promisify(execFile);
const landing = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const root = path.resolve(landing, '../..');
const productVersion = await readProductVersion(root);
const flutterVersion = await readFlutterVersion(path.join(root, 'frontend/app/pubspec.yaml'));
if (flutterVersion.version !== productVersion) {
  throw new Error(
    `Flutter version ${flutterVersion.version} does not match product ${productVersion}`,
  );
}

const dirtyCheckout = await run(
  'git',
  ['status', '--porcelain=v1', '--untracked-files=all', '--ignore-submodules=none'],
  { cwd: root },
);
if (dirtyCheckout.trim()) {
  throw new Error('Public downloads must be staged from a clean source checkout');
}

const sourceRevision = requiredEnvironment('RELEASE_SOURCE_REVISION').toLowerCase();
if (!/^(?:[0-9a-f]{40}|[0-9a-f]{64})$/.test(sourceRevision)) {
  throw new Error('RELEASE_SOURCE_REVISION must be a full 40- or 64-character revision');
}
const checkoutRevision = (
  await run('git', ['rev-parse', 'HEAD'], { cwd: root })
).trim().toLowerCase();
if (checkoutRevision !== sourceRevision) {
  throw new Error(
    `RELEASE_SOURCE_REVISION ${sourceRevision} does not match checkout ${checkoutRevision}`,
  );
}

const sourceDateEpoch = requiredEnvironment('SOURCE_DATE_EPOCH');
if (!/^(?:0|[1-9]\d*)$/.test(sourceDateEpoch)) {
  throw new Error('SOURCE_DATE_EPOCH must be a non-negative integer');
}
const commitSourceDateEpoch = (
  await run('git', ['show', '-s', '--format=%ct', 'HEAD'], { cwd: root })
).trim();
if (sourceDateEpoch !== commitSourceDateEpoch) {
  throw new Error(
    `SOURCE_DATE_EPOCH ${sourceDateEpoch} does not match commit time ${commitSourceDateEpoch}`,
  );
}
const createdAt = new Date(Number(sourceDateEpoch) * 1000);
if (!Number.isFinite(createdAt.valueOf())) throw new Error('SOURCE_DATE_EPOCH is out of range');

const apksigner = requiredEnvironment('APKSIGNER');
const aapt = requiredEnvironment('AAPT');
const releaseApiBaseUrl = requiredEnvironment('RELEASE_API_BASE_URL');
const releaseOidcIssuer = requiredEnvironment('RELEASE_OIDC_ISSUER');
const releaseMobileClientId = requiredEnvironment('RELEASE_MOBILE_CLIENT_ID');
if (releaseMobileClientId !== 'pretty-listener-mobile') {
  throw new Error('RELEASE_MOBILE_CLIENT_ID must be pretty-listener-mobile');
}
const androidSigner = requiredEnvironment('ANDROID_RELEASE_CERT_SHA256').toLowerCase();
if (!/^[0-9a-f]{64}$/.test(androidSigner)) {
  throw new Error('ANDROID_RELEASE_CERT_SHA256 must be a lowercase or uppercase SHA-256 digest');
}

const expected = expectedDownloadArtifacts(productVersion);
const debSpec = expected.find((item) => item.id === 'linux-deb');
const appImageSpec = expected.find((item) => item.id === 'linux-appimage');
const apkPath = path.resolve(
  process.env.APK_PATH ??
    path.join(root, 'frontend/app/build/app/outputs/flutter-apk/app-release.apk'),
);
const apkMetadataPath = path.resolve(
  process.env.APK_METADATA_PATH ??
    path.join(root, 'frontend/app/build/app/outputs/apk/release/output-metadata.json'),
);
const desktopReleaseDirectory = path.resolve(
  process.env.DESKTOP_RELEASE_DIR ?? path.join(root, 'desktop/dist/release', productVersion),
);
const desktopManifestPath = path.resolve(
  process.env.DESKTOP_RELEASE_MANIFEST_PATH ??
    path.join(desktopReleaseDirectory, 'release-manifest.json'),
);
const desktopManifestSignaturePath = path.resolve(
  process.env.DESKTOP_RELEASE_MANIFEST_SIGNATURE_PATH ??
    path.join(desktopReleaseDirectory, 'desktop-release-manifest.json.sig'),
);
const desktopPublicKeyPath = path.resolve(
  process.env.DESKTOP_RELEASE_PUBLIC_KEY_PATH ??
    path.join(desktopReleaseDirectory, 'desktop-release-public-key.pem'),
);
const sources = new Map([
  ['android-apk', apkPath],
  ['linux-deb', path.resolve(process.env.DEB_PATH ?? path.join(desktopReleaseDirectory, debSpec.name))],
  [
    'linux-appimage',
    path.resolve(process.env.APPIMAGE_PATH ?? path.join(desktopReleaseDirectory, appImageSpec.name)),
  ],
]);
for (const source of [
  ...sources.values(),
  apkMetadataPath,
  desktopManifestPath,
  desktopManifestSignaturePath,
  desktopPublicKeyPath,
]) {
  await access(source);
}

const androidMetadata = await validateAndroidArtifact({
  aapt,
  apkPath,
  metadataPath: apkMetadataPath,
  productVersion,
  buildNumber: flutterVersion.buildNumber,
  sourceRevision,
  apiBaseUrl: releaseApiBaseUrl,
  oidcIssuer: releaseOidcIssuer,
  mobileClientId: releaseMobileClientId,
});
await verifyAndroidApkSignature(apkPath, androidSigner, apksigner);

const desktopManifestText = await readFile(desktopManifestPath, 'utf8');
await verifyDesktopManifestSignature(
  desktopManifestPath,
  desktopManifestSignaturePath,
  desktopPublicKeyPath,
);
const desktopManifest = validateDesktopReleaseManifest(
  JSON.parse(desktopManifestText),
  productVersion,
  sourceRevision,
);
for (const spec of [debSpec, appImageSpec]) {
  const source = sources.get(spec.id);
  const details = await stat(source);
  const digest = await sha256File(source);
  const recorded = desktopManifest.artifacts.find((item) => item.name === spec.name);
  if (!recorded || recorded.size_bytes !== details.size || recorded.sha256 !== digest) {
    throw new Error(`Desktop manifest does not authenticate ${spec.name}`);
  }
}

const temporaryDirectory = await mkdtemp(path.join(landing, '.release-downloads-stage-'));
try {
  const readme = path.join(downloadStagingDirectory, 'README.md');
  await access(readme).then(
    () => copyFile(readme, path.join(temporaryDirectory, 'README.md')),
    () => undefined,
  );
  await copyFile(
    desktopManifestPath,
    path.join(temporaryDirectory, 'desktop-release-manifest.json'),
  );
  await copyFile(
    desktopManifestSignaturePath,
    path.join(temporaryDirectory, 'desktop-release-manifest.json.sig'),
  );
  await copyFile(
    desktopPublicKeyPath,
    path.join(temporaryDirectory, 'desktop-release-public-key.pem'),
  );

  const artifacts = [];
  for (const spec of expected) {
    const source = sources.get(spec.id);
    const target = path.join(temporaryDirectory, spec.name);
    await copyFile(source, target);
    const details = await stat(target);
    artifacts.push({
      ...spec,
      size_bytes: details.size,
      sha256: await sha256File(target),
      ...(spec.id === 'android-apk' ? { signer_sha256: androidSigner } : {}),
    });
  }
  const checksums = `${artifacts
    .map((item) => `${item.sha256}  ${item.name}`)
    .join('\n')}\n`;
  await writeFile(path.join(temporaryDirectory, 'SHA256SUMS'), checksums, 'utf8');
  const manifest = {
    schema_version: 1,
    application: 'Pretty Listener',
    version: productVersion,
    source_revision: sourceRevision,
    created_at: createdAt.toISOString(),
    signed: true,
    provenance: {
      android_application_id: androidMetadata.applicationId,
      android_version_code: androidMetadata.versionCode,
      android_signer_sha256: androidSigner,
      android_api_base_url: androidMetadata.apiBaseUrl,
      android_oidc_issuer: androidMetadata.issuer,
      android_oidc_mobile_client_id: androidMetadata.mobileClientId,
      android_build_source_revision: androidMetadata.sourceRevision.toLowerCase(),
      desktop_manifest_sha256: await sha256File(desktopManifestPath),
      desktop_manifest_signature_sha256: await sha256File(desktopManifestSignaturePath),
      desktop_public_key_sha256: await sha256File(desktopPublicKeyPath),
    },
    artifacts,
  };
  await writeFile(
    path.join(temporaryDirectory, 'release-manifest.json'),
    `${JSON.stringify(manifest, null, 2)}\n`,
    'utf8',
  );
  await readValidatedDownloadRelease({
    directory: temporaryDirectory,
    required: true,
    productRoot: root,
    verifyAndroidSignature: true,
    apksigner,
    aapt,
  });
  const unchanged = await archiveFormerCurrentRelease({
    currentVersion: productVersion,
    candidateDirectory: temporaryDirectory,
    productRoot: root,
    apksigner,
    aapt,
  });
  if (unchanged) {
    await rm(temporaryDirectory, { recursive: true, force: true });
  } else {
    await replaceDirectory(temporaryDirectory, downloadStagingDirectory);
  }
} catch (error) {
  await rm(temporaryDirectory, { recursive: true, force: true });
  throw error;
}

console.log(
  `Staged ${expected.length} signed downloads for ${productVersion} in ${downloadStagingDirectory}`,
);

async function validateAndroidArtifact({
  aapt: executable,
  apkPath: file,
  metadataPath,
  productVersion: version,
  buildNumber,
  sourceRevision: revision,
  apiBaseUrl,
  oidcIssuer,
  mobileClientId,
}) {
  const apkMetadata = await readAndroidApkMetadata(file, executable);
  if (
    apkMetadata.applicationId !== 'com.prettylistener.pretty_listener' ||
    apkMetadata.versionName !== version ||
    apkMetadata.versionCode !== buildNumber ||
    apkMetadata.sourceRevision.toLowerCase() !== revision ||
    apkMetadata.apiBaseUrl !== apiBaseUrl ||
    apkMetadata.issuer !== oidcIssuer ||
    apkMetadata.mobileClientId !== mobileClientId
  ) {
    throw new Error(
      `APK identity or embedded release configuration does not match release inputs`,
    );
  }
  const outputMetadata = JSON.parse(await readFile(metadataPath, 'utf8'));
  const element = outputMetadata?.elements?.[0];
  if (
    outputMetadata?.artifactType?.type !== 'APK' ||
    outputMetadata?.applicationId !== apkMetadata.applicationId ||
    outputMetadata?.variantName !== 'release' ||
    outputMetadata.elements?.length !== 1 ||
    element?.versionName !== apkMetadata.versionName ||
    element?.versionCode !== apkMetadata.versionCode
  ) {
    throw new Error('Flutter Android release metadata does not match the APK');
  }
  return apkMetadata;
}

function validateDesktopReleaseManifest(value, version, revision) {
  if (
    !value ||
    typeof value !== 'object' ||
    value.schema_version !== 1 ||
    value.application !== 'Pretty Listener' ||
    value.version !== version ||
    value.source_revision !== revision ||
    value.signed !== true ||
    value.signing?.method !== 'ed25519' ||
    value.signing?.public_key_file !== 'desktop-release-public-key.pem' ||
    value.signing?.signature_file !== 'desktop-release-manifest.json.sig' ||
    value.signing?.signature_encoding !== 'base64' ||
    !Array.isArray(value.artifacts)
  ) {
    throw new Error(
      'DESKTOP_RELEASE_MANIFEST_PATH must describe a matching signed desktop release',
    );
  }
  return value;
}

async function readFlutterVersion(pubspecPath) {
  const source = await readFile(pubspecPath, 'utf8');
  const match = source.match(/^version:\s*([^+\s]+)\+(\d+)\s*$/m);
  if (!match || Number(match[2]) <= 0) throw new Error('Flutter version/build number is invalid');
  return { version: match[1], buildNumber: Number(match[2]) };
}

function requiredEnvironment(name) {
  const value = process.env[name]?.trim();
  if (!value) throw new Error(`${name} is required to stage public downloads`);
  return value;
}

async function run(executable, args, options = {}) {
  try {
    const result = await execFileAsync(executable, args, {
      ...options,
      encoding: 'utf8',
      maxBuffer: 4 * 1024 * 1024,
    });
    return String(result.stdout);
  } catch (error) {
    throw new Error(`Command failed: ${executable} ${args.join(' ')}`, { cause: error });
  }
}

async function replaceDirectory(source, destination) {
  const backup = path.join(landing, `.release-downloads-backup-${process.pid}`);
  await rm(backup, { recursive: true, force: true });
  let previousExists = false;
  try {
    await rename(destination, backup);
    previousExists = true;
  } catch (error) {
    if (error?.code !== 'ENOENT') throw error;
  }
  try {
    await rename(source, destination);
  } catch (error) {
    if (previousExists) await rename(backup, destination);
    throw error;
  }
  if (previousExists) await rm(backup, { recursive: true, force: true });
}

async function archiveFormerCurrentRelease({
  currentVersion,
  candidateDirectory,
  productRoot,
  apksigner,
  aapt,
}) {
  let formerManifest;
  try {
    formerManifest = JSON.parse(
      await readFile(path.join(downloadStagingDirectory, 'release-manifest.json'), 'utf8'),
    );
  } catch (error) {
    if (error?.code === 'ENOENT') return false;
    throw new Error('Existing current download manifest is invalid', { cause: error });
  }
  const formerVersion = formerManifest?.version;
  if (typeof formerVersion !== 'string') {
    throw new Error('Existing current download manifest has no version');
  }
  if (formerVersion === currentVersion) {
    if (await directoriesMatch(downloadStagingDirectory, candidateDirectory)) return true;
    throw new Error(
      `Release ${currentVersion} is already staged and immutable; publish a newer version`,
    );
  }
  if (compareReleaseVersions(currentVersion, formerVersion) <= 0) {
    throw new Error(
      `New release ${currentVersion} must be newer than staged release ${formerVersion}`,
    );
  }
  await readValidatedDownloadRelease({
    directory: downloadStagingDirectory,
    required: true,
    productRoot,
    expectedVersion: formerVersion,
    verifyAndroidSignature: true,
    apksigner,
    aapt,
  });

  await mkdir(downloadArchiveDirectory, { recursive: true });
  const destination = path.join(downloadArchiveDirectory, formerVersion);
  try {
    await access(destination);
    if (!(await directoriesMatch(downloadStagingDirectory, destination))) {
      throw new Error(`Archived release ${formerVersion} is immutable and differs`);
    }
    return false;
  } catch (error) {
    if (error?.code !== 'ENOENT') throw error;
  }

  const temporary = await mkdtemp(
    path.join(downloadArchiveDirectory, `.archive-${formerVersion}-`),
  );
  try {
    const entries = await readdir(downloadStagingDirectory, { withFileTypes: true });
    for (const entry of entries) {
      if (entry.isSymbolicLink() || !entry.isFile()) {
        throw new Error(`Existing release contains an unsafe entry: ${entry.name}`);
      }
      await link(
        path.join(downloadStagingDirectory, entry.name),
        path.join(temporary, entry.name),
      );
    }
    await rename(temporary, destination);
  } catch (error) {
    await rm(temporary, { recursive: true, force: true });
    throw error;
  }
  return false;
}

async function directoriesMatch(left, right) {
  const [leftEntries, rightEntries] = await Promise.all([
    readdir(left, { withFileTypes: true }),
    readdir(right, { withFileTypes: true }),
  ]);
  const leftNames = leftEntries.map((entry) => entry.name).sort();
  const rightNames = rightEntries.map((entry) => entry.name).sort();
  if (JSON.stringify(leftNames) !== JSON.stringify(rightNames)) return false;
  for (const name of leftNames) {
    const leftEntry = leftEntries.find((entry) => entry.name === name);
    const rightEntry = rightEntries.find((entry) => entry.name === name);
    if (!leftEntry?.isFile() || !rightEntry?.isFile()) return false;
    const [leftDetails, rightDetails, leftDigest, rightDigest] = await Promise.all([
      stat(path.join(left, name)),
      stat(path.join(right, name)),
      sha256File(path.join(left, name)),
      sha256File(path.join(right, name)),
    ]);
    if (leftDetails.size !== rightDetails.size || leftDigest !== rightDigest) return false;
  }
  return true;
}
