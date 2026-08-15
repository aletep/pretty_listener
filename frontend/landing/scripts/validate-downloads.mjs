import {
  assertPublicDownloadsAreEmpty,
  readProductVersion,
  readValidatedDownloadRelease,
} from '../src/release/downloads.ts';

await assertPublicDownloadsAreEmpty();
const version = await readProductVersion();
const required = process.argv.includes('--require');
const release = await readValidatedDownloadRelease({
  required,
  verifyAndroidSignature: true,
});
if (release) {
  console.log(`Validated ${release.artifacts.length} signed downloads for ${release.version}.`);
} else {
  console.log(`No signed downloads staged for ${version}; landing will publish no binaries.`);
}
