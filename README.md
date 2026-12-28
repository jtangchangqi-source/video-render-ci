# video-render-ci

Generic video rendering CI, driven manually via `workflow_dispatch`.

- Input: an encrypted bundle (`*.tar.gz.enc`, openssl aes-256-cbc + pbkdf2)
  attached to a Release in this repository. The bundle contains a `run.sh`
  at its root that performs the full render and writes results to `outpkg/`.
- The decryption passphrase is stored only in the Actions secret
  `BUNDLE_PASSPHRASE`. No plaintext media, scripts, or data are kept in
  this repository.
- Output: the collected results are packed, encrypted the same way, and
  uploaded to the `video-render-out` Release as
  `video-render-out-<run_id>.tar.gz.enc`.
- Standard GitHub-hosted runners only (`ubuntu-latest`).
