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
| [`backend`](backend/BACKEND_TECHNICAL_SPEC.md) | Cloud API, synchronization, STT jobs, and administration | Specification |
| [`frontend`](frontend/README.md) | Future web application | Reserved |
| [`mobile`](mobile/README.md) | Future mobile clients | Reserved |
| [`infra`](infra/README.md) | Kubernetes, Kafka, databases, and deployment manifests | Reserved |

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
python -m unittest discover -s tests
```

Production release instructions live in
[`desktop/README.md`](desktop/README.md#production-releases).
