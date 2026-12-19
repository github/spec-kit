# Community Bundles

> [!NOTE]
> Community bundles are independently created and maintained by their respective authors. Maintainers only verify that submission metadata is complete and correctly formatted — they do **not review, audit, endorse, or support the bundle code or the components it installs**. Review bundle manifests, component catalogs, and source repositories before installation and use at your own discretion.

Bundles compose existing Spec Kit components — extensions, presets, workflows, and steps — into a single role or team stack. They are useful when a user should be able to install a tested set of components together instead of following several separate install commands.

Accepted community bundle entries are published in [`bundles/catalog.community.json`](https://github.com/github/spec-kit/blob/main/bundles/catalog.community.json) and listed below. The built-in community source is discovery-only: `specify bundle search` and `specify bundle info` can inspect entries, but installing by ID requires explicitly adding a vetted, install-allowed catalog. Explicit catalogs use a higher default precedence than the built-in community source. To submit a bundle for metadata validation, follow the [publishing guide](../bundles/publishing.md) and file a [Bundle Submission](https://github.com/github/spec-kit/issues/new?template=bundle_submission.yml) issue.

[!INCLUDE [Community bundle directory](../_generated/bundle-directory.md)]

## See also

- [Bundle overview](../bundles/overview.md)
- [Installing and inspecting bundles](../bundles/cli.md)
- [Catalog policies and component-source vetting](../bundles/catalogs.md)
- [Developing bundles](../bundles/developing.md)
- [Publishing, updating, and submission review scope](../bundles/publishing.md)
