# Public release identities

These public identities pin the first Pretty Listener release signing keys.
Private keys are stored outside the repository and backed up only in an
encrypted recovery archive.

- `linux-ed25519-public.pem` verifies the detached signature of the Linux
  desktop release manifest.
- `android-release-certificate.pem` is the certificate used by the Android
  application signing key. Future Android updates must use the same private
  key or installed clients will reject them.

Expected SHA-256 fingerprints:

```text
Linux public key PEM: 033129a8d7b949f6bf321b0c8874d789853ea4875550b7bce9354f08dc5d467f
Android certificate DER: 8a2bb547b74011d4e0c8c53a45e9ef4a0d93f75ae159cf067a3213e7a3f7e765
```
