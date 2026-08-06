# Pretty Listener Mobile

Android and iOS are implemented as targets of the shared Flutter project in
[`../frontend/app`](../frontend/app). This avoids a second mobile product layer
while retaining native permissions, launcher assets, signing, and packaging.

Build and environment instructions are in
[`../frontend/app/README.md`](../frontend/app/README.md). Keep this directory for
future mobile-only native bridges or store metadata; application screens and
business logic belong to the shared Flutter client.
