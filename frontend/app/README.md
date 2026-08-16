# Pretty Listener Flutter Client

Shared authenticated client for Flutter Web/PWA, Android, and iOS. The public
landing is implemented separately in `../landing`; the production web build is
served below `/app/`.

## Included

- Google and Yandex OIDC entry points through Keycloak, using Authorization Code
  with PKCE and provider hints.
- Secure credential persistence, refresh-token support, safe internal return
  routes, and a development-header mode for the local backend.
- Responsive desktop sidebar and mobile bottom navigation.
- Dialog create, rename, delete, search, transcript, speaker, summary, and export
  views.
- Live PCM microphone capture with five-second backend chunks.
- WAV/FLAC import with parsed sample rate, channels, and duration.
- Voiceprint consent management and seven UI locales.
- System/light/dark themes, cached read fallback, demo data, PWA assets, and
  native microphone permissions.

## Local Preview

```bash
flutter pub get
flutter run -d chrome --web-port 3000 --dart-define=DEMO_MODE=true
```

The demo mode is enabled by default and persists sample changes on the device.
It never sends recorded audio to the backend.

To use a backend running with `AUTH_MODE=development`:

```bash
flutter run -d chrome --web-port 3000 \
  --dart-define=DEMO_MODE=false \
  --dart-define=API_BASE_URL=http://localhost:8000 \
  --dart-define=DEV_USER=flutter-local
```

## OIDC Configuration

Cloud builds accept these compile-time values:

| Define | Default | Purpose |
| --- | --- | --- |
| `DEMO_MODE` | `true` | Select demo or REST/OIDC repositories |
| `API_BASE_URL` | `http://localhost:8000` | Pretty Listener backend origin |
| `OIDC_ISSUER` | local `pretty-listener` realm | Keycloak issuer |
| `OIDC_WEB_CLIENT_ID` | `pretty-listener-web` | Public web PKCE client |
| `OIDC_MOBILE_CLIENT_ID` | `pretty-listener-mobile` | Dedicated native loopback PKCE client |
| `OIDC_GOOGLE_ENABLED` | `false` | Show Google only after the Keycloak `google` IdP is configured |
| `OIDC_YANDEX_ENABLED` | `false` | Show Yandex only after the Keycloak `yandex` IdP is configured |
| `DEV_USER` | empty | Local-only `X-Dev-User` identity |
| `ALLOW_INSECURE_LOCAL_HTTP` | `false` | Permit explicit HTTP endpoints only on loopback or RFC1918 LAN hosts |
| `BUILD_SOURCE_REVISION` | empty | Full 40/64-character source revision required by release builds |

Enabled Google and Yandex buttons send `kc_idp_hint=google|yandex`. They stay
hidden by default, and the official production builders currently force both
flags off. Enable them in a future release only after those exact Keycloak IdP
aliases and external credentials are configured and verified. Native auth uses the dedicated public
`pretty-listener-mobile` client with PKCE S256 and the exact loopback callback
`http://127.0.0.1:43871/`.
No provider secret is compiled into Flutter.
The generic Pretty Listener button opens the realm login page and keeps a local
cluster usable before external Google/Yandex IdP credentials are installed.

## Builds

For the integrated deployable web/landing tree, prefer
`../../scripts/build-production-frontend.sh`. It requires `SITE_URL`,
`PRETTY_LISTENER_RELEASE_API_BASE_URL`, and
`PRETTY_LISTENER_RELEASE_OIDC_ISSUER`, builds from a clean commit, and scans the
result for local and release-test sentinels. The commands below are the native
and component-level equivalents.

Public Android APKs must be built with `../../scripts/build-production-android.sh`
from a clean committed `HEAD`. Load the signing variables from the protected
workstation/CI environment with shell tracing disabled; do not place passwords
on a command line or in Git. The release workstation keeps its env file outside
the repository at
`~/.config/pretty-listener/release-signing/android-signing.env`.

```bash
set +x
set -a
source ~/.config/pretty-listener/release-signing/android-signing.env
set +a
export PRETTY_LISTENER_RELEASE_API_BASE_URL=https://prettylistener.ru/api
export PRETTY_LISTENER_RELEASE_OIDC_ISSUER=https://prettylistener.ru/auth/realms/pretty-listener
export PRETTY_LISTENER_ANDROID_RELEASE_CERT_SHA256='<pinned public certificate SHA-256>'
../../scripts/build-production-android.sh
```

The script requires the four existing `PRETTY_LISTENER_ANDROID_*` keystore
variables plus the public certificate fingerprint. Before compiling it checks
that the checkout is clean, the keystore is outside Git with private file
permissions, its selected alias matches
`../../release/keys/android-release-certificate.pem`, and both endpoints are
canonical public HTTPS URLs (the API must end in `/api`). After compiling it
verifies the universal APK signature, v2 signing, package/version, minSdk,
supported ABIs, embedded endpoint/revision provenance, and Gradle output
metadata. It writes the verified files to:

```text
build/app/outputs/flutter-apk/app-release.apk
build/app/outputs/apk/release/output-metadata.json
```

```bash
RELEASE_REVISION="$(git rev-parse HEAD)"

flutter build web --release --base-href /app/ \
  --dart-define=DEMO_MODE=false \
  --dart-define=API_BASE_URL=https://api.example.com \
  --dart-define=OIDC_ISSUER=https://id.example.com/realms/pretty-listener \
  --dart-define=OIDC_WEB_CLIENT_ID=pretty-listener-web \
  --dart-define=BUILD_SOURCE_REVISION="$RELEASE_REVISION"

flutter build appbundle --release \
  --dart-define=DEMO_MODE=false \
  --dart-define=API_BASE_URL=https://api.example.com \
  --dart-define=OIDC_ISSUER=https://id.example.com/realms/pretty-listener \
  --dart-define=OIDC_MOBILE_CLIENT_ID=pretty-listener-mobile \
  --dart-define=BUILD_SOURCE_REVISION="$RELEASE_REVISION"

flutter build ipa --release \
  --dart-define=DEMO_MODE=false \
  --dart-define=API_BASE_URL=https://api.example.com \
  --dart-define=OIDC_ISSUER=https://id.example.com/realms/pretty-listener \
  --dart-define=OIDC_MOBILE_CLIENT_ID=pretty-listener-mobile \
  --dart-define=BUILD_SOURCE_REVISION="$RELEASE_REVISION"
```

Release mode rejects demo mode, `DEV_USER`, missing source provenance, and
public HTTP endpoints. Private-LAN HTTP must be enabled explicitly with
`ALLOW_INSECURE_LOCAL_HTTP=true`. Public release-signed Android artifacts are
stricter and always require explicit production HTTPS endpoints. For a
distributable Android build, provide all four signing variables. Release tasks
fail closed when they are absent:

```bash
export PRETTY_LISTENER_ANDROID_KEYSTORE=/secure/path/pretty-listener-release.p12
export PRETTY_LISTENER_ANDROID_STORE_PASSWORD='...'
export PRETTY_LISTENER_ANDROID_KEY_ALIAS=pretty-listener
export PRETTY_LISTENER_ANDROID_KEY_PASSWORD='...'
```

For a non-public local APK smoke test only, explicitly opt into Flutter's debug
key with `PRETTY_LISTENER_ALLOW_DEBUG_RELEASE_SIGNING=true`. The landing release
stager rejects debug-signed APKs and requires the expected release certificate
SHA-256 digest. A release-signed Android build also requires the production
HTTPS endpoints, `pretty-listener-mobile`, and a full `BUILD_SOURCE_REVISION`;
those public values are embedded in the APK manifest and compared with explicit
landing release inputs before publication. The debug certificate is rejected
even when its digest is supplied to the stager.

iOS builds require macOS, Xcode, signing, and provisioning profiles.

After building Flutter Web, mount it into the static site:

```bash
cd ../landing
npm run build
npm run mount:app
npm run preview:site
```

## Verification

```bash
dart analyze
NO_PROXY=localhost,127.0.0.1 flutter test
flutter build web --release --base-href /app/ \
  --dart-define=DEMO_MODE=false \
  --dart-define=API_BASE_URL=https://api.example.com \
  --dart-define=OIDC_ISSUER=https://id.example.com/realms/pretty-listener \
  --dart-define=OIDC_WEB_CLIENT_ID=pretty-listener-web \
  --dart-define=BUILD_SOURCE_REVISION="$(git rev-parse HEAD)"
```

The `NO_PROXY` override is only needed in environments that route localhost
through a global HTTP proxy. Landing checks and Playwright visual smoke tests live
in `../landing`.

## Current Backend Dependencies

- Real Google/Yandex login needs IdP credentials and a dedicated mobile OIDC
  client in Keycloak.
- Summary generation sends the complete ordered transcript to
  `POST /v1/dialogs/{id}/summary-jobs` with a deterministic idempotency key.
- The current transcription contract accepts WAV, FLAC, and PCM chunks. MP3,
  M4A, and OGG remain available in preview mode but are blocked in cloud mode
  until backend decoding accepts them.
- Export is produced locally from backend transcript data because a server export
  endpoint is not implemented yet.
