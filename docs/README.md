# Documentation

This folder contains the documentation source files for Spec Kit, built using [DocFX](https://dotnet.github.io/docfx/).

## Building Locally

To build the documentation locally:

1. Install DocFX:

   ```bash
   dotnet tool install -g docfx
   ```

2. Generate the community extension, integration, preset, bundle, workflow, and workflow step directories from the local catalogs:

   ```bash
   python3 docs/generate_extensions.py --fetch-stars
   python3 docs/generate_integrations.py --fetch-stars
   python3 docs/generate_presets.py --fetch-stars
   python3 docs/generate_bundles.py --fetch-stars
   python3 docs/generate_workflows.py --fetch-stars
   python3 docs/generate_workflow_steps.py --fetch-stars
   ```

3. Build the documentation:

   ```bash
   cd docs
   docfx docfx.json --serve
   ```

4. Open your browser to `http://localhost:8080` to view the documentation.

Run the corresponding generator again after editing `extensions/catalog.community.json`, `integrations/catalog.community.json`, `presets/catalog.community.json`,
`bundles/catalog.community.json`, `workflows/catalog.community.json`, or
`workflows/step-catalog.community.json`. They create
the ignored `_generated/extension-directory.md`, `_generated/integration-directory.md`, `_generated/preset-directory.md`, `_generated/bundle-directory.md`,
`_generated/workflow-directory.md`, and `_generated/workflow-step-directory.md`
includes and `community/extensions/*.md`, `community/integrations/*.md`, `community/presets/*.md`, `community/bundles/*.md`,
`community/workflows/*.md`, and `community/workflow-steps/*.md` detail pages,
removing pages for deleted entries.
Do not edit these generated files. The directory uses only catalog metadata:
building it does not fetch or execute third-party extension, integration, preset, bundle, workflow, or
executable step-package content. Extension, integration, and step pages reuse the workflow directory's
stylesheet and build-time star lookup; only workflows have integration filters. With
`--fetch-stars`, it reads star counts from the GitHub API once per repository.
Set `GH_TOKEN` or `GITHUB_TOKEN` for authenticated API limits; the deployment
workflow uses its repository token. Counts reflect the last build,
and shared repositories have the same count. Failed lookups produce warnings
and show "Stars unavailable", never an invented zero. Omit `--fetch-stars`
for an offline build with unavailable counts. Search, tag, role/team (bundles),
category/effect (extensions), declared integration (workflows), and sort controls enhance complete static listings, which remain readable
without JavaScript.
An empty integration catalog shows contribution and built-in integration links
instead of search/filter controls; adding the first entry generates the listing
and detail page automatically.

## Structure

The table of contents groups project background and shared CLI reference under
**Overview**. **Getting Started** pairs each process walkthrough with its command
reference. **How to** covers project practices, authentication, and local
development of Spec Kit itself. Integrations, extensions, presets, workflows,
workflow steps, bundles, and community resources retain their own sections.

Overview's supporting pages live under `overview/`, while `index.md` remains
the site homepage. Process command references and authentication remain under
`reference/`, and the local development guide lives under `how-to/`.

- `docfx.json` - DocFX configuration file
- `index.md` - Main documentation homepage
- `overview/history.md` - Project history and stewardship
- `toc.yml` - Table of contents configuration
- `overview/core.md` - Core CLI commands and shared project configuration
- `env-vars.md` - Environment variables for Specify and its helpers
- `overview/mcp.md` - Experimental local stdio MCP server
- `overview/artifacts.md` - Artifact inventory and composition reference
- `reference/authentication.md` - Authentication configuration guide and reference
- `how-to/local-development.md` - Developing and checking Spec Kit locally
- `installation.md` - Installation guide
- `quickstart.md` - Spec-Driven Development walkthrough
- `cheat-sheet.md` - Printable Spec Kit quick reference
- `guides/agentic-sdlc.md` - How Spec Kit applies agentic and conventional SDLC practices to itself
- `guides/bugfix.md` - Bug-fixing walkthrough
- `guides/assessment.md` - Idea assessment walkthrough
- `how-to/index.md` - How-to guide directory
- `how-to/sdd.md` - Understanding Spec-Driven Development
- `how-to/existing-projects.md` - Adopting Spec Kit in an existing project
- `how-to/monorepo.md` - Working in a monorepo
- `how-to/contract-driven-development.md` - Defining and evolving component contracts
- `how-to/complex-features.md` - Implementing complex features in bounded runs
- `how-to/spec-of-specs.md` - Breaking large features into smaller specifications
- `how-to/persisting-specs.md` - Persisting specifications after delivery
- `how-to/evolving-specs.md` - Evolving specifications for subsequent changes
- `how-to/customization.md` - Adapting Spec Kit to your process
- `overview/catalogs.md` - Catalog discovery, trust, private sources, and precedence
- `extensions/overview.md` - Extension user guide
- `extensions/cli.md` - Extension management CLI reference
- `extensions/catalogs.md` - Extension catalog configuration, trust, and release schema
- `extensions/developing.md` - Extension authoring guide
- `extensions/api.md` - Extension manifest, API, hook, and runtime event contracts
- `extensions/publishing.md` - Extension publishing and catalog submission guide
- `presets/overview.md` - Preset user guide
- `presets/cli.md` - Preset management CLI reference
- `presets/developing.md` - Preset authoring and local testing guide
- `presets/api.md` - Manifest, composition, and lifecycle reference
- `presets/catalogs.md` - Preset catalog configuration, schemas, and trust
- `presets/publishing.md` - Preset publishing and catalog submission guide
- `workflows/overview.md` - Workflow user guide and run/review/resume walkthrough
- `workflows/cli.md` - Workflow, overlay, and workflow catalog CLI reference
- `workflows/developing.md` - Workflow authoring guide
- `workflows/api.md` - YAML, execution, and persisted-state contracts
- `workflows/expressions.md` - Expression language, runtime context, and shell safety
- `workflows/overlays.md` - Workflow composition through overlays and slots
- `workflows/catalogs.md` - Workflow catalogs, releases, and trust
- `workflows/publishing.md` - Workflow publishing and catalog submission guide
- `workflow-steps/overview.md` - Built-in and custom workflow step overview
- `workflow-steps/cli.md` - Custom step and step catalog management CLI
- `workflow-steps/developing.md` - Step package authoring and validation
- `workflow-steps/api.md` - Python extension API, registry, and loader contracts
- `workflow-steps/types.md` - Built-in step configuration and outputs
- `workflow-steps/catalogs.md` - Step catalogs, releases, and trust
- `workflow-steps/publishing.md` - Step release and submission guidance
- `bundles/overview.md` - Bundle user guide and first-party setups
- `bundles/cli.md` - Bundle management CLI reference
- `bundles/developing.md` - Bundle authoring and installation testing guide
- `bundles/api.md` - Manifest, reference expansion, and installed-record contracts
- `bundles/catalogs.md` - Bundle catalogs, policies, and release history
- `bundles/publishing.md` - Bundle publishing and catalog submission guide
- `community/extensions.md` - Catalog-generated community extension directory
- `community/integrations.md` - Catalog-generated community integration directory
- `community/workflows.md` - Community workflow listing and contribution
- `community/workflow-steps.md` - Catalog-generated community step directory
- `workflow-steps/decision.md` - Version-specific Decision 0.9.0 dependency notes
- `integrations/index.md` - Integration directory and shared setup guidance
- `integrations/cli.md` - Shared integration management CLI reference
- `integrations/api.md` - Public Python adapter and file ownership contracts
- `integrations/<key>.md` - Agent-specific setup, invocation, options, and limitations
- `integrations/catalog.md` - Catalog schema and external adapter metadata
- `integrations/contributing.md` - Integration and catalog contribution guide
- `reference/agentic-*.md` - Detailed process command references
- `_site/` - Generated documentation output (ignored by git)

## Deployment

Documentation, community extension, integration, preset, bundle, workflow, or workflow step catalog, and docs workflow changes on the
upstream `main` branch trigger the normal GitHub Pages deployment. Each build
generates the extension, integration, preset, bundle, workflow, and workflow step directories and detail pages and refreshes repository star
counts before running DocFX. A weekly run on Mondays at 04:17 UTC refreshes
the site and its build-time star counts, using the same path as manual runs.
It does not write star counts back to the catalogs.
The workflow is defined in `.github/workflows/docs.yml` and
runs only in the upstream repository.
