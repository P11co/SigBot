# sigbot public repository — agent instructions

Keep this repository publishable at all times.

- Never add real secrets or runtime state: `.env`, `config.yaml`, `data/`, `memory/`, `signal-data/`,
  databases, logs, or signal-cli state.
- User-facing documentation and examples must use invented names, groups, phone numbers and keys.
- Do not weaken `.gitignore` or privacy checks to make a commit pass.
- Before committing, inspect `git status --short --ignored` for accidental runtime files.
