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

```bash
cd app
flutter pub get
flutter build web --release --base-href /app/

cd ../landing
npm install
npm run build
npm run mount:app
npm run preview:site
```

The integrated preview is available at `http://localhost:4173`; landing CTAs and
direct `/app/...` routes use the same origin. Production environment values and
native build commands are documented in [`app/README.md`](app/README.md).

## Checks

```bash
cd landing
npm run check
npm run test:visual

cd ../app
dart analyze
NO_PROXY=localhost,127.0.0.1 flutter test
```

The landing reuses the desktop product identity. Flutter launcher icons and PWA
variants are generated from the same source asset.
