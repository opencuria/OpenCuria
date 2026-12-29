# Release keys

The public keys (`*.pem`, Ed25519) that installations accept releases from. Every
release carries this directory; an installation checks the next release with the keys
of the version it runs, and a signature by any of them is valid.

While there is no key here, CI publishes no release: it pushes and tags the images and
says so in its run. The installer then works from the branch.

## Create the keys (once)

On a trusted computer with openssl 3 and `gh`, logged in as an admin of the repository,
in a clone of it. A fine-grained token needs write access to "Administration" for step 1
and to "Environments" for step 2; step 1 can also be done in the settings on GitHub.

1. The environment that holds the signing key, which only `main` and `dev` may use, and
   immutable releases: nobody can change the files or move the tag of a published one.
   This applies only to releases published afterwards.

   ```bash
   gh api --method PUT 'repos/{owner}/{repo}/environments/release' --input - <<'EOF'
   {"deployment_branch_policy": {"protected_branches": false, "custom_branch_policies": true}}
   EOF
   for branch in main dev; do
     gh api --method POST 'repos/{owner}/{repo}/environments/release/deployment-branch-policies' \
       -f name="${branch}"
   done
   gh api --method PUT 'repos/{owner}/{repo}/immutable-releases'
   ```

2. The keys, and the active one as a secret of that environment. A secret of this name
   for the whole repository would undo step 1.

   ```bash
   cd scripts
   python3 -m release create-key --name active --private-key ~/opencuria-active.key
   python3 -m release create-key --name reserve --private-key ~/opencuria-reserve.key
   gh secret set RELEASE_SIGNING_KEY --env release < ~/opencuria-active.key
   ```

3. Commit `release-keys/active.pem` and `release-keys/reserve.pem`, after the secret is
   set: with keys but without the secret, CI fails on `main` and `dev`.
4. Keep both private keys offline (password manager or an encrypted medium) and delete
   the files. Neither is ever committed, and nobody but CI needs the active one.

The next run of CI on `dev` or `main` publishes the first release. An installation
without a key takes them over with its next update. From then on it refuses everything
unsigned. Whoever may push to `main` or `dev` can release.

## Replace a key

Installations trust only the keys of the version they run, so a new key signs nothing
before a release that contains it is out on `dev` and on `main`; CI refuses a release
that installations of the one before could not verify. An older installation then passes
through the release with the new key on its own.

1. The active key is lost or leaked: put the reserve key in its place
   (`gh secret set RELEASE_SIGNING_KEY --env release < ~/opencuria-reserve.key`). Every
   installation accepts it already.
2. Create a new pair with another name, commit its public key and delete the one of the
   old key. The release that contains this is signed with the reserve key; the new one
   is the reserve from now on.
3. A leaked key stays valid for installations that were not updated yet: withdraw no
   release because of it, but publish the next one soon.

CI warns when older installations can no longer get to the newest release, for example
because the release with their next key was withdrawn. The warning names their version:
sign the next release with a key that version contains.
