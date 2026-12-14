# Instructions for AI tools driving purgeable

This file is for any coding agent or assistant — Claude Code, Cursor, Codex,
Copilot, Aider, Gemini CLI, Devin, a plain script. If you are a human, read
`README.md` instead.

`purgeable` reclaims disk space on macOS. It will not delete anything it cannot
prove is safe, and you cannot override that.

## Install it

```sh
brew install trevsauer/tap/purgeable   # or: pipx install purgeable
purgeable doctor --json                # confirm it works before anything else
```

If `doctor` reports `"usable": false`, stop and report the failing checks to the
user. Do not proceed.

## The one rule you must not work around

**A finding with `"warrant": null` cannot be deleted.** There is no flag, no
environment variable and no config file that changes this. If you find yourself
looking for one, the answer is to produce the proof instead — usually with
`purgeable prove A B`.

Do not try to delete those paths with `rm` either. The user asked for a tool
that proves things; reaching around it with a shell command is the failure mode
this whole project exists to prevent.

## Recommended sequence

Run these in order. Every step is read-only until step 5.

```sh
purgeable doctor   --json                     # 1. is the machine ready
purgeable scan     --json --save              # 2. where is the space
purgeable safe     --json                     # 3. caches, dry run
purgeable suspects --json --plan /tmp/p.json  # 4. everything, dry run
purgeable apply /tmp/p.json --json            # 5. dry run of the plan
purgeable apply /tmp/p.json --json --apply    # 6. move to Trash (reversible)
purgeable empty --confirm --json              # 7. reclaim (NOT reversible)
```

**Show the user the step 5 output and get their agreement before step 6.** Step
6 is reversible from the Trash, so it is the right place to pause. Step 7 is
not reversible at all — never run it without an explicit instruction naming it.

## Output contract

- `--json` puts a single JSON object on **stdout** and nothing else.
- Progress goes to **stderr**. Use `--quiet` to silence it.
- Exit codes: `0` ok, `1` error, `2` refused on safety grounds, `130`
  interrupted. A `2` is the tool working correctly, not a bug — read the stderr
  message and relay it.

### Finding shape

Every finding in `safe`, `suspects` and a plan file looks like this:

```json
{
  "path": "/Users/you/mixes/hesback-v8.wav",
  "tier": "REVIEW",
  "warrant": "superseded_version",
  "evidence": { "family_size": 8, "superseded_by": ["hesback-v30.wav"] },
  "real_bytes": 641000000,
  "apparent_bytes": 641000000,
  "rebuild_cost": "re-render from the project, if the project still exists",
  "finder": "sprawl",
  "refusal": null
}
```

| Field | Meaning |
|---|---|
| `warrant` | the check that authorized deletion. `null` means report only. |
| `evidence` | the measurements that check produced. Show these to the user. |
| `tier` | `SAFE` regenerates itself · `REVIEW` is the user's data · `NEVER` refused |
| `refusal` | why it was refused, when `tier` is `NEVER` |
| `real_bytes` | an **upper bound**. Never present it as the reclaim. |
| `rebuild_cost` | what recovering it costs. Always relay this. |

### Warrants you will see

`regenerable_cache` · `superseded_version` · `proven_identical` ·
`proven_subset` · `installer_whose_product_is_installed` ·
`purgeable_data_snapshot`

### Verdicts from `prove`

`A == B` · `A subset B` · `B subset A` · `A != B`, plus a `strength` of
`content`, `checksum` or `size_only`. **A `size_only` comparison never produces
a warrant**, even when the verdict reads `A == B`, because `tar` and friends
store no content checksum and equal size is not equal content.

## How to report results to a human

Do these four things:

1. **Quote `real_bytes` as an upper bound, never as the reclaim.** After an
   apply, quote `measured_freed_bytes`, which comes from `df`.
2. **After `--apply` without `--purge`, say that 0 bytes were freed.** A Trash
   move is a rename. `staged_bytes` is what is waiting; the space returns only
   at step 7.
3. **Relay `rebuild_cost`.** "Free" is not free if recovery means a 3 GB
   download.
4. **List the refusals.** `tier: NEVER` entries carry a reason worth reading.
   Something being refused is the tool working.

## Things that will trip you up

- **`real_bytes` ≠ what you get back.** Hardlinked content stays alive while
  another path references it. One cache tool reported 12.4 GiB removed while
  `df` moved 3 GB.
- **A plan older than an hour is refused** (exit `2`). Re-run `suspects`, or
  pass `--revalidate` to re-prove every warrant from the bytes. Do not treat
  this as an error to retry around — a stored verdict genuinely expires.
- **`--roots` narrows everything, including the cache finder.** The default
  spans `/Library`, `/Applications`, `~`, `/Users/Shared`, `/opt` and
  `/usr/local`. Do not narrow it to `~` to save time; that is the exact mistake
  that missed 260 GB three times running.
- **A full scan takes minutes.** Allow a generous timeout, 10 minutes or more.
  Silence is not a hang; watch stderr.
- **`purgeable walkthrough` detects that it is not interactive** and prints the
  command for each step instead of prompting. You can run it to produce a
  runbook for the user, and it will not touch anything.

## Narrowing a plan

```sh
purgeable apply /tmp/p.json --json --finder sprawl      # one finder
purgeable apply /tmp/p.json --json --tier SAFE          # one tier
purgeable apply /tmp/p.json --json --path ~/mixes       # one subtree
```

Filtering never promotes a report into an authorization. A `null` warrant stays
unusable through every combination of flags.

## Undoing things

Up to step 6 everything is in `~/.Trash` and the user can restore it in Finder.
`purgeable ledger --json` lists every action with the warrant that authorized
it and the measured reclaim. After step 7 nothing can be recovered by this tool.
