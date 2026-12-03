import assert from 'node:assert/strict';
import {
  createPrivateKey,
  createPublicKey,
  generateKeyPairSync,
  sign as signPayload,
} from 'node:crypto';
import { mkdtemp, mkdir, readFile, rename, stat, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import {
  assertAndroidSignerOutput,
  assertPublicDownloadsAreEmpty,
  expectedDownloadArtifacts,
  parseAndroidManifestMetadata,
  publishDownloadRelease,
  readProductVersion,
  readValidatedDownloadArchive,
  readValidatedDownloadRelease,
  sha256File,
} from '../src/release/downloads.ts';

const version = '0.1.0';
const revision = 'a'.repeat(40);
const signer = 'b'.repeat(64);

test('product version check aligns desktop, backend, and Flutter', async () => {
  const root = await productRoot();
  assert.equal(await readProductVersion(root), version);
  await writeFile(path.join(root, 'frontend/app/pubspec.yaml'), 'version: 0.2.0+1\n');
  await assert.rejects(() => readProductVersion(root), /Product versions differ/);
});

test('signed staged downloads validate and publish exact artifacts', async () => {
  const root = await productRoot();
  const directory = await releaseDirectory(root);
  const release = await readValidatedDownloadRelease({ directory, productRoot: root });
  assert.equal(release?.version, version);
  assert.equal(release?.artifacts.length, 3);

  const output = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-output-'));
  await mkdir(path.join(output, 'downloads'));
  await writeFile(path.join(output, 'downloads', 'stale.bin'), 'stale');
  await publishDownloadRelease(output, {
    directory,
    archiveDirectory: await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-empty-archive-')),
    productRoot: root,
    verifyAndroidSignature: false,
  });
  await assert.rejects(() => stat(path.join(output, 'downloads', 'stale.bin')), /ENOENT/);
  for (const artifact of expectedDownloadArtifacts(version)) {
    const compatibility = await stat(path.join(output, 'downloads', artifact.name));
    assert.ok(compatibility.isFile());
    assert.equal(compatibility.mode & 0o777, 0o644);
    assert.ok(
      (await stat(path.join(output, 'downloads', version, artifact.name))).isFile(),
    );
  }
  assert.equal((await stat(path.join(output, 'downloads'))).mode & 0o777, 0o755);
  assert.equal(
    (await stat(path.join(output, 'downloads', version))).mode & 0o777,
    0o755,
  );
  assert.ok((await stat(path.join(output, 'downloads', 'desktop-release-manifest.json'))).isFile());
  assert.ok(
    (await stat(path.join(output, 'downloads', 'desktop-release-manifest.json.sig'))).isFile(),
  );
  assert.ok((await stat(path.join(output, 'downloads', 'desktop-release-public-key.pem'))).isFile());
  assert.ok(
    (await stat(path.join(output, 'downloads', version, 'release-manifest.json'))).isFile(),
  );
});

test('missing release removes downloads instead of retaining stale output', async () => {
  const root = await productRoot();
  const directory = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-empty-stage-'));
  const output = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-output-'));
  await mkdir(path.join(output, 'downloads'));
  await writeFile(path.join(output, 'downloads', 'stale.bin'), 'stale');
  assert.equal(
    await publishDownloadRelease(output, { directory, productRoot: root }),
    null,
  );
  await assert.rejects(() => stat(path.join(output, 'downloads')), /ENOENT/);
});

test('validated historical releases remain available at immutable version paths', async () => {
  const root = await productRoot();
  const directory = await releaseDirectory(root);
  const archiveDirectory = await mkdtemp(
    path.join(os.tmpdir(), 'pretty-listener-archive-'),
  );
  const archivedVersion = '0.0.9';
  const archivedSource = await releaseDirectory(root, archivedVersion);
  await rename(archivedSource, path.join(archiveDirectory, archivedVersion));

  const archive = await readValidatedDownloadArchive({
    directory: archiveDirectory,
    productRoot: root,
  });
  assert.deepEqual(archive.map((item) => item.version), [archivedVersion]);

  const output = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-output-'));
  await publishDownloadRelease(output, {
    directory,
    archiveDirectory,
    productRoot: root,
    verifyAndroidSignature: false,
  });
  for (const artifact of expectedDownloadArtifacts(archivedVersion)) {
    assert.ok(
      (await stat(path.join(output, 'downloads', archivedVersion, artifact.name))).isFile(),
    );
  }
});

test('release validation rejects tampering and unsigned desktop provenance', async () => {
  const root = await productRoot();
  const directory = await releaseDirectory(root);
  const android = expectedDownloadArtifacts(version)[0];
  await writeFile(path.join(directory, android.name), 'tampered');
  await assert.rejects(
    () => readValidatedDownloadRelease({ directory, productRoot: root }),
    /size does not match|hash does not match/,
  );

  const unsignedDirectory = await releaseDirectory(root);
  const desktopPath = path.join(unsignedDirectory, 'desktop-release-manifest.json');
  const desktop = JSON.parse(await readFile(desktopPath, 'utf8'));
  desktop.signed = false;
  await writeFile(desktopPath, `${JSON.stringify(desktop, null, 2)}\n`);
  const manifestPath = path.join(unsignedDirectory, 'release-manifest.json');
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  manifest.provenance.desktop_manifest_sha256 = await sha256File(desktopPath);
  await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
  await assert.rejects(
    () => readValidatedDownloadRelease({ directory: unsignedDirectory, productRoot: root }),
    /signature is invalid|matching signed release/,
  );
});

test('invalid current release removes stale published output before failing', async () => {
  const root = await productRoot();
  const directory = await releaseDirectory(root);
  const android = expectedDownloadArtifacts(version)[0];
  await writeFile(path.join(directory, android.name), 'tampered');
  const output = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-output-'));
  await mkdir(path.join(output, 'downloads'));
  await writeFile(path.join(output, 'downloads', 'stale.bin'), 'stale');

  await assert.rejects(
    () =>
      publishDownloadRelease(output, {
        directory,
        productRoot: root,
        verifyAndroidSignature: false,
      }),
    /size does not match|hash does not match/,
  );
  await assert.rejects(() => stat(path.join(output, 'downloads')), /ENOENT/);
});

test('public root and Android signer validation fail closed', async () => {
  const publicDirectory = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-public-'));
  await writeFile(path.join(publicDirectory, 'README.md'), 'documentation');
  await assertPublicDownloadsAreEmpty(publicDirectory);
  await writeFile(path.join(publicDirectory, 'old.apk'), 'stale');
  await assert.rejects(
    () => assertPublicDownloadsAreEmpty(publicDirectory),
    /must not be stored under public/,
  );

  const validOutput = [
    'Signer #1 certificate DN: CN=Pretty Listener Android Release',
    `Signer #1 certificate SHA-256 digest: ${signer}`,
  ].join('\n');
  assert.doesNotThrow(() => assertAndroidSignerOutput(validOutput, signer));
  assert.throws(
    () =>
      assertAndroidSignerOutput(
        `Signer #1 certificate DN: CN=Android Debug\nSigner #1 certificate SHA-256 digest: ${signer}`,
        signer,
      ),
    /debug-signed/,
  );
  assert.throws(() => assertAndroidSignerOutput(validOutput, 'c'.repeat(64)), /signer mismatch/);
});

test('Android manifest provenance parser reads only complete metadata elements', () => {
  const xmlTree = `
    E: meta-data (line=1)
      A: android:name(0x01010003)="com.prettylistener.release.API_BASE_URL" (Raw: "com.prettylistener.release.API_BASE_URL")
      A: android:value(0x01010024)="https://api.example.test" (Raw: "https://api.example.test")
    E: meta-data (line=2)
      A: android:name(0x01010003)="com.prettylistener.release.OIDC_ISSUER" (Raw: "com.prettylistener.release.OIDC_ISSUER")
      A: android:value(0x01010024)="https://id.example.test/realms/app" (Raw: "https://id.example.test/realms/app")
    E: activity (line=3)
      A: android:name(0x01010003)="example.Activity" (Raw: "example.Activity")
  `;
  const metadata = parseAndroidManifestMetadata(xmlTree);
  assert.equal(
    metadata.get('com.prettylistener.release.API_BASE_URL'),
    'https://api.example.test',
  );
  assert.equal(
    metadata.get('com.prettylistener.release.OIDC_ISSUER'),
    'https://id.example.test/realms/app',
  );
  assert.equal(metadata.has('example.Activity'), false);
});

test('download manifest rejects non-production Android endpoints', async () => {
  const root = await productRoot();
  const directory = await releaseDirectory(root);
  const manifestPath = path.join(directory, 'release-manifest.json');
  const manifest = JSON.parse(await readFile(manifestPath, 'utf8'));
  manifest.provenance.android_api_base_url = 'http://api.example.test';
  await writeFile(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`);
  await assert.rejects(
    () => readValidatedDownloadRelease({ directory, productRoot: root }),
    /production HTTPS endpoint/,
  );
});

async function productRoot() {
  const root = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-product-'));
  await mkdir(path.join(root, 'desktop'), { recursive: true });
  await mkdir(path.join(root, 'backend'), { recursive: true });
  await mkdir(path.join(root, 'frontend/app'), { recursive: true });
  await mkdir(path.join(root, 'frontend/landing'), { recursive: true });
  await mkdir(path.join(root, 'release/keys'), { recursive: true });
  const { privateKey, publicKey } = generateKeyPairSync('ed25519');
  await writeFile(
    path.join(root, 'release/keys/test-private.pem'),
    privateKey.export({ type: 'pkcs8', format: 'pem' }),
  );
  await writeFile(
    path.join(root, 'release/keys/linux-ed25519-public.pem'),
    publicKey.export({ type: 'spki', format: 'pem' }),
  );
  await writeFile(
    path.join(root, 'release/keys/README.md'),
    `Android certificate DER: ${signer}\n`,
  );
  await writeFile(path.join(root, 'desktop/pyproject.toml'), `[project]\nversion = "${version}"\n`);
  await writeFile(path.join(root, 'backend/pyproject.toml'), `[project]\nversion = "${version}"\n`);
  await writeFile(path.join(root, 'frontend/app/pubspec.yaml'), `version: ${version}+1\n`);
  await writeFile(
    path.join(root, 'frontend/landing/package.json'),
    `${JSON.stringify({ name: 'fixture', version })}\n`,
  );
  return root;
}

async function releaseDirectory(root, releaseVersion = version) {
  const directory = await mkdtemp(path.join(os.tmpdir(), 'pretty-listener-stage-'));
  const artifacts = [];
  for (const spec of expectedDownloadArtifacts(releaseVersion)) {
    const file = path.join(directory, spec.name);
    await writeFile(file, `fixture-${spec.id}`);
    const details = await stat(file);
    artifacts.push({
      ...spec,
      size_bytes: details.size,
      sha256: await sha256File(file),
      ...(spec.id === 'android-apk' ? { signer_sha256: signer } : {}),
    });
  }
  const privateKey = createPrivateKey(
    await readFile(path.join(root, 'release/keys/test-private.pem')),
  );
  const publicKey = createPublicKey(
    await readFile(path.join(root, 'release/keys/linux-ed25519-public.pem')),
  );
  const publicKeyPem = publicKey.export({ type: 'spki', format: 'pem' });
  const publicKeyPath = path.join(directory, 'desktop-release-public-key.pem');
  await writeFile(publicKeyPath, publicKeyPem);
  const publicKeySha256 = await sha256File(publicKeyPath);
  const desktopManifest = {
    schema_version: 1,
    application: 'Pretty Listener',
    version: releaseVersion,
    source_revision: revision,
    signed: true,
    signing: {
      method: 'ed25519',
      public_key_file: 'desktop-release-public-key.pem',
      public_key_sha256: publicKeySha256,
      signature_file: 'desktop-release-manifest.json.sig',
      signature_encoding: 'base64',
    },
    artifacts: artifacts
      .filter((item) => item.platform === 'linux')
      .map(({ name, size_bytes, sha256 }) => ({ name, size_bytes, sha256 })),
  };
  const desktopPath = path.join(directory, 'desktop-release-manifest.json');
  const desktopManifestText = `${JSON.stringify(desktopManifest, null, 2)}\n`;
  await writeFile(desktopPath, desktopManifestText);
  const desktopSignaturePath = path.join(directory, 'desktop-release-manifest.json.sig');
  await writeFile(
    desktopSignaturePath,
    `${signPayload(null, Buffer.from(desktopManifestText), privateKey).toString('base64')}\n`,
  );
  const manifest = {
    schema_version: 1,
    application: 'Pretty Listener',
    version: releaseVersion,
    source_revision: revision,
    created_at: '2026-08-12T00:00:00.000Z',
    signed: true,
    provenance: {
      android_application_id: 'com.prettylistener.pretty_listener',
      android_version_code: 1,
      android_signer_sha256: signer,
      android_api_base_url: 'https://api.example.test',
      android_oidc_issuer: 'https://id.example.test/realms/app',
      android_oidc_mobile_client_id: 'pretty-listener-mobile',
      android_build_source_revision: revision,
      desktop_manifest_sha256: await sha256File(desktopPath),
      desktop_manifest_signature_sha256: await sha256File(desktopSignaturePath),
      desktop_public_key_sha256: publicKeySha256,
    },
    artifacts,
  };
  await writeFile(
    path.join(directory, 'SHA256SUMS'),
    `${artifacts.map((item) => `${item.sha256}  ${item.name}`).join('\n')}\n`,
  );
  await writeFile(
    path.join(directory, 'release-manifest.json'),
    `${JSON.stringify(manifest, null, 2)}\n`,
  );
  assert.equal(await readProductVersion(root), version);
  return directory;
}
