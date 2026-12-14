# purgeable — instructions for Claude Code

**Read `AGENTS.md` in this directory.** It is the full contract: command
sequence, JSON shapes, exit codes, and the rules you must not work around. This
file only covers installing from a downloaded copy.

## If the user asks you to install this

They have a folder or a zip, probably in `~/Downloads/purgeable`. Run:

```bash
bash "/full/path/to/purgeable/install.sh"
```

Notes:

- **Run it with `bash`.** Do not tell the user to double-click anything.
  Running it with `bash` avoids the macOS Gatekeeper warning entirely.
- **It needs no input.** The installer detects that it is non-interactive and
  proceeds. It installs a single self-contained file to `~/.local/bin/purgeable`
  and needs no network access and no packages.
- **It never needs a password.** There is nothing to install system-wide. If
  something asks for one, stop and tell the user.

### Confirming it worked

```bash
~/.local/bin/purgeable --version
~/.local/bin/purgeable doctor
```

Success looks like a version string, then a list of checks. A `[warn]` line is
fine and usually means the disk is low, which is why they installed this. A
`[FAIL]` line is not fine — report the full output and do not say it succeeded.

If `~/.local/bin` is not on their `PATH`, the installer says so and prints the
line to add. Relay that line rather than editing their shell profile yourself.

## After installing

Tell the user:

> Installed. Run `purgeable walkthrough` — it is seven guided steps and it
> explains each one before doing anything. Nothing is deleted without you
> saying yes, and the only irreversible step is the last.

## Then follow AGENTS.md

Specifically: never pass `--apply` without first showing the user the dry run,
never run `empty --confirm` unless they name it, and never reach around a
`"warrant": null` finding with `rm`.

## Uninstalling

```bash
bash "/full/path/to/purgeable/uninstall.sh"
```

That removes the binary. It leaves `~/.local/state/purgeable` in place, which
holds the ledger of what was deleted — tell the user where it is and let them
decide.
