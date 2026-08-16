# Single-node production-host profile

This profile keeps the existing VPN host out of Kubernetes and Docker bridge
networking. Distro Nginx is the only public listener. Two daemonless Podman
containers use `--network=host` and bind only to loopback:

- backend API: `127.0.0.1:18000`, published as `https://prettylistener.ru/api/`;
- Keycloak: `127.0.0.1:18080/auth`, published as `https://prettylistener.ru/auth/`.

The Nginx default servers reject unknown hostnames, so a future domain can be
added as an independent `server_name` vhost with its own document root and
certificate. It will not fall through to Pretty Listener.

## Release status and intentional limits

This is a **staging/demo bridge**, not the repository's production profile. It
does not weaken `AppSettings` production validation: the backend runs with
`ENVIRONMENT=staging` because the full production mode correctly requires TLS
PostgreSQL, durable S3, Kafka, Redis, a real transcription provider, and a real
summary provider.

The bridge has these important limitations:

- SQLite is a single-host, single-API persistence layer. It has no HA and the
  PostgreSQL locking/concurrency guarantees are not available.
- Object storage and the event bus are process-local memory. Audio and queued
  events disappear on restart.
- Released desktop/mobile clients cannot upload to the returned `memory://`
  URL. Therefore cloud transcription endpoints are present but the real client
  transcription pipeline is **not operational** in this profile.
- No transcription worker, outbox publisher, or cleanup worker is started;
  separate processes cannot share the in-memory bus or object store.
- Redis and backend rate limiting are disabled. Nginx supplies only a basic
  per-address request limit.
- Public Nginx access to both the backend operator API and Keycloak Admin API is
  blocked; administration is loopback-only.
- Summaries use the mock provider and must not be represented as AI summaries.
- Keycloak uses `start-dev` with a persistent H2 database. It is suitable only
  for a low-traffic bridge and is not an HA or vendor-supported production
  identity deployment.
- `/health/ready` checks the enabled bridge dependencies only. A green response
  is not evidence that transcription, durable delivery, backup, or restore is
  ready for production.

Use the repository's strict production configuration with external managed
dependencies to make the desktop cloud transcription path honest. At minimum,
replace SQLite with PostgreSQL, memory object storage with S3-compatible durable
storage, the memory bus with Kafka, enable Redis, and configure real STT and
summary providers before changing `ENVIRONMENT` to `production`.

## Host preparation

Do not install k3s, a Docker daemon, or a container bridge. Do not flush or
replace nftables rules and do not restart VPN/network services. Follow the
server handoff for the one permitted firewall change (opening web TCP ports)
and preserve all VPN rules verbatim.

Install distro packages for Podman, Nginx, Python 3, and the existing ACME
client. Copy the reviewed checkout to `/opt/pretty-listener`, then install the
directories and templates:

```bash
sudo install -D -m 0644 \
  infra/production-host/tmpfiles.d/pretty-listener.conf \
  /etc/tmpfiles.d/pretty-listener.conf
sudo systemd-tmpfiles --create /etc/tmpfiles.d/pretty-listener.conf

sudo install -D -m 0644 \
  infra/production-host/systemd/pretty-listener-keycloak.service \
  /etc/systemd/system/pretty-listener-keycloak.service
sudo install -D -m 0644 \
  infra/production-host/systemd/pretty-listener-backend.service \
  /etc/systemd/system/pretty-listener-backend.service
sudo install -D -m 0644 \
  infra/production-host/nginx/prettylistener.ru.conf \
  /etc/nginx/sites-available/prettylistener.ru.conf
```

The numeric directory owners in the tmpfiles template match the pinned
container image users: backend UID/GID 10001 and Keycloak UID 1000. Keycloak's
container primary group is root; the owner UID supplies the required write access.

## Images and configuration

Pull the immutable Keycloak image used by the unit. Build the backend from the
reviewed release tree, then record its immutable local image ID rather than a
mutable tag:

```bash
sudo podman pull \
  quay.io/keycloak/keycloak@sha256:4883630ef9db14031cde3e60700c9a9a8eaf1b5c24db1589d6a2d43de38ba2a9
sudo podman build -f backend/Dockerfile \
  -t localhost/pretty-listener-backend:production-host .
sudo podman image inspect --format '{{.Id}}' \
  localhost/pretty-listener-backend:production-host
```

Copy the three examples to `/etc/pretty-listener/backend.env`,
`keycloak.env`, and `images.env`, all owned by root with mode `0600`. Replace
every sentinel. Do not put generated values in the repository, shell history,
or this README. Required secret formats are:

- `CURSOR_SIGNING_KEY`: at least 32 unpredictable bytes represented as text;
- `VOICEPRINT_MASTER_KEY`: base64 encoding of exactly 32 random bytes;
- `KC_BOOTSTRAP_ADMIN_PASSWORD`: a unique high-entropy password;
- `PRETTY_LISTENER_BACKEND_IMAGE`: the `sha256:...` image ID printed above.

Render the production URL overlay over the canonical realm and install the
result before the first Keycloak start:

```bash
python3 infra/production-host/scripts/render-keycloak-realm.py \
  --base infra/keycloak/pretty-listener-realm.json \
  --overlay infra/production-host/keycloak/realm-overlay.json \
  | sudo tee /etc/pretty-listener/keycloak/pretty-listener-realm.json >/dev/null
sudo chmod 0644 /etc/pretty-listener/keycloak/pretty-listener-realm.json
```

The overlay registers `https://prettylistener.ru/app/*` for the web client and
the apex `https://prettylistener.ru` origin. Desktop and mobile retain their
PKCE loopback redirects. It also enables bounded Keycloak brute-force
protection before the realm becomes public. `--import-realm` imports only into
an empty H2 realm; it does not update existing persistent realm data. Treat
this profile as a fresh install, or reconcile an existing realm through the
Keycloak Admin API before enabling public login.

## Static files, TLS, and startup

Place the landing build at `/var/www/prettylistener/site/`, the Flutter web build at
`/var/www/prettylistener/site/app/`, and release downloads below
`/var/www/prettylistener/site/downloads/`. Preserve release manifest paths and file
hashes when copying artifacts.

The Nginx template assumes the certificate at
`/etc/letsencrypt/live/prettylistener.ru/` covers both `prettylistener.ru` and
`www.prettylistener.ru`. Its HTTP vhost serves the ACME webroot from
`/var/www/prettylistener/acme` and redirects everything else. Obtain or expand the
certificate using the safe webroot procedure from the server handoff before
enabling the TLS vhost.

The approved ACME webroot is `/var/www/prettylistener/acme`. The default TLS
server deliberately uses the same certificate and returns status 444 because
the server's nginx 1.18 does not provide `ssl_reject_handshake`. Disable any
conflicting distro default vhost only after reviewing and backing it up; there
must be exactly one `default_server` per address and port.

After validating configuration, start the services:

```bash
sudo nginx -t
sudo systemctl daemon-reload
sudo systemctl enable --now pretty-listener-keycloak.service
sudo systemctl enable --now pretty-listener-backend.service
sudo ln -s /etc/nginx/sites-available/prettylistener.ru.conf \
  /etc/nginx/sites-enabled/prettylistener.ru.conf
sudo nginx -t
sudo systemctl reload nginx
```

The backend unit runs `alembic upgrade head` in a one-shot container before
each API start. It does not use `AUTO_CREATE_SCHEMA`.

## Verification and operations

Verify the actual listeners after every change. Ports 18000 and 18080 must be
loopback-only, while only Nginx owns public ports 80 and 443:

```bash
sudo ss -ltnp
curl -fsS -H 'Host: prettylistener.ru' http://127.0.0.1:18000/health/live
curl -fsS https://prettylistener.ru/api/health/live
curl -fsS https://prettylistener.ru/api/health/ready
curl -fsS \
  https://prettylistener.ru/auth/realms/pretty-listener/.well-known/openid-configuration
```

The units cap the backend at 320 MiB/0.75 CPU and Keycloak at 768 MiB/0.75 CPU.
On a 2 GiB VPN host this leaves limited headroom for Nginx, the OS, and VPN
services; monitor cgroup memory and journal OOM events. Do not raise both limits
without measuring the VPN baseline. Back up SQLite and H2 only while their
services are stopped, and test restoration off-host. H2 is not a substitute
for a production Keycloak database.

For another domain, add a new Nginx file with its own exact `server_name`, root,
and certificate. Do not edit these application containers, expose their
loopback ports, or reuse the Pretty Listener vhost as a catch-all.
