# Signed release staging

`npm run stage:downloads` writes a version-aligned Android/Linux release here.
The directory is outside Astro's public root: a normal build publishes nothing
unless `release-manifest.json`, every hash, Android signer identity, desktop
signed-release provenance, source revision, and all product versions validate.

Staging requires a clean checkout and explicit `SOURCE_DATE_EPOCH`,
`RELEASE_SOURCE_REVISION`, `RELEASE_API_BASE_URL`, `RELEASE_OIDC_ISSUER`,
`RELEASE_MOBILE_CLIENT_ID=pretty-listener-mobile`,
`ANDROID_RELEASE_CERT_SHA256`, `APKSIGNER`, and `AAPT` inputs. The API and issuer
must be production HTTPS endpoints and must exactly match the public provenance
embedded in the APK; `SOURCE_DATE_EPOCH` must equal the source commit time. The
desktop release manifest must itself record
`signed: true`; engineering manifests and debug-signed APKs are intentionally
rejected.

The stager also compares the APK package/version/build, source revision, signer
certificate, output metadata, artifact hashes, and the signed desktop manifest.
`npm run validate:downloads` repeats signature and embedded-provenance checks;
ordinary `npm run build` remains safe when no signed release is staged, while
`scripts/build-production-frontend.sh` requires one. A validated build publishes
compatibility URLs below `/downloads/` and immutable copies below
`/downloads/<version>/`; localized HTML links use the versioned paths. Before a
new product version replaces this directory, the stager preserves the fully
validated former release in `../release-archive/<version>/` and refuses to
overwrite a different archived payload.
