# Frontend Release QA Report

Date: 2026-08-06

> Historical snapshot only. These artifacts predate product-version alignment
> and the signed-release publication gate. They were removed from Astro's
> `public/` tree on 2026-08-12 and are not current public downloads.

## Verdict

The Flutter web/mobile client, Astro landing, Android release APK, Linux desktop
packages, and LAN k3s deployment passed the available automated and packaged
runtime checks. The deployed frontend is available at:

- `http://pretty-listener.192.168.0.237.nip.io:8080/`

## Test environment

- Ubuntu 22.04 x86_64
- Flutter 3.44.8 / Dart 3.12.2
- Node.js 24.19.0
- Google Chrome 149.0.7827.155
- k3s v1.36.1+k3s1, rootless
- Android compile/target SDK 36, minimum SDK 24

## Results

| Area | Result | Coverage |
| --- | --- | --- |
| Dart formatting | PASS | 41 files, no pending formatting changes |
| Dart static analysis | PASS | No issues found |
| Flutter unit/widget tests | PASS | 11/11 |
| Brand asset consistency | PASS | Web, PWA, Android, iOS, and desktop variants regenerated from the updated master |
| Astro diagnostics | PASS | 22 files, 0 errors, 0 warnings, 0 hints |
| Astro static build | PASS | 29 localized/legal pages |
| npm dependency audit | PASS | 0 known vulnerabilities |
| Demo functional browser suite | PASS | 6/6 workflows |
| Responsive visual suite | PASS | 10/10 desktop/mobile cases, including a 1600px-tall dark viewport |
| Deployed public visual suite | PASS | Landing and login at desktop/mobile sizes |
| Production OIDC and API smoke | PASS | PKCE login, user info, dialog create/search/delete, temporary-user cleanup |
| Desktop Python suite | PASS | 243 tests, 1 deprecation warning |
| Frozen desktop payload | PASS | 10/10 required runtime checks |
| Linux DEB self-test | PASS | 10/10 required runtime checks |
| Linux AppImage self-test | PASS | 10/10 required runtime checks |
| APK verification | PASS | RSA-4096 signer, APK Signature Scheme v2, zipalign |
| LAN HTTP acceptance | PASS | All 7 locales, Flutter deep links, API, OIDC, security headers, byte ranges |
| k3s rollout | PASS | 2/2 frontend replicas ready; API, Keycloak, MinIO healthy |

The functional browser suite covers theme/language detection and persistence,
the auth guard, dialog create/rename/search/delete, microphone
start/pause/resume/stop, import UI, settings, and clean deep links. The
production auth smoke creates a temporary Keycloak user, exercises the real
backend, deletes the created dialog, and removes the temporary user.

Desktop packaged self-tests load Qt 6.11.1, SQLite, process spawning, Silero
ONNX, CTranslate2, llama.cpp, the model-download runtime, FFmpeg, ffprobe, and
the PulseAudio backend from each distributable package.

## Release artifacts

| Artifact | Size | SHA-256 | Download |
| --- | ---: | --- | --- |
| Android universal APK 1.0.0 | 57,672,860 bytes | `cb5588c4c51ce801edaf5efa3a4b207d0abcce5cd725c74fb2b6c634671e7ac0` | Historical, not published |
| Linux DEB 0.1.0 amd64 | 238,840,292 bytes | `67ad907a5eb6a8dd97a2fa631867a0c21cfe7408938c24537841c8c41be86895` | Historical, not published |
| Linux AppImage 0.1.0 x86_64 | 328,305,144 bytes | `3b01a30a0a52005a72f84682770fdcc789d0fcf729d93ca7e9c6c9acac2c98b7` | Historical, not published |

The historical checksums are retained above for audit only; there is no current
download URL until the signed-release gate passes.

The APK package is `com.prettylistener.pretty_listener`, version code 1,
version name 1.0.0. It contains arm64-v8a, armeabi-v7a, and x86_64 native code
and requests only the expected Internet and microphone permissions.

## Bugs found and fixed

1. Chromium blocked the original rootless ingress port `10080`; the Traefik
   service is now exposed directly on browser-safe LAN port `8080`.
2. Web OIDC completed the authorization-code redirect but could not persist a
   credential on LAN HTTP because WebCrypto requires a secure context. HTTPS
   still uses secure storage; explicitly enabled LAN HTTP now uses tab-scoped
   `sessionStorage`.
3. A paused recording could leave a partial audio chunk unsent. Pause now
   flushes the current chunk before stopping capture.
4. The frozen desktop package omitted the `backports.tarfile` runtime module.
   The PyInstaller specification now bundles the required backports modules.
5. linuxdeploy could not resolve Pillow's hashed private libraries and tried to
   strip the AppImage launcher as an ELF binary. Its library path and executable
   discovery are now configured correctly.
6. Non-root nginx could not create temporary files with a read-only root
   filesystem. A size-limited `/tmp` emptyDir preserves the hardened container
   policy while allowing nginx to run.
7. API `/health` routing intercepted frontend `/healthz`. A dedicated,
   high-priority exact health ingress removes the ambiguity.
8. Location-level cache headers suppressed inherited security headers. Cache
   behavior now uses `expires`, preserving all security headers.
9. Rootless Buildah rejected the unqualified nginx base image. The Dockerfile
   now uses a fully qualified, digest-pinned image and validates nginx config at
   build time.
10. The deployment health request could race ingress endpoint replacement. It
    now uses a bounded retry after a successful Kubernetes rollout.
11. The landing language selector hid its current value and left native option
    contrast to the browser. Its label and options now use explicit theme-aware
    colors with automated WCAG contrast checks.
12. The hero inherited the full viewport height on tall displays, leaving a
    large empty area below the product preview. Its height now follows content,
    with an automated maximum-gap regression check.
13. The red lower-right chat-bubble tail was too subtle at launcher and favicon
    sizes. It is now larger while the arrows and remaining logo geometry stay
    unchanged, and every platform icon variant was regenerated.
14. The Linux release container assumed a standalone desktop repository and a
    relocatable virtual-environment launcher. It now mounts the monorepo root,
    forwards local proxy settings, recreates incompatible environments, and
    invokes PyInstaller through Python.
15. Fresh Ubuntu release images lacked the GPG agent needed to add the Python
    repository. The builder now installs it explicitly.
16. Qt 6.11 AppImage packaging required Wayland and GTK runtime libraries that
    were absent from the builder. They are now bundled, and the resulting
    AppImage passes its packaged self-test.

## Screenshots

Deployed production views:

- [Landing desktop](screenshots/deployed/landing-desktop-viewport.png)
- [Landing mobile](screenshots/deployed/landing-mobile-viewport.png)
- [Landing tall dark](screenshots/deployed/landing-tall-dark-viewport.png)
- [Login desktop](screenshots/deployed/login-desktop.png)
- [Login mobile](screenshots/deployed/login-mobile.png)
- [Authenticated backend dialog](screenshots/deployed/authenticated-dialogs-desktop.png)

Functional and responsive views:

- [Dialogs desktop](screenshots/app-desktop.png)
- [Dialogs mobile](screenshots/app-mobile.png)
- [Dialog detail](screenshots/detail-desktop.png)
- [Active mobile recording](screenshots/record-mobile-active.png)
- [Import](screenshots/import-desktop-functional.png)
- [Settings mobile](screenshots/settings-mobile.png)

## Remaining external checks

- No Android device or emulator was connected, so installation and microphone
  capture on physical Android hardware were not exercised. APK structure,
  metadata, signing, alignment, and native ABIs were verified.
- Google and Yandex buttons use Keycloak identity-provider hints, but live login
  requires OAuth client IDs/secrets that are not present in the repository.
  Generic Keycloak OIDC and the same PKCE callback/token path passed end to end.
- The operating-system file chooser cannot be driven in headless Chrome. The
  import contract and audio metadata/parser tests passed, but a native chooser
  interaction remains manual.
- Windows and macOS packages require native signed runners. This Linux host
  produced and verified the DEB and AppImage advertised by the landing.
- LAN binding and `nip.io` resolution were verified through `192.168.0.237:8080`
  on the host. Reachability from a second physical device and router firewall
  behavior remain environment-specific.
