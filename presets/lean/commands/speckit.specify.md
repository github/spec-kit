---
description: Create a specification and store it in spec.md.
---

## User Input

```text
$ARGUMENTS
```

## Outline

1. **Ask the user** for the feature directory path (e.g., `specs/my-feature`). Do not proceed until provided.

2. Create the directory and write `.specify/feature.json`:
   ```json
   { "feature_directory": "<feature_directory>" }
   ```

3. Create a specification from the user input and store it in `<feature_directory>/spec.md`.
   - Overview, functional requirements, user scenarios, success criteria
   - Every requirement must be testable
   - Make informed defaults for unspecified details
   - If the spec includes an `**Input**: User description:` line (for example, when you start from the `spec-template`), its quoted value must be the feature description exactly as the user typed it. Do not summarize or rephrase it, and never leave an unfilled argument placeholder there. If you are not including such a line, do not add one.
