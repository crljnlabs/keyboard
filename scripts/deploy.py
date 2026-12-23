#!/usr/bin/env python3
"""Publish an existing build as a GitHub release.

Deploying never compiles. It takes a build made with `build.py --release`, so
the bytes that were tried on a keypad are the bytes that get published. It runs
here, with the `gh` program - no GitHub Actions.

A release holds one file for each board, named so that anydeck finds it:

    <device>_<board>_rev<revision>.bin      crljn-keypad_s3-supermini_rev1.0.0.bin

and LICENSES.txt, the licenses of everything in the firmware. The names come
from what the firmware says about itself, the text from CHANGELOG.md.

Usage:
    python3 scripts/deploy.py                       # the newest release build
    python3 scripts/deploy.py -b 20261223-140000    # this one
    python3 scripts/deploy.py --check               # everything but publishing
    python3 scripts/deploy.py --draft               # only you see it on GitHub
"""

from __future__ import annotations

import argparse
import re
import shutil
import struct
import subprocess
from pathlib import Path

import _common as common

# The e-paper driver, under the GPL 3: it would put the whole firmware under
# it. The keypad has no e-paper, so it must not be in there (licenses/README.md).
NOT_IN_HERE = b"GxEPD2"


def select_build(override: str | None) -> str:
    """The build named, else the newest one that has a release's version."""
    builds = common.list_builds()
    if override:
        if override not in builds:
            common.fail(f"Unknown build: {override}")
        return override
    wanted = common.next_release()
    for build_id in reversed(builds):
        if common.read_manifest(common.BUILD_DIR / build_id).get("version") == wanted:
            return build_id
    common.fail(f"There is no build of {wanted} yet. Make one with: python3 scripts/build.py --release")
    raise AssertionError("unreachable")


def changes(version: str) -> str:
    """What CHANGELOG.md says about this version - the release's text, which
    anydeck shows under "What's new"."""
    path = common.PROJECT_DIR / "CHANGELOG.md"
    text = path.read_text() if path.exists() else ""
    found = re.search(rf"^## {re.escape(version)}\b[^\n]*\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    if found is None or not found.group(1).strip():
        common.fail(f"CHANGELOG.md says nothing about {version}. Add a section '## {version}'.")
        raise AssertionError("unreachable")
    return found.group(1).strip()


def symbols(elf: bytes) -> set[bytes]:
    """The names of the functions and data linked into the firmware, from the
    ELF's symbol table.

    Not a search through the whole file: its debug information, and the
    table's own file entries, also name sources the linker threw out again."""
    table, = struct.unpack_from("<I", elf, 0x20)
    count, = struct.unpack_from("<H", elf, 0x30)
    sections = [struct.unpack_from("<10I", elf, table + 40 * n) for n in range(count)]
    found = set()
    for _name, kind, _flags, _address, offset, length, link, *_rest in sections:
        if kind != 2:  # SHT_SYMTAB
            continue
        names = sections[link][4]
        for at in range(offset, offset + length, 16):
            name, _value, _size, info = struct.unpack_from("<IIIB", elf, at)
            if name and info & 0xF != 4:  # STT_FILE
                found.add(elf[names + name:elf.index(b"\0", names + name)])
    if not found:
        common.fail("The firmware.elf has no symbols - what is in the firmware cannot be checked.")
    return found


def check(directory: Path, manifest: dict) -> None:
    """Stops at whatever would make this a release nobody can build again."""
    version = manifest.get("version", "")
    if not common.VERSION_RE.match(version):
        common.fail(f"{directory.name} is a build of {version or 'no version'}, not one for a release. "
                    "Make one with: python3 scripts/build.py --release")
    commit = manifest.get("commit", "")
    if not commit or commit.endswith("-dirty"):
        common.fail("The build does not come from a commit.")
    if manifest.get("anydeck_library", "").endswith("-dirty") or "+sha." not in manifest.get("anydeck_library", ""):
        common.fail("The anydeck library in the build does not come from a commit.")
    on_github = subprocess.run(["git", "-C", str(common.PROJECT_DIR), "branch", "-r", "--contains", commit],
                               capture_output=True, text=True, check=False).stdout.strip()
    if not on_github:
        common.fail(f"The commit {commit} is not on GitHub yet. Push it first.")
    elf = directory / "firmware.elf"
    if not elf.exists():
        common.fail(f"{elf} is missing - it is needed to check what is in the firmware.")
    if any(NOT_IN_HERE in name for name in symbols(elf.read_bytes())):
        common.fail("GxEPD2 is in the firmware. It is under the GPL 3 - see licenses/README.md.")


def licenses() -> str:
    """Every license text in one file, the overview first."""
    texts = [common.LICENSES_DIR / "README.md", common.PROJECT_DIR / "LICENSE",
             *sorted(common.LICENSES_DIR.glob("*.txt"))]
    line = "=" * 78
    return "\n\n".join(f"{line}\n{path.name}\n{line}\n\n{path.read_text().strip()}" for path in texts) + "\n"


def notes(manifest: dict, text: str) -> str:
    return (f"{text}\n\n---\n\n"
            f"Built from `{manifest['commit']}` with anydeck-library `{manifest['anydeck_library']}` "
            f"and the Arduino core `{manifest['arduino_core']}`. "
            "The licenses of everything in it are in `LICENSES.txt`.\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Publish a build as a GitHub release.")
    parser.add_argument("-b", "--build", help="build id to publish, e.g. 20261223-140000")
    parser.add_argument("--check", action="store_true", help="prepare the files and stop before publishing")
    parser.add_argument("--draft", action="store_true", help="publish it as a draft, for you only")
    parser.add_argument("-y", "--yes", action="store_true", help="do not ask before publishing")
    args = parser.parse_args()

    build_id = select_build(args.build)
    source = common.BUILD_DIR / build_id
    manifest = common.read_manifest(source)
    check(source, manifest)
    text = notes(manifest, changes(manifest["version"]))

    target = source / "release"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir()
    image = target / common.release_file_name(manifest)
    shutil.copy2(source / common.MERGED_IMAGE, image)
    (target / "LICENSES.txt").write_text(licenses())
    (source / "release-notes.md").write_text(text)

    tag = f"v{manifest['version']}"
    print()
    common.info(f"{tag} from build {build_id}")
    for path in sorted(target.iterdir()):
        print(f"    {path.name}  {path.stat().st_size / 1e6:.2f} MB")
    print("\n" + "\n".join(f"    {line}" for line in text.splitlines()) + "\n")
    if args.check:
        common.info(f"Ready in {target.relative_to(common.PROJECT_DIR)}. Nothing is published.")
        return

    if shutil.which("gh") is None:
        common.fail("The gh program is missing: https://cli.github.com")
    if not args.yes and not common.confirm(f"Publish {tag} on GitHub ({common.REPOSITORY})?", default=False):
        common.info("Aborted")
        return
    commit = subprocess.run(["git", "-C", str(common.PROJECT_DIR), "rev-parse", manifest["commit"]],
                            capture_output=True, text=True, check=True).stdout.strip()
    common.run(["gh", "release", "create", tag, *map(str, sorted(target.iterdir())),
                "--repo", common.REPOSITORY, "--target", commit, "--title", tag,
                "--notes-file", str(source / "release-notes.md"), *(["--draft"] if args.draft else [])])


if __name__ == "__main__":
    main()
