# Meta-Repository - TOOLS projects

This repository acts as a top-level synchronization wrapper (`Meta-Repository`) for self-developed `TOOLS` projects of fidy@andrianaivo.org.

---

## Directory Structure

```text
Meta-Repository/        # Remote: R2 (Sync-Monorepo)
├── .gitattributes      # Git attributes configuration
├── .gitignore          # Excludes **/.git-hidden, .repos.list, .repos.skip, etc.
├── repoctl.sh          # Atomic Git wrapper & multi-repo command runner
├── AGENTS.md           # Architecture & agent rules specification
├── README.md           # Project documentation
├── G1/                 # Remote: R1 (Independent sub-repository)
├── G2/                 # Remote: R1 (Independent sub-repository)
└── Gn/                 # Remote: R1 (Independent sub-repository)
```

---

## Usage: `repoctl.sh`

`repoctl.sh` provides two primary modes of operation:
1. **Atomic Git Wrapper (Root `R2` operations):** Temporarily renames nested `G*/.git` directories to `G*/.git-hidden` (with an `EXIT` trap guaranteeing atomic restoration), allowing root-level Git commands to track sub-repository files directly instead of treating them as Gitlinks (`160000`).
2. **Sub-Repository Command Runner (`R1` batch operations):** Executes custom or predefined commands across all discovered sub-repositories (`G1` .. `Gn`).

```text
[repoctl.sh] repoctl.sh [OPTIONS] <GIT-COMMAND> [GIT-ARGS]
[repoctl.sh] repoctl.sh [OPTIONS] <CUSTOM-COMMAND> [ARGS]
```

### Options

| Option | Description |
| :--- | :--- |
| `-f`, `--force` | Force update of the sub-repositories list (ignores `.repos.list` cache) |
| `-h`, `--help` | Print usage and help information |
| `-s`, `--silent` | Enable silent mode (suppresses repo headers and status messages) |
| `-v`, `--verbose` | Enable verbose output (prints repo filtering and execution summary) |

### Custom Commands (Sub-Repositories)

| Command | Description |
| :--- | :--- |
| `run <CMD> [ARGS]` | Execute `<CMD> [ARGS]` inside each existing sub-repository |
| `list-urls` | Print the `fetch` remote URLs of all sub-repositories |
| `update-all` | Run `git fetch -p && git checkout master && git pull` across all sub-repositories |

### Repository Caching & Filtering
- **`.repos.list`:** Caches discovered sub-repositories (`-mindepth 2 -maxdepth 2`). Automatically refreshes if missing, older than 8 hours (`480` minutes), or when `-f|--force` is passed.
- **`.repos.skip`:** Optional file containing an extended regex (`egrep`) pattern of sub-repository paths to skip during `run`, `list-urls`, or `update-all`.

---

## Standard Workflows (at Location `L1`)

### 1. Sync `R1` -> `R2`
1. Commit and push changes inside the affected sub-repositories (`./G1` .. `./Gn`) to `R1` (either directly inside each sub-repository or via `./repoctl.sh run <cmd>`):
   ```bash
   ./repoctl.sh run git status -s
   ```
2. From `Meta-Repository/` root, snapshot and push the workspace state to `R2`:
   ```bash
   ./repoctl.sh add -A
   ./repoctl.sh commit -m "sync: update sub-repositories"
   ./repoctl.sh push
   ```

### 2. Sync `R2` -> `R1`
1. Pull upstream changes from `R2` into `Meta-Repository/`:
   ```bash
   ./repoctl.sh pull
   ```
2. Inspect modified sub-repositories (`./G1` .. `./Gn`), then stage, commit, and push changes individually to `R1`:
   ```bash
   ./repoctl.sh run git status -s
   ```

---

## Critical Safety Rules

1. **Never run raw `git` commands in `Meta-Repository/` root** to stage, commit, pull, or clean files across sub-repositories. Always use `./repoctl.sh <git-command>` so nested `.git` directories are temporarily hidden (`.git-hidden`).
2. **Never execute `git clean -fdx` (or `./repoctl.sh clean -fdx`) in `Meta-Repository/` root.** Because `**/.git-hidden` is listed in `.gitignore`, `-x` would permanently destroy all nested `R1` Git histories while `.git` directories are hidden. Use `clean -fd` at most.
3. **Ensure `.gitignore` always contains `**/.git-hidden`** so nested `R1` metadata and credentials are never pushed to `R2`.
