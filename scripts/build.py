#!/usr/bin/env python3
"""Compile the firmware and store the result under build/<build id>/.

Asks nothing. The anydeck library is the commit platformio.ini names; without
one there it fetches the newest first. A build lives in build/, which is
git-ignored, under a timestamp id.

The firmware says its version itself, so it has to be known before compiling.
It comes from the file VERSION. A normal build calls itself 1.2.0-dev, one for
a release 1.2.0 - and that one needs everything committed, so the version
always means one source. Publishing it is deploy.py's job.

Usage:
    python3 scripts/build.py
    python3 scripts/build.py --release      # the build deploy.py publishes
    python3 scripts/build.py -e supermini
"""

from __future__ import annotations

import argparse
import shutil

import _common as common

# Kept in build/ so a crash can be decoded, and so deploy.py can check what is
# in the firmware. Not part of a release: it is several megabytes.
EXTRA_ARTIFACTS = ("firmware.elf",)


def build(environment: str | None = None, release: bool = False) -> dict:
    """Compile the firmware. Returns where the artifacts went."""
    environment = environment or common.default_environment()
    build_id = common.new_build_id()
    version = common.next_release()
    if release and common.git_commit().endswith("-dirty"):
        common.fail("Something is not committed. A release has to come from a commit.")
    if not release:
        version += "-dev"

    common.update_anydeck_library(environment)
    common.write_version(version)
    common.info(f"Building {build_id}, version {version} (environment: {environment})")
    common.run([
        common.pio_executable(), "run",
        "--project-dir", str(common.PROJECT_DIR),
        "--environment", environment,
    ])

    source_dir = common.PROJECT_DIR / ".pio" / "build" / environment
    target_dir = common.BUILD_DIR / build_id
    target_dir.mkdir(parents=True, exist_ok=True)

    for name, _offset in common.FLASH_LAYOUT:
        if name == "boot_app0.bin":
            # Comes from the framework, not from our compilation.
            shutil.copy2(common.boot_app0_path(), target_dir / name)
            continue
        artifact = source_dir / name
        if not artifact.exists():
            common.fail(f"Missing build artifact: {artifact}")
        shutil.copy2(artifact, target_dir / name)

    for name in EXTRA_ARTIFACTS:
        artifact = source_dir / name
        if artifact.exists():
            shutil.copy2(artifact, target_dir / name)

    image = common.merge_artifacts(target_dir)
    common.write_manifest(target_dir, build_id, environment)
    common.info(f"Artifacts written to {target_dir.relative_to(common.PROJECT_DIR)}")

    return {
        "build_id": build_id,
        "environment": environment,
        "directory": target_dir,
        "image": image,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile the keypad firmware.")
    parser.add_argument("-e", "--environment", help="PlatformIO environment to build")
    parser.add_argument("--release", action="store_true",
                        help="build the version in VERSION as it gets published")
    args = parser.parse_args()
    build(environment=args.environment, release=args.release)


if __name__ == "__main__":
    main()
