#!/usr/bin/env python3
"""Flash a published version onto a connected keypad, without building it.

The versions are the releases on GitHub. anydeck does the same with a click;
this is the way without it.

Usage:
    python3 scripts/install.py                 # the newest version
    python3 scripts/install.py 1.0.0           # this one
    python3 scripts/install.py --list          # show the versions
"""

from __future__ import annotations

import argparse
import hashlib
import json
import tempfile
import urllib.request
from pathlib import Path

import _common as common

RELEASES = f"https://api.github.com/repos/{common.REPOSITORY}/releases"


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "crljn-keypad-install"})
    try:
        with urllib.request.urlopen(request, timeout=60) as answer:
            return answer.read()
    except OSError as error:
        common.fail(f"Could not fetch {url}: {error}")
        raise AssertionError("unreachable") from error


def select_file(files: list[dict]) -> dict:
    """The release's image: the only one, or the one picked."""
    if not files:
        common.fail("This release has no firmware file.")
    if len(files) == 1:
        return files[0]
    print()
    for index, one in enumerate(files, start=1):
        print(f"    [{index}] {one['name']}")
    while True:
        answer = common.ask(f"Which file fits your keypad? [1-{len(files)}]")
        if answer.isdigit() and 1 <= int(answer) <= len(files):
            return files[int(answer) - 1]


def main() -> None:
    parser = argparse.ArgumentParser(description="Install a published firmware version.")
    parser.add_argument("version", nargs="?", help="version to install (default: the newest)")
    parser.add_argument("-l", "--list", action="store_true", help="list the versions and exit")
    parser.add_argument("-p", "--port", help="serial port to flash, skips the question")
    parser.add_argument("-b", "--baud", type=int, default=common.DEFAULT_UPLOAD_BAUD,
                        help=f"upload baud rate (default: {common.DEFAULT_UPLOAD_BAUD})")
    parser.add_argument("-y", "--yes", action="store_true", help="do not ask for confirmation")
    args = parser.parse_args()

    releases = [one for one in json.loads(fetch(RELEASES)) if not one["draft"] and not one["prerelease"]]
    if not releases:
        common.fail("Nothing is published yet.")
    if args.list:
        for one in releases:
            print(f"    {one['tag_name'].removeprefix('v')}  {one['published_at'][:10]}")
        return

    wanted = args.version.removeprefix("v") if args.version else None
    release = next((one for one in releases if wanted in (None, one["tag_name"].removeprefix("v"))), None)
    if release is None:
        common.fail(f"There is no version {wanted}. Show them with --list.")
        raise AssertionError("unreachable")
    chosen = select_file([one for one in release["assets"] if one["name"].endswith(".bin")])

    port = args.port or common.select_port("Select the keypad to flash")
    if not args.yes and not common.confirm(f"Install {release['tag_name']} onto {port}?", default=True):
        common.info("Aborted")
        return

    data = fetch(chosen["browser_download_url"])
    published = (chosen.get("digest") or "").removeprefix("sha256:")
    if published and hashlib.sha256(data).hexdigest() != published:
        common.fail(f"{chosen['name']} is not what was published - the checksum does not match.")
    with tempfile.TemporaryDirectory() as folder:
        image = Path(folder) / chosen["name"]
        image.write_bytes(data)
        common.flash_image(port, image, offset=0x0, baud=args.baud)
    common.info(f"{release['tag_name']} is installed")


if __name__ == "__main__":
    main()
