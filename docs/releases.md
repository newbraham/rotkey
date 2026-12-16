# Publish a signed release

The [release workflow](../.github/workflows/release.yml) runs manually on
`main`. It accepts a new stable tag that matches the version in
`pyproject.toml`. The [v0.3.0 instructions](../keys/README.md) use a
different key and cover the published measurement CSV.

## Configure the release environment

1. Enable release immutability in the repository settings. Create the
   `release` environment, restrict it to `main` and require approval from
   `newbraham`. If the owner starts and approves the same run, allow
   self-review. Disable administrator bypass.
2. Generate a dedicated ML-DSA-65 key for CI and keep an encrypted backup.
   Commit only its public key as `keys/rotkey-ci-mldsa65-public.pem` before
   running the workflow. Keep the v0.3.0 private key out of CI.
3. Set the environment secret `MLDSA65_SIGNING_KEY_B64` to the single-line
   Base64 encoding of the CI private key in unencrypted PKCS#8 PEM format.
   Base64 is a transport encoding. Protect this value like the key itself.
4. Set the environment variable `MLDSA65_SPKI_SHA256` to the 64 lowercase
   hex digits from the following command. Publish this fingerprint through
   a trusted channel independent of the repository.

   ```sh
   openssl pkey -pubin -in keys/rotkey-ci-mldsa65-public.pem -outform DER | sha256sum
   ```

5. Set the environment secret `RELEASE_POLICY_TOKEN` to a fine-grained
   token limited to this repository with read-only administration access.
   GitHub requires it to [read the immutability setting](https://docs.github.com/en/rest/repos/repos#check-if-immutable-releases-are-enabled-for-a-repository).
   The job uses its short-lived GitHub Actions token for publication.

## Review and publish

1. Merge the version change. Start **Signed release** on `main` with a
   tag such as `v0.4.0`. Leave creation of the tag to the workflow.
2. Check the tested commit, review the hashes in the job summary and
   inspect the `release-distributions` artifact before approving the job.
3. Approve the deployment in GitHub Actions. The job verifies the public
   key at the tested commit, generates SLSA build provenance and verifies
   it against both packages. It signs only `SHA256SUMS` with ML-DSA-65.
   The manifest covers the wheel, the source distribution and the
   provenance bundle. Those three files, `SHA256SUMS` and `SHA256SUMS.sig`
   are the only uploaded assets.
4. Check the final release and its GitHub attestation. If the job fails,
   inspect the tag, draft and published releases before starting a new
   run. A verification failure after publication cannot undo publication.

## Verify downloaded files

Use the public key linked from the release notes. Check its fingerprint
against your trusted copy, then run these commands in the download
directory with OpenSSL 3.5 or newer and GNU Coreutils.

```sh
set -eu
openssl pkeyutl -verify -rawin -pubin -inkey rotkey-ci-mldsa65-public.pem \
  -in SHA256SUMS -sigfile SHA256SUMS.sig
sha256sum --check --strict SHA256SUMS
for file in rotkey-*.whl rotkey-*.tar.gz; do
  gh attestation verify "$file" --repo newbraham/rotkey \
    --bundle provenance.sigstore.json \
    --signer-workflow newbraham/rotkey/.github/workflows/release.yml
done
```
