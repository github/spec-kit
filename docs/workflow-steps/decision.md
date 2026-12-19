# Decision 0.9.0 release notes

These notes preserve package-specific guidance for Decision **0.9.0**, not a
second current-release listing. Consult the
[catalog-generated detail page](../community/workflow-steps/decision.md) for
current catalog metadata and source-review guidance.

Decision is maintained by [Markus Wondrak](https://github.com/markuswondrak).
Package author metadata is not a substitute for maintainer attribution:
the MIT-licensed manifest credits `spec-kit-decision-step contributors`.

Decision 0.9.0 declares runtime compatibility with Spec Kit `>=0.11.0`;
installing its
[versioned release archive](https://github.com/markuswondrak/spec-kit-decision-step/releases/download/v0.9.0/decision-0.9.0.zip)
with `--from` requires Spec Kit `>=1.1.0`. The catalog compatibility field is
advisory and is not enforced by the current step installer.

The package uses the host's PyYAML and `specify_cli` packages. Jev requires
`TYPESAFE_API_KEY` (or a configured `api_key_env`) and outbound HTTPS to the
configured backend endpoint; in-process Laya requires the optional
`laya[onnx]` package. The CLI does not install these dependencies.
See the
[version-pinned documentation](https://github.com/markuswondrak/spec-kit-decision-step/blob/v0.9.0/README.md)
for configuration, outputs, failure behavior, and side effects, and the
[changelog](https://github.com/markuswondrak/spec-kit-decision-step/blob/v0.9.0/CHANGELOG.md)
for release details.

Review the exact package source before installation and use. Maintainers check
catalog metadata and package shape, not executable Python. Per-file catalog
digests are not an archive checksum, and loading an installed step runs its
import-time Python with your privileges.

## See also

- [Community workflow step directory](../community/workflow-steps.md)
- [Step installation and checksum guidance](cli.md#step-management)
- [Step package validation and runtime](developing.md#custom-step-packages)
