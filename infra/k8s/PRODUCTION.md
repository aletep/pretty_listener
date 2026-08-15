# Production deployment inputs

`base/` is a fail-closed production template, not a directly deployable
environment. Its `.invalid`, `CHANGE_ME`, and zero-digest values are deliberate:
the backend validator or container runtime rejects them until a private overlay
supplies real deployment values.

Before rendering a production release, the overlay must provide:

- immutable digest references for every container and init container
  (`repository@sha256:<64 lowercase hex>`);
- Keycloak issuer/JWKS URLs, public CORS origins, trusted API/admin hosts;
- PostgreSQL (`postgresql+asyncpg` with required TLS), Redis (`rediss`), Kafka
  TLS bootstrap servers, and private/public HTTPS S3 endpoints plus bucket;
- cursor-signing, 32-byte base64 voiceprint, S3, and summary credentials through
  an external/sealed secret provider resource; no core `Secret` object, including
  an empty placeholder or a populated copy of `secret.example.yaml`, may appear in
  the rendered release manifest;
- an HTTPS OpenAI-compatible summary endpoint/model/API key;
- the initial HTTPS STT provider/model/route and its secret reference.

The imported Keycloak realm contains separate public PKCE clients. Keep the
desktop dynamic loopback registration (`http://127.0.0.1:*`) separate from the
mobile client's exact callback (`http://127.0.0.1:43871/`); do not merge them
into a broader native client registration.

The provider credential is stored only in the environment variable derived as
`PL_PROVIDER_SECRET__<NAMESPACE>__<NAME>__<KEY>`. PostgreSQL stores those three
reference segments, never the credential. The migration job runs Alembic and
then idempotently reconciles the initial provider/route. This removes the fresh
cluster deadlock where provider-aware readiness would otherwise keep the admin
API out of Service endpoints before the first provider could be created.

Provision the S3 bucket and all external services before the rollout. The API
readiness probe verifies PostgreSQL, Redis, S3, at least one enabled routed STT
provider, and the summary provider. Keep those checks enabled in production.

Render and policy-check the private overlay before applying it. Reject output
that still contains `example.invalid`, `CHANGE_ME`, the zero backend digest, an
image without a SHA-256 digest, a non-loopback plaintext HTTP URL, or a core
`Secret` object. Restrict the template's broad external egress CIDRs to the actual
managed-service networks in that overlay.
