# One-time Usage (uvx)

If you want to try Spec Kit without installing it permanently, use `uvx` to run it in an isolated environment. uv caches this disposable environment for reuse; it does not install a persistent `specify` command on your PATH.

> [!NOTE]
> All commands below require **[uv](https://docs.astral.sh/uv/)**. The GitHub examples additionally require **[Git](https://git-scm.com/downloads)** on `PATH`. If you see `command not found: uvx`, [install uv first](uv.md).

## Run Specify CLI

```bash
# Create a new project (latest from main)
uvx --from git+https://github.com/github/spec-kit.git specify init <PROJECT_NAME>

# Or target a specific release (replace vX.Y.Z with a tag from Releases;
# keep the leading v, e.g. v0.12.11 not 0.12.11)
uvx --from git+https://github.com/github/spec-kit.git@vX.Y.Z specify init <PROJECT_NAME>

# Initialize in the current directory
uvx --from git+https://github.com/github/spec-kit.git specify init . --integration copilot

# Or use the --here flag
uvx --from git+https://github.com/github/spec-kit.git specify init --here --integration copilot
```

To run from PyPI without Git, use:

```bash
uvx --from specify-cli specify init <PROJECT_NAME>
```

## When to use persistent installation instead

If you plan to use Spec Kit regularly, a persistent installation is recommended:

- Tool stays installed and available in PATH
- A persistent tool environment that is separate from uv's disposable cache
- Better tool management with `uv tool list`, `uv tool upgrade`, `uv tool uninstall`

See the main [Installation Guide](../installation.md) for persistent installation instructions.
