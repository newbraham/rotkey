# Publish rotkey v0.3.1

The [release workflow](../.github/workflows/release.yml) runs manually on
`release-0.3.1`. It accepts only `v0.3.1`. This branch starts at the
[v0.3.0 source commit](https://github.com/newbraham/rotkey/tree/6b1bf81d611146a77500137facf3aca5a4b1064d).
The maintainer's root key authenticates the CI key.
The [v0.3.0 CSV](../keys/README.md#verify-the-v030-csv) uses the root key directly.

## Configure the release environment

1. Check that release immutability is enabled. Protect the reviewed
   `release-0.3.1` branch against changes before granting it access to
   the `release` environment. Add only this exact branch for the release
   run. Retain the existing rule for `main`.
2. [Verify the CI public key](../keys/README.md#verify-the-ci-key) against
   the trusted root. Keep the root private key and both backup passphrases
   out of GitHub. Reuse the same CI key across releases.
3. Set the environment secret `MLDSA65_SIGNING_KEY_B64` to the single-line
   Base64 encoding of the CI private key in unencrypted PKCS#8 PEM format.
   Base64 is a transport encoding. Protect this value like the key itself.
4. Pin both SHA-256 fingerprints in the `release` environment. Set
   `MLDSA65_ROOT_SPKI_SHA256` to the trusted root fingerprint and
   `MLDSA65_SPKI_SHA256` to the active CI fingerprint. Use the 64 lowercase
   hex digits from each command. Compare them with your trusted copies.

   ```sh
   openssl pkey -pubin -in keys/rotkey-mldsa65-public.pem -outform DER | sha256sum
   openssl pkey -pubin -in keys/rotkey-ci-mldsa65-public.pem -outform DER | sha256sum
   ```

5. Set the environment secret `RELEASE_POLICY_TOKEN` to a fine-grained
   token limited to this repository with read-only administration access.
   GitHub requires it to [read the immutability setting](https://docs.github.com/en/rest/repos/repos#check-if-immutable-releases-are-enabled-for-a-repository).
   The job uses its short-lived GitHub Actions token for publication.

## Publish a release

**Run workflow** authorizes publication. Only the owner account
`newbraham` (GitHub ID `104848062`) can start a release from this workflow.

1. Confirm that `rotkey/` matches v0.3.0 using `git diff --exit-code v0.3.0 HEAD -- rotkey/`.
2. Open **Actions** and select **Signed release**. Choose `release-0.3.1`
   and enter `v0.3.1`. Leave tag creation to the workflow.
3. Select **Run workflow**. After tests pass, the workflow builds both
   packages. It checks both fingerprints and the root signature on the
   CI key at the tested commit. After it verifies SLSA provenance, it signs
   `SHA256SUMS` with the CI key and checks each file before publication.
4. Check the immutable release. Its four assets are the wheel, the source
   distribution, `SHA256SUMS`, and `SHA256SUMS.sig`. The release notes
   link to the build attestation on GitHub.

Remove the temporary environment rule for `release-0.3.1` when the run
ends, including on failure. Confirm that only `main` retains access.
If a run fails, check for an existing tag, draft, or published release.
Start a fresh run only after you resolve the failure. Re-running a job
cannot publish a release. A failed check after publication leaves the
immutable release in place.

## Verify downloaded files

First [verify the CI key](../keys/README.md#verify-the-ci-key) for the
release commit. In the same directory, place the wheel, source distribution,
`SHA256SUMS`, and `SHA256SUMS.sig`. Verify the manifest, then the packages
and their build attestations.

```sh
set -eu
openssl pkeyutl -verify -rawin -pubin -inkey rotkey-ci-mldsa65-public.pem \
  -in SHA256SUMS -sigfile SHA256SUMS.sig
sha256sum --check --strict SHA256SUMS
for file in rotkey-*.whl rotkey-*.tar.gz; do
  gh attestation verify "$file" --repo newbraham/rotkey \
    --signer-workflow newbraham/rotkey/.github/workflows/release.yml
done
```

## Rotate the CI key

Pause publication. If the old key leaked, remove the CI signing secret
and warn users about affected releases. Generate a new ML-DSA-65 key and
back it up separately. On a trusted machine, sign the new public PEM with
the root private key using the context in the [verification instructions](../keys/README.md#verify-the-ci-key).

Replace the CI public key and its detached signature together. Verify the
signature and merge the change. Update the CI secret and the active CI
fingerprint before publishing. Keep the root fingerprint unchanged.
The active fingerprint prevents the workflow from accepting a retired key
that still has a valid root signature.
