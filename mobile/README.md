# Pretty Listener Mobile

Android and iOS are implemented as targets of the shared Flutter project in
[`../frontend/app`](../frontend/app). This avoids a second mobile product layer
while retaining native permissions, launcher assets, signing, and packaging.

Build and environment instructions are in
[`../frontend/app/README.md`](../frontend/app/README.md). Keep this directory for
future mobile-only native bridges or store metadata; application screens and
business logic belong to the shared Flutter client.

Use [`../scripts/build-production-android.sh`](../scripts/build-production-android.sh)
for a downloadable Android APK. It is the release gate for the clean source
revision, production endpoints, pinned signing identity, and generated artifact;
manual `flutter build apk` output is not publication-ready.
