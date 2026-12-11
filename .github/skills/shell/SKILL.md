---
name: shell
description: >-
  Use when editing Scenescape `.sh` scripts or Bash helpers: shebang
  `#!/usr/bin/env bash`, shellcheck, `set -euo pipefail`, quoting, and traps.
  Shell scripts only — not Makefile recipes or Python modules.
---

# Shell Scripting Standards for Scenescape

## Shebang

Use `#!/usr/bin/env bash` for portability:

```bash
#!/usr/bin/env bash
```

Not `#!/bin/bash` (less portable) or `#!/bin/sh` (POSIX only, limiting).

## Code Style

### Linting

- **Linter**: shellcheck with style warnings
- **Command**:
  ```bash
  make lint-shell         # Lint all .sh files
  ```

### Indentation

- Use **2 spaces** (never tabs)
- Consistent with project standards

### Line Length

- Target: 80-100 characters for readability
- Break long commands with `\` line continuation

```bash
if [[ condition ]]; then
  echo "Indented with 2 spaces"
  if [[ nested ]]; then
    echo "Nested indentation"
  fi
fi
```

## Best Practices

### Exit on Error

Use `set -e` to exit on any error:

```bash
#!/usr/bin/env bash
set -e  # Exit immediately if a command fails
set -o pipefail  # Fail if any command in pipeline fails

# Now any failing command will exit the script
command1
command2
command3
```

### Strict Mode

For critical scripts, use strict mode:

```bash
set -euo pipefail
# -e: exit on error
# -u: exit on undefined variable
# -o pipefail: fail on pipe errors
```

### Trap Errors

Clean up on exit or error:

```bash
cleanup() {
  echo "Cleaning up..."
  rm -f /tmp/tempfile
}

trap cleanup EXIT
trap 'echo "Error on line $LINENO"' ERR
```

## Detailed standards

Variables, conditionals, functions, loops, arrays, error handling, file/path/process patterns, Scenescape-specific examples, anti-patterns, testing, and portability live in the reference.

See [Shell standards (detail)](references/shell-standards.md).
