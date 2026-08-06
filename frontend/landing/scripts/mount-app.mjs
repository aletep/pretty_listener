import { access, cp, mkdir, rm } from 'node:fs/promises';
import { constants } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const appBuild = path.resolve(root, '../app/build/web');
const destination = path.resolve(root, 'dist/app');

try {
  await access(path.join(appBuild, 'index.html'), constants.R_OK);
} catch {
  throw new Error(
    'Flutter web build not found. Run `flutter build web --release --base-href /app/` in frontend/app first.',
  );
}

await rm(destination, { recursive: true, force: true });
await mkdir(destination, { recursive: true });
await cp(appBuild, destination, { recursive: true });
console.log(`Mounted Flutter web build at ${destination}`);
