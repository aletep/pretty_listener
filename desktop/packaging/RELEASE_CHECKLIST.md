# Desktop release checklist

This checklist is the publication gate for the six default native artifacts and the
optional Linux/Windows NVIDIA flavor. A successful local build is not by itself approval
for public distribution.

## Current blockers

- `packaging/ffmpeg-manifest.json` is not release-ready only for the two macOS targets.
  Windows and Linux now use the same immutable, hash-pinned LGPL autobuild and pinned
  FFmpeg source and build-recipe revisions; macOS arm64/x86_64 still need reviewed
  native archives.
- Before public distribution, legal review must confirm that the chosen static FFmpeg
  builds satisfy all enabled third-party dependency notices and LGPL source/relinking
  obligations. Exact Windows/Linux FFmpeg and build-recipe bytes are now recorded, but
  that provenance is not a substitute for legal approval.
- Every target in `packaging/parakeet-runtime-manifest.json` has
  `release_ready: false`; reviewed archives, immutable provenance, hashes, and complete
  license notices must be registered.
- Signing code is present and fail-closed, but a release still requires external
  credentials: a Windows code-signing certificate/private key plus RFC 3161 timestamp
  service, and a macOS Developer ID Application identity plus notarytool keychain
  profile. The finalizer refuses to create a publication manifest without hash-bound
  verified signing/notarization reports from every Windows and macOS builder.

Do not work around these gates with placeholder values, mutable downloads, or a locally
compiled unregistered binary.

## Before native builds

1. Set the same real production values on every native builder:
   `PRETTY_LISTENER_RELEASE_API_BASE_URL`,
   `PRETTY_LISTENER_RELEASE_OIDC_ISSUER`, and optionally
   `PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID`.
2. Confirm the OIDC issuer exposes discovery/JWKS over HTTPS and that its public desktop
   client requires Authorization Code + PKCE S256 and allows only the loopback callback
   family `http://127.0.0.1:*`. No client secret belongs in the desktop package.
3. Register all FFmpeg and Parakeet archives. Native builders fetch registered FFmpeg
   archives into `packaging/vendor/` and verify both the archive and complete extracted
   file set. FFmpeg registration also binds the source and build-recipe archives to their
   exact revisions. Place verified Parakeet payloads under `packaging/vendor/`, or
   provide the documented manifest/payload overrides; Parakeet registration additionally
   requires the matching reviewed build receipt.
   The Linux builder separately fetches and verifies the immutable linuxdeploy input
   recorded in `packaging/linuxdeploy-manifest.json`.
4. Run:

   ```bash
   python3 packaging/release_tools.py validate-cloud-config \
     --api-base-url "$PRETTY_LISTENER_RELEASE_API_BASE_URL" \
     --oidc-issuer "$PRETTY_LISTENER_RELEASE_OIDC_ISSUER" \
     --oidc-client-id "${PRETTY_LISTENER_RELEASE_OIDC_CLIENT_ID:-pretty-listener-desktop}"
   python3 packaging/release_tools.py check-release-inputs
   python3 packaging/release_tools.py check-linux-release-inputs
   python3 -m pytest -q tests/test_release_packaging.py tests/test_parakeet_packaging.py tests/test_self_test.py tests/test_cloud.py tests/test_auth.py
   ```

5. Build from a clean, reviewed commit using Python 3.11 and the exact platform lock.
   The multi-platform gate remains strict. A Linux-only release may omit the optional,
   unregistered Parakeet runtime; its builder records that capability as false and
   repeats the Linux-specific input gate before Docker/Buildah or pip.

## Artifact verification

- Build Windows x64, Linux x86_64, macOS arm64, and macOS x86_64 natively. PyInstaller is
  not a cross-compiler.
- Keep all six default artifacts and six matching frozen `self-test-*.json` reports in
  `dist/release/<version>/`. If NVIDIA artifacts are present, all four artifacts and all
  four NVIDIA self-test reports are required as one complete flavor.
- Verify NVIDIA artifacts on a host that supplies the documented CUDA 12/cuBLAS runtime.
  CUDA runtime libraries must not be redistributed in the application payload; see
  `NVIDIA_RUNTIME.md`.
- Verify Windows signatures on both the standalone executable and installer. Verify the
  signed and notarized macOS app/DMG, including stapled tickets, from a clean machine.
- Install/uninstall the Windows installer, extract/install the Debian package, run the
  AppImage, and mount/run both DMGs. Retain their generated frozen self-test reports.

## Finalization and publication

Run `packaging/finalize-release.sh`. It fails unless every native input is release-ready,
all required artifacts exist, all frozen self-tests passed with the expected platform
capabilities, and every artifact reports the same valid bundled cloud configuration. It
writes `SHA256SUMS` and `release-manifest.json` with FFmpeg, Parakeet, linuxdeploy,
cloud, and optional CUDA-wheel provenance. It also rejects native artifacts whose
self-tests report different source commit hashes.

Before publication, independently verify `SHA256SUMS`, platform signatures/notarization,
license/notice payloads, pinned linuxdeploy provenance, production OIDC login through
the ephemeral loopback callback, account restore/logout, quota display, remote
transcription and summary, and explicit
fallback to local processing during auth, quota, provider, and network failures.
