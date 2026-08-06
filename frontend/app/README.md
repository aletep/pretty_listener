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
| `OIDC_MOBILE_CLIENT_ID` | `pretty-listener-desktop` | Development loopback PKCE client |
| `DEV_USER` | empty | Local-only `X-Dev-User` identity |
| `ALLOW_INSECURE_LOCAL_HTTP` | `false` | Permit explicit HTTP endpoints only on loopback or RFC1918 LAN hosts |

Google and Yandex buttons send `kc_idp_hint=google|yandex`. Production requires
those exact Keycloak IdP aliases and dedicated mobile redirect configuration.
No provider secret is compiled into Flutter.
The generic Pretty Listener button opens the realm login page and keeps a local
cluster usable before external Google/Yandex IdP credentials are installed.

## Builds

```bash
flutter build web --release --base-href /app/ \
  --dart-define=DEMO_MODE=false \
  --dart-define=API_BASE_URL=https://api.example.com \
  --dart-define=OIDC_ISSUER=https://id.example.com/realms/pretty-listener

flutter build appbundle --release --dart-define=DEMO_MODE=false
flutter build ipa --release --dart-define=DEMO_MODE=false
```

Release mode rejects public HTTP endpoints. Private-LAN HTTP must be enabled
explicitly with `ALLOW_INSECURE_LOCAL_HTTP=true`. For a distributable Android
build, provide all four signing variables; otherwise the local build falls back
to Flutter's debug key:

```bash
export PRETTY_LISTENER_ANDROID_KEYSTORE=/secure/path/pretty-listener-release.p12
export PRETTY_LISTENER_ANDROID_STORE_PASSWORD='...'
export PRETTY_LISTENER_ANDROID_KEY_ALIAS=pretty-listener
export PRETTY_LISTENER_ANDROID_KEY_PASSWORD='...'
```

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
flutter build web --release --base-href /app/
```

The `NO_PROXY` override is only needed in environments that route localhost
through a global HTTP proxy. Landing checks and Playwright visual smoke tests live
in `../landing`.

## Current Backend Dependencies

- Real Google/Yandex login needs IdP credentials and a dedicated mobile OIDC
  client in Keycloak.
- The current backend has summary storage but no summary-job endpoint. The real
  repository reports this capability as unavailable instead of fabricating a
  client-side result.
- The current transcription contract accepts WAV, FLAC, and PCM chunks. MP3,
  M4A, and OGG remain available in preview mode but are blocked in cloud mode
  until backend decoding accepts them.
- Export is produced locally from backend transcript data because a server export
  endpoint is not implemented yet.
