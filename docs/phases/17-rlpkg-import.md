# Phase 17: reading .rlpkg packages as untrusted input

## What was built
- `ranlab_controller/packages/archive.py`: `open_package()` checks every entry of a
  `.rlpkg` zip before anything is extracted. It returns a `PackageArchive` (sha256,
  file list) whose `read()` and `extract()` are the only ways to get at the content.
- `Limits`: package file 64 MiB, 2000 entries, 256 MiB uncompressed in total, 128 MiB
  per file, 1 MiB manifest, names up to 255 chars and 32 levels deep.
- 22 tests with crafted malicious zips, some made by patching raw zip bytes.

## Concepts
- **Zip structure.** Each file has a *local header* and data; at the end, a *central
  directory* lists every entry (name, sizes, CRC-32, flags, Unix mode). Readers trust
  the central directory, and everything in it is chosen by whoever made the zip.
- **Zip slip.** Extracting `../../.bashrc` or `/etc/cron.d/x` naively writes outside the
  target directory. Rejected:
  - absolute paths, including `C:/`;
  - `..` components;
  - backslashes (a Windows separator that can hide `..`);
  - empty or `.` components.

  `extract()` builds paths from the validated parts and checks again with
  `resolve().is_relative_to()` (defence in depth).
- **Symlinks and special files.** A symlink entry `ctx -> /`, followed by `ctx/etc/x`,
  writes through the link. The Unix file type sits in the top bits of `external_attr`.
  Symlinks, devices, FIFOs and sockets are refused.
- **Duplicates.** Two entries named `node.json`: one tool validates the first, another
  extracts the last. Refused.
- **Zip bombs.** A few KB can inflate to gigabytes. Declared sizes are checked against
  the limits *before* inflating. A *lying* header (declared 100 bytes) doesn't help an
  attacker either: `zipfile` stops at the declared size and the CRC-32 check fails;
  `_read_capped` counts real bytes as a second limit.
- **Encrypted entries** can't be inspected, so they are refused (flag bit 0).
- **Report everything.** All problems are collected and reported together, so a
  package author fixes them in one round.
- **Content addressing.** `sha256` of the zip identifies the package exactly (Phase 18
  stores and caches by it).

## Problems hit
- **Mode bits without a file type.** Python's `zipfile` (and other tools) store `0o600`
  with no type bits, which first counted as a "special file". File type 0 now means
  "unknown, treat as regular"; any *present* type other than regular or directory is
  refused.
- **NUL bytes in names.** `zipfile` cuts names at the first NUL when reading, so
  `node.json\0x` looked like `node.json`. The checks now use `orig_filename`, the name
  as stored. A test patches the bytes to build exactly this case.

## Debugging
- See what is in a package: `unzip -Z -l pkg.rlpkg` shows names, sizes and Unix modes
  (an `l` in the mode column means a symlink).
- `python -c "from ranlab_controller.packages import open_package; from pathlib import Path; print(open_package(Path('x.rlpkg')).files)"`
- "corrupt (Bad CRC-32 ...)": the data doesn't match the header (damaged download, or
  a crafted file).
- A package rejected for limits: the message names the limit; `Limits(...)` can be raised
  deliberately, never silently.
