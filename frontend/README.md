# Pretty Listener Frontend

The frontend is implemented as two cooperating projects:

- `landing/` is a static Astro marketing and policy site with seven locales,
  SEO metadata, system/light/dark themes, and a responsive product presentation.
- `app/` is one Flutter codebase for Web/PWA, Android, and iOS. On the web it is
  mounted below `/app/` and uses clean path-based routes.

The implementation follows
[`FRONTEND_TECHNICAL_SPEC.md`](FRONTEND_TECHNICAL_SPEC.md) and the public backend
contracts in
[`../backend/BACKEND_TECHNICAL_SPEC.md`](../backend/BACKEND_TECHNICAL_SPEC.md).

## Build The Site

From the repository root, use the production builder for a deployable bundle.
It requires a clean checkout and explicit HTTPS public URLs, embeds the full
source revision, uses the production web/mobile OIDC client IDs, and rejects
generated output that still contains local, `.invalid`, or release-smoke
endpoints. It also requires the signed Android/Linux download staging area;
production HTML cannot be built in the misleading "downloads unavailable"
state:

```bash
export SITE_URL=https://prettylistener.ru
export PRETTY_LISTENER_RELEASE_API_BASE_URL=https://prettylistener.ru/api
export PRETTY_LISTENER_RELEASE_OIDC_ISSUER=https://prettylistener.ru/auth/realms/pretty-listener
scripts/build-production-frontend.sh
```

The deployable static tree is written to `landing/dist/`. Do not deploy the
output of `scripts/release-preflight.sh`: its Flutter build deliberately uses
mock release-preflight endpoints for browser tests.

From this `frontend/` directory, the equivalent individual commands for a
local or QA build are:

```bash
cd app
flutter pub get
flutter build web --release --base-href /app/ \
  --dart-define=DEMO_MODE=false \
  --dart-define=API_BASE_URL=https://api.example.com \
  --dart-define=OIDC_ISSUER=https://id.example.com/realms/pretty-listener \
  --dart-define=OIDC_WEB_CLIENT_ID=pretty-listener-web \
  --dart-define=BUILD_SOURCE_REVISION="$(git rev-parse HEAD)"

cd ../landing
npm install
npm run test:release
npm run build
npm run mount:app
npm run preview:site
```

The integrated preview is available at `http://localhost:4173`. Prominent landing
CTAs open `/{locale}/downloads/`; explicit sign-in links and direct `/app/...`
routes use the same origin. The download center publishes a latest page, a
version archive, and stable `/{locale}/downloads/<version>/` detail pages.
When a newer semantic version is staged, the validated former release is
snapshotted into `landing/release-archive/<version>/`; production builds retain
those immutable files and generate a selectable page for every archived version.
Production environment values and
native build commands are documented in [`app/README.md`](app/README.md). For a
local demo bundle use a profile build with `--dart-define=DEMO_MODE=true`;
release builds deliberately reject demo mode.

The Flutter, backend, and desktop product versions must match; the landing
validation currently expects the shared product version. Download binaries are never read from
`landing/public/`. An ordinary build intentionally omits `/downloads/` and hides
its CTAs until `npm run stage:downloads` has validated a version-aligned,
release-signed APK and a signed desktop release manifest. Every artifact is also
published below the immutable `/downloads/<version>/` path. The staging inputs are
documented in `landing/release-downloads/README.md`; `npm run
validate:downloads` is the release gate, while `npm run check` also supports the
safe no-download state.

## Checks

```bash
cd landing
npm run test:release
npm run check
npm run test:visual

cd ../app
dart analyze
NO_PROXY=localhost,127.0.0.1 flutter test
```

The landing reuses the desktop product identity. Flutter launcher icons and PWA
variants are generated from the same source asset.
