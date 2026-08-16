# Pretty Listener

<p align="center">
  <img src="desktop/packaging/assets/pretty-listener-256.png" width="128" height="128" alt="Pretty Listener logo">
</p>

Pretty Listener is a local-first product for recording, transcribing, organizing,
and summarizing conversations. This repository is organized as a product monorepo.

## Components

| Directory | Purpose | Status |
| --- | --- | --- |
| [`desktop`](desktop/README.md) | PySide6 desktop application and native release packages | Active |
| [`backend`](backend/README.md) | Cloud API, synchronization, STT jobs, and administration | MVP |
| [`frontend`](frontend/README.md) | Future web application | Reserved |
| [`mobile`](mobile/README.md) | Future mobile clients | Reserved |
| [`infra`](infra/README.md) | Kubernetes, Kafka, databases, and deployment manifests | MVP |

The desktop application remains fully functional without an account or cloud
connection. Cloud services are an optional extension for synchronization and remote
transcription.

## Desktop Development

```bash
cd desktop
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
pretty-listener
```

Run its tests from the same directory:

```bash
python -m pytest -q
```

Production release instructions live in
[`desktop/README.md`](desktop/README.md#production-releases).

## Release preflight

The repository-level gate exercises the backend, desktop, Flutter client,
landing build/browser smoke tests, dependency locks, and infrastructure manifests:

```bash
scripts/release-preflight.sh code
```

The publication gate additionally requires a disposable PostgreSQL database, a
fully populated production Kustomize overlay, production cloud endpoints, verified
native runtime inputs, signed download manifests, and a clean checkout:

```bash
scripts/release-preflight.sh publish
```

Run `scripts/release-preflight.sh --help` for the required environment variables.
The PostgreSQL URL supplied to the publication gate must never point at a database
containing user data: the migration tests intentionally modify that database.

Build the deployable static frontend separately from the QA preflight output:

```bash
export SITE_URL=https://prettylistener.ru
export PRETTY_LISTENER_RELEASE_API_BASE_URL=https://prettylistener.ru/api
export PRETTY_LISTENER_RELEASE_OIDC_ISSUER=https://prettylistener.ru/auth/realms/pretty-listener
scripts/build-production-frontend.sh
```

The builder requires a clean commit, pins the full source revision into Flutter,
requires the staged signed downloads, and fails if the generated
`frontend/landing/dist/` still contains localhost, reserved placeholder domains,
release-test endpoints, hidden download CTAs, or missing localized release pages.

GitLab runs the source gate on merge requests, the default branch, and tags. A tag
also runs the stricter publication gate and cannot pass without the protected
production variables and verified release inputs listed by `--help`. Its shell
runner must carry the `pretty-listener-release` tag and provide the toolchains
reported by the preflight help (including Node 24, Flutter, Docker, and kubectl or
K3s) plus uv and Python 3.11 for the publication helper. Project Python
environments, including its Ed25519 verifier, are created reproducibly from the
committed lock files.

### GitLab publication bundle

A protected tag job obtains signed Android and desktop outputs from an immutable
HTTPS tar bundle instead of relying on files left on a particular runner. Configure
the protected variables `PRETTY_LISTENER_RELEASE_BUNDLE_URL` and
`PRETTY_LISTENER_RELEASE_BUNDLE_SHA256` (the SHA-256 of the compressed bundle).
If the endpoint requires a credential, add the masked, protected variable
`PRETTY_LISTENER_RELEASE_BUNDLE_AUTHORIZATION` containing the complete
`Authorization` value. It is read from the environment and is never placed on a
command line; credentials embedded in the URL are rejected.

The tar has no wrapper directory and uses this layout:

```text
android/app-release.apk
android/output-metadata.json
desktop/release-manifest.json
desktop/desktop-release-manifest.json.sig
desktop/desktop-release-public-key.pem
desktop/pretty-listener_<version>_amd64.deb
desktop/PrettyListener-<version>-x86_64.AppImage
```

The detached signature is canonical base64 Ed25519 over the exact manifest bytes.
The bundled public key must exactly match
`release/keys/linux-ed25519-public.pem`, and the signed manifest must name both
files and record that key's SHA-256. The desktop filenames, sizes, and hashes must
then match the authenticated manifest. Other desktop artifacts may be included
under `desktop/`. The job rejects HTTP, checksum or signature mismatches,
unpinned keys, traversal paths, links, devices, and incomplete bundles before
staging downloads. It then runs `npm run stage:downloads` with the tag revision,
commit time, production URLs, expected Android signer, and explicit `apksigner`
and `aapt` paths before starting the publication preflight. Those inputs use
protected variables `PRETTY_LISTENER_RELEASE_API_BASE_URL`,
`PRETTY_LISTENER_RELEASE_OIDC_ISSUER`,
`PRETTY_LISTENER_ANDROID_RELEASE_CERT_SHA256`, `PRETTY_LISTENER_APKSIGNER`, and
`PRETTY_LISTENER_AAPT`. Publication fails closed for an unprotected tag or any
missing input.
