# Release signing keys

The [maintainer's ML-DSA-65 public key](rotkey-mldsa65-public.pem) is the
root of trust. It verifies the v0.3.0 manifest and the signature on the
[CI public key](rotkey-ci-mldsa65-public.pem). The CI key verifies the
signed manifests for automated releases.

The SHA-256 fingerprint of the DER-encoded SubjectPublicKeyInfo is

```text
d224b2aaace24b79fca52967007f7a0e9f36024f38a35d39a3febfb26b47a9c7
```

Confirm the root fingerprint through an independent trusted channel.
Use OpenSSL 3.5 or later and GNU Coreutils.

## Verify the CI key

Use the files from the commit linked in the release notes. Download the
root key, CI key and [detached signature](rotkey-ci-mldsa65-public.pem.sig)
as raw files. The signature covers the exact CI PEM bytes with LF line
endings. Its ML-DSA context identifies this repository and the key's role.

```sh
set -eu
root=rotkey-mldsa65-public.pem
ci=rotkey-ci-mldsa65-public.pem
expected=d224b2aaace24b79fca52967007f7a0e9f36024f38a35d39a3febfb26b47a9c7
actual=$(openssl pkey -pubin -in "$root" -outform DER | sha256sum | cut -d' ' -f1)
test "$actual" = "$expected"
openssl pkeyutl -verify -rawin -pubin -inkey "$root" \
  -pkeyopt context-string:newbraham/rotkey/release-signing/v1 \
  -in "$ci" -sigfile "$ci.sig"
```

After verification succeeds, [verify the release files](../docs/releases.md#verify-downloaded-files).
The root signature authorizes this key. It does not expire or revoke
previous keys. Use the key from the release commit for historical checks.

## Verify the v0.3.0 CSV

Download the [root public key](rotkey-mldsa65-public.pem) and the three
[archived measurement files](../docs/assets/v0.3.0/) into a separate
directory. The CSV and its signed manifest belong to v0.3.0. Keep them
separate from the v0.3.1 package manifest. Run these commands there.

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
