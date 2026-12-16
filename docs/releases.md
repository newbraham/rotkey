# Verify signed releases

The maintainer's ML-DSA-65 root key authenticates the public key used by
continuous integration (CI). The CI key verifies the signature on
`SHA256SUMS`, which lists the hashes of the wheel and source distribution.

For the [v0.3.0 measurements](https://github.com/newbraham/rotkey/tree/de76e09d2ae20160ceba22358096ffd0c69f4be3/docs/assets/v0.3.0),
[verify the CSV with the root key](../keys/README.md#verify-the-v030-csv).
The steps below apply to signed Python packages.

## Verify downloaded files

Use OpenSSL 3.5 or later, GNU Coreutils and the GitHub CLI with
`gh attestation verify`. Authenticate the CLI with GitHub.

1. Open the [release notes](https://github.com/newbraham/rotkey/releases)
   for the version you want. Download the wheel, the source distribution,
   `SHA256SUMS` and `SHA256SUMS.sig` into an empty directory.
2. Confirm the root fingerprint through an independent trusted channel.
   [Verify the CI key](../keys/README.md#verify-the-ci-key) from the commit
   linked in those release notes. Keep the verified CI public key in the
   same directory as the downloads.
3. In that directory, set `version` to the package version without the
   `v` prefix. Run the checks below.

```sh
set -eu
version=0.3.1
openssl pkeyutl -verify -rawin -pubin -inkey rotkey-ci-mldsa65-public.pem \
  -in SHA256SUMS -sigfile SHA256SUMS.sig
grep -Fx "# newbraham/rotkey v$version" SHA256SUMS
sha256sum --check --strict SHA256SUMS
commit=$(sed -n 's/^# Commit //p' SHA256SUMS)
test -n "$commit"
for file in "rotkey-$version-py3-none-any.whl" "rotkey-$version.tar.gz"; do
  gh attestation verify "$file" --repo newbraham/rotkey \
    --source-digest "$commit" \
    --signer-workflow newbraham/rotkey/.github/workflows/release.yml
done
```

Expect a valid signature, the requested tag, an `OK` for each package
and a verified build attestation for each file. If any check fails, stop
before installing. [Report suspected tampering privately](../SECURITY.md).

## Verify an older release

The CI key can change between releases. Use the public key and its root
signature from the release commit. A new key does not invalidate earlier
root signatures. Check the project's [security advisories](https://github.com/newbraham/rotkey/security/advisories)
for any warnings about the version you downloaded.
