# Security

## Report a security issue privately

Use [Report a vulnerability](https://github.com/opencuria/OpenCuria/security/advisories/new)
to reach the maintainers. If the form is unavailable, open a public issue asking
the maintainers to enable private reporting. Leave all details out of that issue.

In the private report, include the release or commit, operating system, affected
component, expected behaviour and impact. Remove credentials, account identifiers,
private workspace data and tokens from logs and screenshots. Use only systems and
data you control. Please coordinate disclosure with the maintainers.

## Releases

Use the latest signed stable release for deployments. Builds with a `-dev.` suffix
are previews. Until a stable release is available, treat the software as a preview.
Check for withdrawn versions before installing an update.

A fix should include a regression test covering the affected boundary. Verify
the released files, container digests and update path, and identify affected and
fixed versions when publishing an advisory.
