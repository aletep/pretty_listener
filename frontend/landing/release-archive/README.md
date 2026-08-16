# Published release archive

Each child directory is an immutable, previously published release staged by
version (for example, `0.1.0/`). It contains the same validated manifest,
signature, public key, checksums, APK, DEB, and AppImage that were published as
the current release.

`npm run stage:downloads` snapshots the former current release here before a
new product version replaces it. Existing archive versions must be byte-for-byte
identical; the stager never overwrites them. Generated binaries are ignored by
Git and must be restored from the trusted release store in a clean CI checkout.
