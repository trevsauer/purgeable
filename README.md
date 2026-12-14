# purgeable

Reclaim disk space on macOS, but only with proof.

Every candidate this tool proposes carries a **warrant**: the name of a check
that passed, plus the evidence that check produced. A finding without a warrant
is a report, not a candidate, and there is no flag that overrides that.

```
$ purgeable prove ~/vinyl-gift/04-masters ~/vinyl-gift/04-masters-concept1-BACKUP
A != B by shared file content differs
no warrant -- this comparison does not authorize a deletion
  content_mismatches = ['A2 Salt & Pepper (Record Edit).wav', 'SEQUENCE SHEET.txt']
  files_a = 9 / files_b = 9 / shared = 4
  only_in_a = ['A1 Sultans of Swing (full).wav', 'A3 Teardrops (full).wav', ...]
  only_in_b = ['A1 Teardrops (full).wav', 'A3 Let Me Love You (Record Edit).wav', ...]
```

Those two folders were **exactly the same size**, and one of them was named
`BACKUP`. They hold different tracks in a different running order.

## Why this exists

A 926 GB volume reached 151 MB free — full enough that tools started failing
because they could not create a scratch directory. Recovering 45 GB took one
evening. Deciding what was *safe to delete* took the whole evening, and the
deciding evidence was never the file size:

| Candidate | Looked like | Actually was |
|---|---|---|
| `04-masters-concept1-BACKUP` | a 782 MB backup of a 782 MB folder | a different tracklist and running order |
| a 1.2 GB sample-pack `.zip` | an incomplete extraction, 1201 vs 1137 | complete — the count included directories |
| an image `.zip` | 5 files missing | complete — the folder nests one level deeper |
| `uv cache clean` | "Removed 12.4GiB" | 3 GB; the rest was hardlinked into 20 venvs |
| `du -sh $HOME` | the whole problem | missed 260 GB in `/Library` and `/Applications` |
| 3 `com.apple.os.update-*` snapshots | GBs of leftovers | one is the booted root; all `Purgeable: No` |

Existing tools sit at two extremes. Visualizers draw a treemap and leave every
judgment to you. Cleaners blast caches and ask you to trust them. Neither
proves a claim before acting, and neither finds what actually filled that disk:
**version sprawl**.

## Version sprawl is the thing nobody finds

```
62 files   hesback-v8 .. hesback-v30            16 GB
27 folders stems_NP-FRESH-128-v1 .. v7, ...     24 GB
```

No single item looks like a problem. A treemap shows 27 similar boxes and
leaves you to notice. A cache cleaner never looks at them at all. On the
machine this came from, version families were roughly **40 of the 45 GB**.

## Install

Pick either one. Both give you the same `purgeable` command.

```sh
# Homebrew
brew install trevsauer/tap/purgeable

# no package manager at all
curl -fsSL https://raw.githubusercontent.com/trevsauer/purgeable/main/install.sh | bash
```

Or download the tarball from the
[latest release](https://github.com/trevsauer/purgeable/releases/latest),
unpack it, and run `bash purgeable-0.1.0/install.sh`. You can also hand the
unpacked folder to Claude Code: *"Install the tool in `~/Downloads/purgeable`"*.
The bundled `CLAUDE.md` tells it how.

There is no `pipx install purgeable` yet — see Honest limits.

Requires macOS and the python that already ships with it (3.9+). **No
third-party dependencies**, in the tool or in its test suite. That is a design
constraint, not an accident: the tool has to run on a machine too full to
install anything, because that is when you need it.

## Use

```sh
purgeable scan                      # rank what is on the volume
purgeable scan --save               # ...and record a survey
purgeable scan --since auto         # what grew since the last survey
purgeable safe                      # regenerable caches only
purgeable suspects --plan out.json  # everything the finders can see
purgeable prove PATH_A PATH_B       # compare two paths, print the verdict
purgeable apply out.json            # dry run
purgeable apply out.json --apply    # act on it
purgeable ledger                    # what was deleted, what actually came back
purgeable empty --confirm           # reclaim the staged bytes
```

**Dry run is the default everywhere.** `--apply` is required to touch anything.

## The rules it will not break

**No warrant, no action.** If the finders could not prove a path was safe, no
flag makes it safe. The skip message says so, so you are not left hunting for
an option that does not exist.

**Four verdicts, never three.** `A == B`, `A ⊂ B`, `B ⊂ A`, `A != B`. The
fourth is what keeps it safe, and the subset verdict names *only* the subset
side. A folder once recorded as "a duplicate" was a strict superset holding
original work; a comparator that only answers "same or different" gets that
wrong in the direction that destroys data.

**A comparison that never read bytes authorizes nothing.** Verdicts record
their strength — full hash, stored checksum, or names-and-sizes-only. A
size-only verdict returns no warrant even when it reads `A == B`. `tar` stores
no content checksum, so a tar comparison can never authorize a deletion.

**Measured, not claimed.** Every reclaim prints the `df` delta beside the
estimate, and explains the gap when they disagree. A sparse file shows its
claimed size next to its real block count. Hardlinked content warns that
deleting it alone frees less.

**A Trash move frees nothing.** Moving a folder into `~/.Trash` on the same
volume is a rename. The tool reports `0 bytes freed` and tells you to run
`purgeable empty --confirm`. It will not claim a win it did not deliver.

**Stored verdicts expire.** Every warrant is re-checked at apply time, and a
plan older than an hour refuses to run without a full re-proof. Deleting
Docker's VM data was correct in August and destructive in November — on
measured evidence both times. Nothing about the recorded verdict changed; the
disk did.

**Some things are refused outright**, with a printed reason: Docker named
volumes, snapshots that are not both on the data volume and purgeable,
anything inside a git repo with uncommitted changes *or no upstream at all*,
`~/Library/Messages`, Mail, Keychains, Photos libraries, and anything in your
own `~/.config/purgeable/never` list.

## Honest limits

- **Not on PyPI yet.** `pipx install purgeable` does not work as of 0.1.0.
  Use Homebrew or the installer above. This line stays here until the upload
  is done and a `pipx install` has actually been run against it.
- **macOS only.** Several guards are APFS-specific.
- **`dupes` is not a whole-volume deduplicator.** Candidates come from related
  names or identical measured sizes, then get proved. A subset whose name
  resembles nothing and whose size differs is not found. Hashing every file on
  a 926 GB disk to catch it costs hours and surfaces mostly noise.
- **`mtime` records when a cache was written, not when it was last read.** A
  model loaded daily but downloaded in April looks cold. Every cache finding
  carries that caveat.
- **Snapshot deletion is reported, never performed.** The tool tells you which
  snapshots are reclaimable and refuses to touch any of them itself.
- **No daemon.** Growth attribution works by diffing two saved surveys when you
  run it.

## Development

```sh
git clone https://github.com/trevsauer/purgeable && cd purgeable
PYTHONPATH=src:tests /usr/bin/python3 -m unittest discover -s tests -t tests
```

The suite uses stdlib `unittest`, so it runs on a bare interpreter with nothing
installed. CI runs it on the macOS system python 3.9 and on current Homebrew
python, because a 3.10+ syntax slip should fail the build and not a user's
first run.

Every trap in the table above is a named regression test, and each one asserts
the guard **fires** on known-bad input rather than only that a clean case
passes. A guard that never fires and a guard that cannot fire look identical
from the outside.

## Licence

Apache-2.0.
