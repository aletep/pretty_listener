import { createHash, createPublicKey, verify as verifySignature } from 'node:crypto';
import { execFile } from 'node:child_process';
import { createReadStream } from 'node:fs';
import {
  access,
  chmod,
  copyFile,
  link,
  mkdir,
  mkdtemp,
  readFile,
  readdir,
  rename,
  rm,
  stat,
} from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { promisify } from 'node:util';

export type DownloadArtifact = {
  id: 'android-apk' | 'linux-deb' | 'linux-appimage';
  platform: 'android' | 'linux';
  format: 'apk' | 'deb' | 'appimage';
  name: string;
  size_bytes: number;
  sha256: string;
  signer_sha256?: string;
};

export type DownloadRelease = {
  schema_version: 1;
  application: 'Pretty Listener';
  version: string;
  source_revision: string;
  created_at: string;
  signed: true;
  provenance: {
    android_application_id: 'com.prettylistener.pretty_listener';
    android_version_code: number;
    android_signer_sha256: string;
    android_api_base_url: string;
    android_oidc_issuer: string;
    android_oidc_mobile_client_id: 'pretty-listener-mobile';
    android_build_source_revision: string;
    desktop_manifest_sha256: string;
    desktop_manifest_signature_sha256: string;
    desktop_public_key_sha256: string;
  };
  artifacts: DownloadArtifact[];
};

type DesktopReleaseManifest = {
  schema_version: 1;
  application: 'Pretty Listener';
  version: string;
  source_revision: string;
  signed: true;
  signing: {
    method: 'ed25519';
    public_key_file: 'desktop-release-public-key.pem';
    public_key_sha256: string;
    signature_file: 'desktop-release-manifest.json.sig';
    signature_encoding: 'base64';
  };
  artifacts: Array<{ name: string; size_bytes: number; sha256: string }>;
};

export const landingRoot = fileURLToPath(new URL('../../', import.meta.url));
export const repositoryRoot = fileURLToPath(new URL('../../../../', import.meta.url));
export const downloadStagingDirectory = path.join(landingRoot, 'release-downloads');
export const downloadArchiveDirectory = path.join(landingRoot, 'release-archive');
export const publicDownloadsDirectory = path.join(landingRoot, 'public', 'downloads');

const sha256Pattern = /^[0-9a-f]{64}$/;
const revisionPattern = /^(?:[0-9a-f]{40}|[0-9a-f]{64})$/;
const versionPattern = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$/;
const desktopManifestName = 'desktop-release-manifest.json';
const desktopManifestSignatureName = 'desktop-release-manifest.json.sig';
const desktopPublicKeyName = 'desktop-release-public-key.pem';
const execFileAsync = promisify(execFile);
const androidMetadataKeys = {
  apiBaseUrl: 'com.prettylistener.release.API_BASE_URL',
  issuer: 'com.prettylistener.release.OIDC_ISSUER',
  mobileClientId: 'com.prettylistener.release.OIDC_MOBILE_CLIENT_ID',
  sourceRevision: 'com.prettylistener.release.BUILD_SOURCE_REVISION',
} as const;

export async function readProductVersion(root = repositoryRoot): Promise<string> {
  const [desktop, backend, flutter, landing] = await Promise.all([
    readFile(path.join(root, 'desktop', 'pyproject.toml'), 'utf8'),
    readFile(path.join(root, 'backend', 'pyproject.toml'), 'utf8'),
    readFile(path.join(root, 'frontend', 'app', 'pubspec.yaml'), 'utf8'),
    readFile(path.join(root, 'frontend', 'landing', 'package.json'), 'utf8'),
  ]);
  const versions = {
    desktop: matchVersion(desktop, /^version\s*=\s*"([^"]+)"/m, 'desktop'),
    backend: matchVersion(backend, /^version\s*=\s*"([^"]+)"/m, 'backend'),
    flutter: matchVersion(flutter, /^version:\s*([^+\s]+)(?:\+\d+)?\s*$/m, 'Flutter'),
    landing: matchVersion(landing, /"version"\s*:\s*"([^"]+)"/, 'landing'),
  };
  const unique = new Set(Object.values(versions));
  if (unique.size !== 1) {
    throw new Error(
      `Product versions differ: ${Object.entries(versions)
        .map(([name, value]) => `${name}=${value}`)
        .join(', ')}`,
    );
  }
  const [version] = unique;
  if (!versionPattern.test(version)) {
    throw new Error(`Product version is not semantic: ${version}`);
  }
  return version;
}

export function expectedDownloadArtifacts(version: string) {
  if (!versionPattern.test(version)) throw new Error(`Invalid release version: ${version}`);
  return [
    {
      id: 'android-apk' as const,
      platform: 'android' as const,
      format: 'apk' as const,
      name: `PrettyListener-${version}-android-universal.apk`,
    },
    {
      id: 'linux-deb' as const,
      platform: 'linux' as const,
      format: 'deb' as const,
      name: `pretty-listener_${version}_amd64.deb`,
    },
    {
      id: 'linux-appimage' as const,
      platform: 'linux' as const,
      format: 'appimage' as const,
      name: `PrettyListener-${version}-x86_64.AppImage`,
    },
  ];
}

export async function readValidatedDownloadRelease(options: {
  directory?: string;
  required?: boolean;
  productRoot?: string;
  verifyAndroidSignature?: boolean;
  apksigner?: string;
  aapt?: string;
  expectedVersion?: string;
} = {}): Promise<DownloadRelease | null> {
  const directory = options.directory ?? downloadStagingDirectory;
  const manifestPath = path.join(directory, 'release-manifest.json');
  try {
    await access(manifestPath);
  } catch {
    if (options.required) throw new Error(`Download release manifest is missing: ${manifestPath}`);
    return null;
  }

  let value: unknown;
  try {
    value = JSON.parse(await readFile(manifestPath, 'utf8'));
  } catch (error) {
    throw new Error(`Download release manifest is invalid: ${manifestPath}`, { cause: error });
  }
  const release = validateManifestShape(value);
  const productVersion = options.expectedVersion ??
    await readProductVersion(options.productRoot ?? repositoryRoot);
  if (!versionPattern.test(productVersion)) {
    throw new Error(`Expected download release version is invalid: ${productVersion}`);
  }
  if (release.version !== productVersion) {
    throw new Error(
      `Download release version ${release.version} does not match product ${productVersion}`,
    );
  }
  const expected = expectedDownloadArtifacts(productVersion);
  if (release.artifacts.length !== expected.length) {
    throw new Error(`Download release must contain exactly ${expected.length} artifacts`);
  }
  for (const spec of expected) {
    const artifact = release.artifacts.find((item) => item.id === spec.id);
    if (!artifact) throw new Error(`Download release is missing ${spec.id}`);
    if (
      artifact.platform !== spec.platform ||
      artifact.format !== spec.format ||
      artifact.name !== spec.name
    ) {
      throw new Error(`Download artifact metadata does not match ${spec.id}`);
    }
    if (path.basename(artifact.name) !== artifact.name) {
      throw new Error(`Download artifact name is unsafe: ${artifact.name}`);
    }
    const artifactPath = path.join(directory, artifact.name);
    const details = await stat(artifactPath);
    if (!details.isFile() || details.size <= 0 || details.size !== artifact.size_bytes) {
      throw new Error(`Download artifact size does not match: ${artifact.name}`);
    }
    if ((await sha256File(artifactPath)) !== artifact.sha256) {
      throw new Error(`Download artifact hash does not match: ${artifact.name}`);
    }
  }
  const android = release.artifacts.find((item) => item.id === 'android-apk')!;
  if (android.signer_sha256 !== release.provenance.android_signer_sha256) {
    throw new Error('Android signer provenance does not match the APK metadata');
  }
  const trustedAndroidSigner = await readPinnedAndroidSigner(
    options.productRoot ?? repositoryRoot,
  );
  if (release.provenance.android_signer_sha256 !== trustedAndroidSigner) {
    throw new Error('Android signer does not match the pinned product identity');
  }
  const desktopManifestPath = path.join(directory, desktopManifestName);
  if ((await sha256File(desktopManifestPath)) !== release.provenance.desktop_manifest_sha256) {
    throw new Error('Desktop release manifest provenance does not match');
  }
  const desktopSignaturePath = path.join(directory, desktopManifestSignatureName);
  const desktopPublicKeyPath = path.join(directory, desktopPublicKeyName);
  if (
    (await sha256File(desktopSignaturePath)) !==
    release.provenance.desktop_manifest_signature_sha256
  ) {
    throw new Error('Desktop release manifest signature provenance does not match');
  }
  if ((await sha256File(desktopPublicKeyPath)) !== release.provenance.desktop_public_key_sha256) {
    throw new Error('Desktop release public key provenance does not match');
  }
  const trustedDesktopPublicKeyPath = path.join(
    options.productRoot ?? repositoryRoot,
    'release',
    'keys',
    'linux-ed25519-public.pem',
  );
  if (
    (await sha256File(trustedDesktopPublicKeyPath)) !==
    release.provenance.desktop_public_key_sha256
  ) {
    throw new Error('Desktop release public key does not match the pinned product identity');
  }
  await verifyDesktopManifestSignature(
    desktopManifestPath,
    desktopSignaturePath,
    desktopPublicKeyPath,
  );
  const desktopManifest = validateDesktopManifest(
    JSON.parse(await readFile(desktopManifestPath, 'utf8')),
    release,
  );
  for (const id of ['linux-deb', 'linux-appimage'] as const) {
    const artifact = release.artifacts.find((item) => item.id === id)!;
    const source = desktopManifest.artifacts.find((item) => item.name === artifact.name);
    if (
      !source ||
      source.size_bytes !== artifact.size_bytes ||
      source.sha256 !== artifact.sha256
    ) {
      throw new Error(`Desktop release provenance does not match: ${artifact.name}`);
    }
  }
  const expectedChecksums = `${release.artifacts
    .map((item) => `${item.sha256}  ${item.name}`)
    .join('\n')}\n`;
  if ((await readFile(path.join(directory, 'SHA256SUMS'), 'utf8')) !== expectedChecksums) {
    throw new Error('Download SHA256SUMS is not canonical');
  }
  const allowedEntries = new Set([
    'README.md',
    'SHA256SUMS',
    'release-manifest.json',
    desktopManifestName,
    desktopManifestSignatureName,
    desktopPublicKeyName,
    ...release.artifacts.map((item) => item.name),
  ]);
  const unexpectedEntries = (await readdir(directory))
    .filter((name) => !allowedEntries.has(name))
    .sort();
  if (unexpectedEntries.length > 0) {
    throw new Error(`Download staging contains unexpected files: ${unexpectedEntries.join(', ')}`);
  }
  if (options.verifyAndroidSignature) {
    await verifyAndroidApkSignature(
      path.join(directory, android.name),
      release.provenance.android_signer_sha256,
      options.apksigner,
    );
    const metadata = await readAndroidApkMetadata(
      path.join(directory, android.name),
      options.aapt,
    );
    assertAndroidApkMatchesRelease(metadata, release);
  }
  return release;
}

async function readPinnedAndroidSigner(root: string): Promise<string> {
  const source = await readFile(path.join(root, 'release', 'keys', 'README.md'), 'utf8');
  const matches = [...source.matchAll(/^Android certificate DER:\s*([0-9a-f]{64})\s*$/gim)];
  const digest = matches[0]?.[1];
  if (matches.length !== 1 || !digest) {
    throw new Error('Pinned Android certificate digest is missing or ambiguous');
  }
  return digest.toLowerCase();
}

export async function readValidatedDownloadArchive(options: {
  directory?: string;
  productRoot?: string;
  verifyAndroidSignature?: boolean;
  apksigner?: string;
  aapt?: string;
} = {}): Promise<DownloadRelease[]> {
  const directory = options.directory ?? downloadArchiveDirectory;
  let entries;
  try {
    entries = await readdir(directory, { withFileTypes: true });
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return [];
    throw error;
  }
  const releases: DownloadRelease[] = [];
  for (const entry of entries) {
    if (entry.name === 'README.md' && entry.isFile()) continue;
    if (entry.isSymbolicLink() || !entry.isDirectory() || !versionPattern.test(entry.name)) {
      throw new Error(`Download archive contains an unsafe entry: ${entry.name}`);
    }
    const release = await readValidatedDownloadRelease({
      directory: path.join(directory, entry.name),
      required: true,
      productRoot: options.productRoot,
      verifyAndroidSignature: options.verifyAndroidSignature,
      apksigner: options.apksigner,
      aapt: options.aapt,
      expectedVersion: entry.name,
    });
    releases.push(release!);
  }
  releases.sort((left, right) => compareReleaseVersions(right.version, left.version));
  return releases;
}

export async function assertPublicDownloadsAreEmpty(
  directory = publicDownloadsDirectory,
): Promise<void> {
  const entries = await readdir(directory, { withFileTypes: true });
  const unexpected = entries
    .filter((entry) => entry.name !== 'README.md')
    .map((entry) => entry.name)
    .sort();
  if (unexpected.length > 0) {
    throw new Error(
      `Generated downloads must not be stored under public/: ${unexpected.join(', ')}`,
    );
  }
}

export async function publishDownloadRelease(
  outputRoot: string | URL,
  options: {
    directory?: string;
    productRoot?: string;
    verifyAndroidSignature?: boolean;
    apksigner?: string;
    aapt?: string;
    archiveDirectory?: string;
  } = {},
): Promise<DownloadRelease | null> {
  const root = outputRoot instanceof URL ? fileURLToPath(outputRoot) : outputRoot;
  const destination = path.join(root, 'downloads');
  const directory = options.directory ?? downloadStagingDirectory;
  // Remove prior output before validating current inputs. A failed validation
  // must not leave an older binary tree that a surrounding publisher could
  // accidentally retain.
  await rm(destination, { recursive: true, force: true });
  const release = await readValidatedDownloadRelease({
    directory,
    productRoot: options.productRoot,
    verifyAndroidSignature: options.verifyAndroidSignature ?? true,
    apksigner: options.apksigner,
    aapt: options.aapt,
  });
  if (!release) return null;
  const archivedReleases = await readValidatedDownloadArchive({
    directory: options.archiveDirectory,
    productRoot: options.productRoot,
    verifyAndroidSignature: options.verifyAndroidSignature ?? true,
    apksigner: options.apksigner,
    aapt: options.aapt,
  });
  const nonHistorical = archivedReleases.find(
    (item) => compareReleaseVersions(item.version, release.version) >= 0,
  );
  if (nonHistorical) {
    throw new Error(
      `Archived release ${nonHistorical.version} must precede current release ${release.version}`,
    );
  }
  const temporary = await mkdtemp(path.join(root, '.pretty-listener-downloads-'));
  try {
    const metadataNames = [
      'SHA256SUMS',
      'release-manifest.json',
      desktopManifestName,
      desktopManifestSignatureName,
      desktopPublicKeyName,
    ];
    const artifactNames = release.artifacts.map((item) => item.name);
    await Promise.all(
      [...artifactNames, ...metadataNames].map((name) =>
        copyFile(path.join(directory, name), path.join(temporary, name)),
      ),
    );
    const versionDirectory = path.join(temporary, release.version);
    await mkdir(versionDirectory);
    await Promise.all([
      ...artifactNames.map((name) =>
        link(path.join(temporary, name), path.join(versionDirectory, name)),
      ),
      ...metadataNames.map((name) =>
        copyFile(path.join(temporary, name), path.join(versionDirectory, name)),
      ),
    ]);
    for (const archived of archivedReleases) {
      const archivedSource = path.join(
        options.archiveDirectory ?? downloadArchiveDirectory,
        archived.version,
      );
      const archivedDestination = path.join(temporary, archived.version);
      await mkdir(archivedDestination);
      await Promise.all([
        ...archived.artifacts.map((item) =>
          copyFile(
            path.join(archivedSource, item.name),
            path.join(archivedDestination, item.name),
          ),
        ),
        ...metadataNames.map((name) =>
          copyFile(
            path.join(archivedSource, name),
            path.join(archivedDestination, name),
          ),
        ),
      ]);
    }
    await normalizePublishedPermissions(temporary);
    await rename(temporary, destination);
  } catch (error) {
    await rm(temporary, { recursive: true, force: true });
    throw error;
  }
  return release;
}

async function normalizePublishedPermissions(directory: string): Promise<void> {
  await chmod(directory, 0o755);
  const entries = await readdir(directory, { withFileTypes: true });
  await Promise.all(
    entries.map(async (entry) => {
      const target = path.join(directory, entry.name);
      if (entry.isDirectory()) {
        await normalizePublishedPermissions(target);
      } else if (entry.isFile()) {
        await chmod(target, 0o644);
      } else {
        throw new Error(`Published download tree contains an unsafe entry: ${entry.name}`);
      }
    }),
  );
}

export function compareReleaseVersions(left: string, right: string): number {
  const leftParts = left.split('.').map(Number);
  const rightParts = right.split('.').map(Number);
  for (let index = 0; index < 3; index += 1) {
    const difference = leftParts[index] - rightParts[index];
    if (difference !== 0) return difference;
  }
  return 0;
}

export async function verifyAndroidApkSignature(
  apkPath: string,
  expectedSignerSha256: string,
  executable = process.env.APKSIGNER,
): Promise<void> {
  if (!executable?.trim()) {
    throw new Error('APKSIGNER must point to Android build-tools apksigner');
  }
  let stdout: string;
  try {
    const result = await execFileAsync(
      executable,
      ['verify', '--print-certs', apkPath],
      { encoding: 'utf8', maxBuffer: 1024 * 1024 },
    );
    stdout = String(result.stdout);
  } catch (error) {
    throw new Error(`Android APK signature verification failed: ${apkPath}`, { cause: error });
  }
  assertAndroidSignerOutput(stdout, expectedSignerSha256);
}

export async function verifyDesktopManifestSignature(
  manifestPath: string,
  signaturePath: string,
  publicKeyPath: string,
): Promise<void> {
  const [manifest, encodedSignature, publicKeyPem] = await Promise.all([
    readFile(manifestPath),
    readFile(signaturePath, 'ascii'),
    readFile(publicKeyPath),
  ]);
  const canonicalSignature = encodedSignature.trim();
  let signature: Buffer;
  try {
    signature = Buffer.from(canonicalSignature, 'base64');
  } catch (error) {
    throw new Error('Desktop release signature is not valid base64', { cause: error });
  }
  if (
    signature.length !== 64 ||
    signature.toString('base64') !== canonicalSignature ||
    encodedSignature !== `${canonicalSignature}\n`
  ) {
    throw new Error('Desktop release signature encoding is not canonical Ed25519');
  }
  let publicKey: ReturnType<typeof createPublicKey>;
  try {
    publicKey = createPublicKey(publicKeyPem);
  } catch (error) {
    throw new Error('Desktop release public key is invalid', { cause: error });
  }
  if (publicKey.asymmetricKeyType !== 'ed25519') {
    throw new Error('Desktop release public key must be Ed25519');
  }
  if (!verifySignature(null, manifest, publicKey, signature)) {
    throw new Error('Desktop release manifest signature is invalid');
  }
}

export type AndroidApkMetadata = {
  applicationId: string;
  versionName: string;
  versionCode: number;
  apiBaseUrl: string;
  issuer: string;
  mobileClientId: string;
  sourceRevision: string;
};

export async function readAndroidApkMetadata(
  apkPath: string,
  executable = process.env.AAPT,
): Promise<AndroidApkMetadata> {
  if (!executable?.trim()) {
    throw new Error('AAPT must point to Android build-tools aapt');
  }
  const [badging, xmlTree] = await Promise.all([
    run(executable, ['dump', 'badging', apkPath]),
    run(executable, ['dump', 'xmltree', apkPath, 'AndroidManifest.xml']),
  ]);
  const packageLine = badging.split('\n').find((line) => line.startsWith('package:')) ?? '';
  const applicationId = packageLine.match(/\bname='([^']+)'/)?.[1];
  const versionName = packageLine.match(/\bversionName='([^']+)'/)?.[1];
  const versionCode = Number(packageLine.match(/\bversionCode='(\d+)'/)?.[1]);
  const manifest = parseAndroidManifestMetadata(xmlTree);
  if (!applicationId || !versionName || !Number.isSafeInteger(versionCode) || versionCode <= 0) {
    throw new Error(`Could not read Android package identity from ${apkPath}`);
  }
  const required = Object.values(androidMetadataKeys);
  const missing = required.filter((name) => !manifest.has(name));
  if (missing.length > 0) {
    throw new Error(`Android release provenance is missing: ${missing.join(', ')}`);
  }
  return {
    applicationId,
    versionName,
    versionCode,
    apiBaseUrl: manifest.get(androidMetadataKeys.apiBaseUrl)!,
    issuer: manifest.get(androidMetadataKeys.issuer)!,
    mobileClientId: manifest.get(androidMetadataKeys.mobileClientId)!,
    sourceRevision: manifest.get(androidMetadataKeys.sourceRevision)!,
  };
}

export function parseAndroidManifestMetadata(xmlTree: string): Map<string, string> {
  const result = new Map<string, string>();
  const lines = xmlTree.split(/\r?\n/);
  for (let index = 0; index < lines.length; index += 1) {
    const element = lines[index].match(/^(\s*)E: meta-data\b/);
    if (!element) continue;
    const indentation = element[1].length;
    let name: string | undefined;
    let value: string | undefined;
    for (index += 1; index < lines.length; index += 1) {
      const line = lines[index];
      const nextElement = line.match(/^(\s*)E: /);
      if (nextElement && nextElement[1].length <= indentation) {
        index -= 1;
        break;
      }
      name ??= line.match(/A: android:name(?:\([^)]*\))?="([^"]*)"/)?.[1];
      value ??= line.match(/A: android:value(?:\([^)]*\))?="([^"]*)"/)?.[1];
    }
    if (name === undefined || value === undefined) continue;
    if (result.has(name)) throw new Error(`Duplicate Android manifest metadata: ${name}`);
    result.set(name, value);
  }
  return result;
}

export function assertAndroidApkMatchesRelease(
  metadata: AndroidApkMetadata,
  release: DownloadRelease,
): void {
  const provenance = release.provenance;
  if (
    metadata.applicationId !== provenance.android_application_id ||
    metadata.versionName !== release.version ||
    metadata.versionCode !== provenance.android_version_code ||
    metadata.apiBaseUrl !== provenance.android_api_base_url ||
    metadata.issuer !== provenance.android_oidc_issuer ||
    metadata.mobileClientId !== provenance.android_oidc_mobile_client_id ||
    metadata.sourceRevision.toLowerCase() !== release.source_revision ||
    metadata.sourceRevision.toLowerCase() !== provenance.android_build_source_revision
  ) {
    throw new Error('Signed APK identity or embedded release provenance does not match');
  }
}

export function assertAndroidSignerOutput(
  stdout: string,
  expectedSignerSha256: string,
): void {
  const signers = [...stdout.matchAll(/Signer #\d+ certificate SHA-256 digest:\s*([0-9a-f]+)/gi)]
    .map((match) => match[1].toLowerCase());
  if (signers.length !== 1 || signers[0] !== expectedSignerSha256) {
    throw new Error(
      `Android APK signer mismatch: expected ${expectedSignerSha256}, got ${signers.join(', ') || 'none'}`,
    );
  }
  if (/Signer #\d+ certificate DN:.*(?:Android Debug|Debug)/i.test(stdout)) {
    throw new Error('Android debug-signed APKs cannot be published');
  }
}

export async function sha256File(file: string): Promise<string> {
  const digest = createHash('sha256');
  for await (const chunk of createReadStream(file)) digest.update(chunk);
  return digest.digest('hex');
}

function matchVersion(value: string, pattern: RegExp, label: string): string {
  const match = value.match(pattern);
  if (!match) throw new Error(`Could not read ${label} version`);
  return match[1];
}

function validateManifestShape(value: unknown): DownloadRelease {
  if (!isRecord(value)) throw new Error('Download release manifest must be an object');
  if (value.schema_version !== 1 || value.application !== 'Pretty Listener') {
    throw new Error('Download release manifest schema is unsupported');
  }
  if (typeof value.version !== 'string' || !versionPattern.test(value.version)) {
    throw new Error('Download release version is invalid');
  }
  if (typeof value.source_revision !== 'string' || !revisionPattern.test(value.source_revision)) {
    throw new Error('Download release source revision is invalid');
  }
  if (
    typeof value.created_at !== 'string' ||
    !Number.isFinite(Date.parse(value.created_at)) ||
    new Date(value.created_at).toISOString() !== value.created_at
  ) {
    throw new Error('Download release timestamp is invalid');
  }
  if (value.signed !== true) throw new Error('Unsigned downloads cannot be published');
  if (!isRecord(value.provenance)) throw new Error('Download provenance is missing');
  if (
    value.provenance.android_application_id !== 'com.prettylistener.pretty_listener' ||
    typeof value.provenance.android_version_code !== 'number' ||
    !Number.isSafeInteger(value.provenance.android_version_code) ||
    value.provenance.android_version_code <= 0
  ) {
    throw new Error('Android application provenance is invalid');
  }
  for (const field of [
    'android_signer_sha256',
    'desktop_manifest_sha256',
    'desktop_manifest_signature_sha256',
    'desktop_public_key_sha256',
  ] as const) {
    if (typeof value.provenance[field] !== 'string' || !sha256Pattern.test(value.provenance[field])) {
      throw new Error(`Download provenance ${field} is invalid`);
    }
  }
  if (
    value.provenance.android_oidc_mobile_client_id !== 'pretty-listener-mobile' ||
    typeof value.provenance.android_build_source_revision !== 'string' ||
    value.provenance.android_build_source_revision !== value.source_revision
  ) {
    throw new Error('Android OIDC or source provenance is invalid');
  }
  assertHttpsReleaseEndpoint(value.provenance.android_api_base_url, 'Android API');
  assertHttpsReleaseEndpoint(value.provenance.android_oidc_issuer, 'Android OIDC issuer');
  if (!Array.isArray(value.artifacts)) throw new Error('Download artifacts are missing');
  const artifacts = value.artifacts.map((item) => {
    if (!isRecord(item)) throw new Error('Download artifact metadata is invalid');
    if (
      typeof item.id !== 'string' ||
      typeof item.platform !== 'string' ||
      typeof item.format !== 'string' ||
      typeof item.name !== 'string' ||
      typeof item.size_bytes !== 'number' ||
      !Number.isSafeInteger(item.size_bytes) ||
      item.size_bytes <= 0 ||
      typeof item.sha256 !== 'string' ||
      !sha256Pattern.test(item.sha256)
    ) {
      throw new Error('Download artifact fields are invalid');
    }
    if (
      item.signer_sha256 !== undefined &&
      (typeof item.signer_sha256 !== 'string' || !sha256Pattern.test(item.signer_sha256))
    ) {
      throw new Error('Download artifact signer is invalid');
    }
    return item as DownloadArtifact;
  });
  if (new Set(artifacts.map((item) => item.id)).size !== artifacts.length) {
    throw new Error('Download artifact identifiers must be unique');
  }
  return { ...value, artifacts } as DownloadRelease;
}

function validateDesktopManifest(
  value: unknown,
  release: DownloadRelease,
): DesktopReleaseManifest {
  if (!isRecord(value)) throw new Error('Desktop release manifest must be an object');
  if (
    value.schema_version !== 1 ||
    value.application !== 'Pretty Listener' ||
    value.version !== release.version ||
    value.source_revision !== release.source_revision ||
    value.signed !== true ||
    !isRecord(value.signing) ||
    value.signing.method !== 'ed25519' ||
    value.signing.public_key_file !== desktopPublicKeyName ||
    value.signing.public_key_sha256 !== release.provenance.desktop_public_key_sha256 ||
    value.signing.signature_file !== desktopManifestSignatureName ||
    value.signing.signature_encoding !== 'base64' ||
    !Array.isArray(value.artifacts)
  ) {
    throw new Error('Desktop release manifest is not a matching signed release');
  }
  const artifacts = value.artifacts.map((item) => {
    if (
      !isRecord(item) ||
      typeof item.name !== 'string' ||
      typeof item.size_bytes !== 'number' ||
      !Number.isSafeInteger(item.size_bytes) ||
      item.size_bytes <= 0 ||
      typeof item.sha256 !== 'string' ||
      !sha256Pattern.test(item.sha256)
    ) {
      throw new Error('Desktop release artifact metadata is invalid');
    }
    return {
      name: item.name,
      size_bytes: item.size_bytes,
      sha256: item.sha256,
    };
  });
  return { ...value, artifacts } as DesktopReleaseManifest;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function assertHttpsReleaseEndpoint(value: unknown, label: string): asserts value is string {
  if (typeof value !== 'string') throw new Error(`${label} provenance is invalid`);
  let endpoint: URL;
  try {
    endpoint = new URL(value);
  } catch (error) {
    throw new Error(`${label} provenance is invalid`, { cause: error });
  }
  if (
    endpoint.protocol !== 'https:' ||
    !endpoint.hostname ||
    endpoint.username ||
    endpoint.password ||
    endpoint.search ||
    endpoint.hash
  ) {
    throw new Error(`${label} provenance must be a production HTTPS endpoint`);
  }
}

async function run(executable: string, args: string[]): Promise<string> {
  try {
    const result = await execFileAsync(executable, args, {
      encoding: 'utf8',
      maxBuffer: 4 * 1024 * 1024,
    });
    return String(result.stdout);
  } catch (error) {
    throw new Error(`Command failed: ${executable} ${args.join(' ')}`, { cause: error });
  }
}
