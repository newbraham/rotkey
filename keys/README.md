# Release signing keys

The [v0.3.0 public key](rotkey-mldsa65-public.pem) verifies the ML-DSA-65
signature on `SHA256SUMS` for the [v0.3.0 release](https://github.com/newbraham/rotkey/releases/tag/v0.3.0).
The manifest records the tag object, the source commit and the digest of
the published OpenFHE CSV.

The SHA-256 fingerprint of the DER-encoded SubjectPublicKeyInfo is

```text
d224b2aaace24b79fca52967007f7a0e9f36024f38a35d39a3febfb26b47a9c7
```

Confirm the fingerprint through an independent trusted channel. Download
the public key, CSV, `SHA256SUMS` and `SHA256SUMS.sig` to the same directory.
Run these commands with OpenSSL 3.5 or later and GNU Coreutils.

```sh
set -eu
key=rotkey-mldsa65-public.pem
expected=d224b2aaace24b79fca52967007f7a0e9f36024f38a35d39a3febfb26b47a9c7
actual=$(openssl pkey -pubin -in "$key" -outform DER | sha256sum | cut -d' ' -f1)
test "$actual" = "$expected"
openssl pkeyutl -verify -rawin -pubin -inkey "$key" -in SHA256SUMS -sigfile SHA256SUMS.sig
sha256sum --check --strict SHA256SUMS
```

The [chart](../docs/assets/rotkey-v0.3.0-openfhe.png) illustrates the
measurements. The manifest covers the CSV only. GitHub generates the two
source archives separately.

Keep historical verification keys available. Use a dedicated key for
automated releases and publish its public half in this directory before
the first release that uses it.
