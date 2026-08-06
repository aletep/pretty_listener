import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { access, copyFile, mkdir, stat, writeFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const landing = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const root = path.resolve(landing, '../..');
const destination = path.join(landing, 'public/downloads');
const artifacts = [
  {
    name: 'PrettyListener-1.0.0-android-universal.apk',
    source:
      process.env.APK_PATH ??
      path.join(root, 'frontend/app/build/app/outputs/flutter-apk/app-release.apk'),
  },
  {
    name: 'pretty-listener_0.1.0_amd64.deb',
    source:
      process.env.DEB_PATH ??
      path.join(root, 'desktop/dist/release/0.1.0/pretty-listener_0.1.0_amd64.deb'),
  },
  {
    name: 'PrettyListener-0.1.0-x86_64.AppImage',
    source:
      process.env.APPIMAGE_PATH ??
      path.join(root, 'desktop/dist/release/0.1.0/PrettyListener-0.1.0-x86_64.AppImage'),
  },
];

async function sha256(file) {
  const digest = createHash('sha256');
  for await (const chunk of createReadStream(file)) digest.update(chunk);
  return digest.digest('hex');
}

await mkdir(destination, { recursive: true });
const manifest = [];
for (const artifact of artifacts) {
  await access(artifact.source);
  const target = path.join(destination, artifact.name);
  await copyFile(artifact.source, target);
  const details = await stat(target);
  manifest.push({
    name: artifact.name,
    bytes: details.size,
    sha256: await sha256(target),
  });
}

await writeFile(
  path.join(destination, 'SHA256SUMS'),
  `${manifest.map((item) => `${item.sha256}  ${item.name}`).join('\n')}\n`,
);
await writeFile(
  path.join(destination, 'release-manifest.json'),
  `${JSON.stringify({ generatedAt: new Date().toISOString(), artifacts: manifest }, null, 2)}\n`,
);
console.log(`Staged ${manifest.length} downloads in ${destination}`);
