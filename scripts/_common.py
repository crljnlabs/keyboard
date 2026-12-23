"""Shared helpers for the firmware build / flash / install scripts.

Everything in here is tooling only - no firmware logic.
"""

from __future__ import annotations

import configparser
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# --- project layout ---------------------------------------------------------

PROJECT_DIR = Path(__file__).resolve().parents[1]
PLATFORMIO_INI = PROJECT_DIR / "platformio.ini"
BUILD_DIR = PROJECT_DIR / "build"       # git-ignored scratch output
VERSION_FILE = PROJECT_DIR / "VERSION"  # the version the next release gets
VERSION_HEADER = PROJECT_DIR / "include" / "version.h"  # git-ignored, written per build
LICENSES_DIR = PROJECT_DIR / "licenses"
REPOSITORY = "crljnlabs/keyboard"

CHIP = "esp32s3"

# Flash layout of an Arduino-ESP32 image. The offsets are fixed by the ROM
# bootloader (0x0) and by the Arduino partition scheme (partition table at
# 0x8000, OTA data at 0xe000, first app slot at 0x10000).
FLASH_LAYOUT = (
    ("bootloader.bin", 0x0000),
    ("partitions.bin", 0x8000),
    ("boot_app0.bin", 0xE000),
    ("firmware.bin", 0x10000),
)
MERGED_IMAGE = "firmware-merged.bin"
MANIFEST_NAME = "manifest.json"

VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")

# What the firmware says about itself, as the anydeck library's
# ANYDECK_FIRMWARE writes it into the image (src/main.cpp).
IDENTITY_RE = re.compile(
    rb"ANYDECK-FIRMWARE\{device=([^;}]*);board=([^;}]*);revision=([^;}]*);version=([^;}]*)\}")

# Builds are named by the moment they were produced: many builds have the same
# version, and a timestamp both sorts chronologically as plain text and never
# collides.
BUILD_ID_RE = re.compile(r"^\d{8}-\d{6}$")

# Remembers the port that last worked, so flashing does not ask every time.
# Git-ignored: it describes this machine, not the project.
PORT_MEMORY = PROJECT_DIR / ".flash-port"

DEFAULT_UPLOAD_BAUD = 921600


# --- console helpers --------------------------------------------------------


def info(message: str) -> None:
    print(f"==> {message}")


def fail(message: str) -> "None":
    print(f"error: {message}", file=sys.stderr)
    sys.exit(1)


def ask(question: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"{question}{suffix}: ").strip()
    except EOFError:
        answer = ""
    return answer or default


def confirm(question: str, default: bool = False) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        try:
            answer = input(f"{question} {suffix}: ").strip().lower()
        except EOFError:
            return default
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False
        print("Please answer with 'y' or 'n'.")


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    print(f"    $ {' '.join(str(part) for part in command)}")
    return subprocess.run(command, check=True, **kwargs)


# --- versions ---------------------------------------------------------------


def next_release() -> str:
    """The version in the file VERSION: what the next release is called."""
    version = VERSION_FILE.read_text().strip() if VERSION_FILE.exists() else ""
    if not VERSION_RE.match(version):
        fail(f"{VERSION_FILE.name} has to hold a version like 1.2.0, not {version!r}")
    return version


def write_version(version: str) -> None:
    """Hand the version to the firmware. Left alone when it is the same, so
    that PlatformIO has nothing to compile again."""
    text = f'// Written by scripts/build.py. Not tracked.\n#pragma once\n#define KEYPAD_VERSION "{version}"\n'
    if not VERSION_HEADER.exists() or VERSION_HEADER.read_text() != text:
        VERSION_HEADER.write_text(text)


def identity(image: bytes) -> dict[str, str]:
    """What a firmware image says about itself: device, board, revision, version."""
    found = IDENTITY_RE.search(image)
    if found is None:
        fail("the firmware does not say what it is - ANYDECK_FIRMWARE is missing in src/main.cpp")
        raise AssertionError("unreachable")
    names = ("device", "board", "revision", "version")
    return {name: part.decode("ascii", "replace") for name, part in zip(names, found.groups())}


def release_file_name(said: dict[str, str]) -> str:
    """What the image is called in a release. anydeck reads the parts off it
    (README.md, "Publishing"); the version is the release's tag."""
    return f"{said['device']}_{said['board']}_rev{said['revision']}.bin"


def new_build_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def list_builds() -> list[str]:
    """Build ids present in build/, oldest first."""
    if not BUILD_DIR.is_dir():
        return []
    return sorted(entry.name for entry in BUILD_DIR.iterdir()
                  if entry.is_dir() and BUILD_ID_RE.match(entry.name))


def latest_build() -> str | None:
    builds = list_builds()
    return builds[-1] if builds else None


def describe_build(build_id: str) -> str:
    """One line about a build, for pickers: its id plus what the manifest says."""
    manifest = read_manifest(BUILD_DIR / build_id)
    parts = [build_id]
    if manifest.get("environment"):
        parts.append(manifest["environment"])
    if manifest.get("version"):
        parts.append(manifest["version"])
    if manifest.get("commit"):
        parts.append(manifest["commit"])
    return "  ".join(parts)


# --- PlatformIO -------------------------------------------------------------


# PlatformIO's home and its own virtual environment - the place its official
# installer uses, so an install made here and one made by the installer are
# the same.
PIO_HOME = Path(os.environ.get("PLATFORMIO_CORE_DIR") or Path.home() / ".platformio")
PIO_PENV = PIO_HOME / "penv"

# The Python versions the ESP32 platform (pioarduino espressif32) accepts, as
# [lowest, first refused). It refuses anything else at build time with
# "Python version must be ...", so the environment has to be built with one of
# these - not necessarily the Python running this script. The real range is
# read from the installed platform; this is only used before it is installed.
FALLBACK_PYTHON_RANGE = ((3, 10), (3, 15))

# The platform also needs lzma to unpack toolchains, and venv needs ensurepip
# to give the new environment a pip. Some Pythons (Debian's, self-built ones)
# lack one of them.
_PROBE = (
    "import sys\n"
    "missing = []\n"
    "for name in ('lzma', 'venv', 'ensurepip'):\n"
    "    try:\n"
    "        __import__(name)\n"
    "    except Exception:\n"
    "        missing.append(name)\n"
    "print(sys.version_info[0], sys.version_info[1], ','.join(missing) or '-')\n"
)


def _penv_bin(name: str) -> Path:
    scripts = "Scripts" if os.name == "nt" else "bin"
    return PIO_PENV / scripts / (f"{name}.exe" if os.name == "nt" else name)


@functools.lru_cache(maxsize=None)
def supported_python_range() -> tuple[tuple[int, int], tuple[int, int]]:
    """[lowest, first refused) Python version, read from the ESP32 platform."""
    pattern = re.compile(r"\((\d+),\s*(\d+)\)\s*<=\s*pyver\s*<\s*\((\d+),\s*(\d+)\)")
    for platform_py in sorted((PIO_HOME / "platforms").glob("espressif32*/platform.py")):
        try:
            match = pattern.search(platform_py.read_text())
        except OSError:
            continue
        if match:
            low, high = match.groups()[:2], match.groups()[2:]
            return (int(low[0]), int(low[1])), (int(high[0]), int(high[1]))
    return FALLBACK_PYTHON_RANGE


def _supported_minors() -> list[tuple[int, int]]:
    """Every accepted 3.x version, newest first."""
    (low_major, low_minor), (high_major, high_minor) = supported_python_range()
    last = high_minor - 1 if high_major == low_major else 99
    return [(low_major, minor) for minor in range(last, low_minor - 1, -1)]


def _newest_supported() -> str:
    major, minor = _supported_minors()[0]
    return f"{major}.{minor}"


def _range_text() -> str:
    versions = _supported_minors()
    return f"{versions[-1][0]}.{versions[-1][1]}-{versions[0][0]}.{versions[0][1]}"


def _is_supported(version: tuple[int, int] | None) -> bool:
    low, high = supported_python_range()
    return version is not None and low <= version < high


def _probe_python(executable: str) -> tuple[tuple[int, int], list[str]] | None:
    """(version, missing modules) of an interpreter, or None if it does not run."""
    try:
        output = subprocess.run(
            [executable, "-c", _PROBE],
            capture_output=True, text=True, timeout=20, check=True,
        ).stdout.split()
        missing = [] if output[2] == "-" else output[2].split(",")
        return (int(output[0]), int(output[1])), missing
    except (subprocess.SubprocessError, OSError, ValueError, IndexError):
        return None


def _penv_python_version() -> tuple[int, int] | None:
    """The Python version PlatformIO's environment was built with."""
    try:
        text = (PIO_PENV / "pyvenv.cfg").read_text()
    except OSError:
        return None
    match = re.search(r"^version(?:_info)?\s*=\s*(\d+)\.(\d+)", text, re.MULTILINE)
    return (int(match.group(1)), int(match.group(2))) if match else None


def _script_python(script: str) -> str | None:
    """The interpreter a console script such as `pio` runs with (its shebang)."""
    try:
        with open(script, "rb") as handle:
            first = handle.readline().decode(errors="replace").strip()
    except OSError:
        return None
    if not first.startswith("#!"):
        return None
    parts = first[2:].split()
    if not parts:
        return None
    if Path(parts[0]).name == "env" and len(parts) > 1:
        return shutil.which(parts[1])
    return parts[0]


def _python_candidates() -> list[str]:
    candidates = [sys.executable]
    for major, minor in _supported_minors():
        name = f"python{major}.{minor}"
        candidates.append(shutil.which(name))
        candidates += [f"{prefix}/bin/{name}" for prefix in ("/opt/homebrew", "/usr/local", "/usr")]
        candidates += [str(path) for path in sorted(
            (Path.home() / ".pyenv" / "versions").glob(f"{major}.{minor}*/bin/python3"))]
    candidates.append(shutil.which("python3"))
    candidates.append(shutil.which("python"))
    uv = shutil.which("uv")
    if uv:
        for major, minor in _supported_minors():
            try:
                found = subprocess.run([uv, "python", "find", "--no-python-downloads", f"{major}.{minor}"],
                                       capture_output=True, text=True, timeout=20)
            except (subprocess.SubprocessError, OSError):
                break
            if found.returncode == 0 and found.stdout.strip():
                candidates.append(found.stdout.strip())
    unique = []
    for candidate in candidates:
        if candidate and candidate not in unique and Path(candidate).exists():
            unique.append(candidate)
    return unique


def _find_python() -> tuple[str | None, list[str]]:
    """A usable Python for the environment, newest first, plus notes on near misses.

    A near miss is a Python of the right version that lacks a module the
    environment needs - worth telling the user about, since fixing it is
    often one package away.
    """
    best: tuple[tuple[int, int], str] | None = None
    near_misses = []
    for candidate in _python_candidates():
        probe = _probe_python(candidate)
        if probe is None:
            continue
        version, missing = probe
        if not _is_supported(version):
            continue
        if missing:
            near_misses.append(f"{candidate} is Python {version[0]}.{version[1]} "
                               f"but lacks: {', '.join(missing)}")
            continue
        if best is None or version > best[0]:
            best = (version, candidate)
    return (best[1] if best else None), near_misses


def _fix_commands(near_misses: list[str]) -> str:
    """What to type when no usable Python exists - concrete, for this OS."""
    version = _newest_supported()
    lines = [f"PlatformIO needs Python {_range_text()} (with venv and lzma), "
             f"and none is installed. Fix it with one of these, then run this again:"]
    if sys.platform == "darwin":
        if shutil.which("brew"):
            lines.append(f"    brew install python@{version}")
        else:
            lines.append("    curl -LsSf https://astral.sh/uv/install.sh | sh")
            lines.append(f"    ~/.local/bin/uv python install {version}")
    elif os.name == "nt":
        lines.append(f"    winget install Python.Python.{version}")
    else:
        if shutil.which("apt-get"):
            lines.append(f"    sudo apt install python3 python3-venv")
        lines.append("    curl -LsSf https://astral.sh/uv/install.sh | sh")
        lines.append(f"    ~/.local/bin/uv python install {version}")
    lines.append(f"    or download Python {version} from https://www.python.org/downloads/")
    for note in near_misses:
        lines.append(f"Note: {note}.")
    return "\n".join(lines)


def _provide_python() -> str:
    """Find a usable Python, or offer to install one. Exits with steps if neither works."""
    python, near_misses = _find_python()
    if python:
        return python
    version = _newest_supported()
    interactive = sys.stdin.isatty()
    uv = shutil.which("uv")
    brew = shutil.which("brew") if sys.platform == "darwin" else None
    if interactive and uv:
        print(f"No Python {_range_text()} found, but uv is installed.")
        if confirm(f"Let uv install Python {version} (in its own folder, system untouched)?",
                   default=True):
            try:
                run([uv, "python", "install", version])
            except (subprocess.CalledProcessError, OSError) as error:
                print(f"warning: that did not work ({error})", file=sys.stderr)
            python, near_misses = _find_python()
            if python:
                return python
    if interactive and brew:
        print(f"No Python {_range_text()} found.")
        if confirm(f"Install Python {version} with Homebrew (brew install python@{version})?",
                   default=True):
            try:
                run([brew, "install", f"python@{version}"])
            except (subprocess.CalledProcessError, OSError) as error:
                print(f"warning: that did not work ({error})", file=sys.stderr)
            python, near_misses = _find_python()
            if python:
                return python
    fail(_fix_commands(near_misses))
    raise AssertionError("unreachable")


def _manual_steps() -> str:
    python, near_misses = _find_python()
    if not python:
        return "\n" + _fix_commands(near_misses)
    return (f"Do it by hand with:\n"
            f"    {python} -m venv --clear {PIO_PENV}\n"
            f"    {_penv_bin('python')} -m pip install --upgrade pip platformio")


def _create_penv() -> str:
    """(Re)build PlatformIO's environment with a usable Python and install it."""
    python = _provide_python()
    probe = _probe_python(python)
    if probe:
        info(f"Using Python {probe[0][0]}.{probe[0][1]}: {python}")
    try:
        run([python, "-m", "venv", "--clear", str(PIO_PENV)])
        run([str(_penv_bin("python")), "-m", "pip", "install", "--upgrade", "pip", "platformio"])
    except (subprocess.CalledProcessError, OSError) as error:
        fail(f"Installing PlatformIO failed ({error}). {_manual_steps()}")
    pio = _penv_bin("pio")
    if not pio.exists():
        fail(f"PlatformIO was installed, but {pio} is missing. {_manual_steps()}")
    info(f"PlatformIO Core installed: {pio}")
    return str(pio)


def _offer_penv(problem: str, question: str) -> bool:
    """Tell the user what is wrong; True if they want the environment (re)built."""
    if not sys.stdin.isatty():
        print(f"error: {problem}", file=sys.stderr)
        print(_manual_steps(), file=sys.stderr)
        sys.exit(1)
    print(problem)
    if confirm(question, default=True):
        return True
    fail(f"{problem} {_manual_steps()}")
    return False


@functools.lru_cache(maxsize=None)
def pio_executable() -> str:
    """PlatformIO's own installation first, then whatever is on PATH.

    Its private Python has what the bundled tools need - esptool wants
    intelhex. A copy installed with pip elsewhere can be older and miss it,
    and on PATH it used to win: the build then failed at bootloader.bin.

    Not that private copy, though, when its version carries a suffix. On a
    machine that had PlatformIO only from pip or uv, pioarduino's platform
    makes ~/.platformio/penv itself and puts its own core in it, 6.2.0.post1.
    PlatformIO reads that as a pre-release, older than 6.2.0, and refuses the
    very platform that installed it ("IncompatiblePlatform ... depends on
    PlatformIO Core >=6.2.0"), removing it again on every run.

    Whichever is used must also run on a Python the ESP32 platform accepts.
    If none fits, or nothing is found, this offers to (re)build PlatformIO's
    own environment with a fitting Python - finding one, or installing one
    through uv or Homebrew - with a plain release from pip, and otherwise
    prints the commands to do it.
    """
    own = _penv_bin("pio")
    if own.exists():
        version = _penv_python_version()
        if version is not None and not _is_supported(version):
            _offer_penv(f"PlatformIO's environment ({PIO_PENV}) uses Python "
                        f"{version[0]}.{version[1]}, but the ESP32 platform needs {_range_text()}.",
                        "Rebuild it with a supported Python?")
            return _create_penv()
        if _plain_release(_penv_bin("python")):
            return str(own)

    found = None
    for candidate in ("pio", "platformio"):
        found = shutil.which(candidate)
        if found:
            break
    if not found:
        local = Path.home() / ".local" / "bin" / "pio"
        found = str(local) if local.exists() else None
    if found:
        interpreter = _script_python(found)
        probe = _probe_python(interpreter) if interpreter else None
        if probe is None or _is_supported(probe[0]):
            return found
        if own.exists():
            return str(own)
        version = probe[0]
        _offer_penv(f"{found} runs on Python {version[0]}.{version[1]}, "
                    f"but the ESP32 platform needs {_range_text()}.",
                    f"Install PlatformIO into its own environment at {PIO_PENV} instead?")
        return _create_penv()

    if own.exists():
        # Only the suffixed core is left. It refused the platform on Arch, but
        # on macOS it builds - so it is used rather than replaced unasked.
        return str(own)
    _offer_penv("PlatformIO Core is not installed.",
                f"Install it now into a virtual environment at {PIO_PENV}?")
    return _create_penv()


def _plain_release(python: Path) -> bool:
    """Whether the PlatformIO next to this Python is a plain x.y.z release."""
    try:
        result = subprocess.run(
            [str(python), "-c", "import platformio; print(platformio.__version__)"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and re.fullmatch(r"\d+\.\d+\.\d+", result.stdout.strip()) is not None


def default_environment() -> str:
    parser = configparser.ConfigParser()
    parser.read(PLATFORMIO_INI)
    if parser.has_option("platformio", "default_envs"):
        return parser.get("platformio", "default_envs").split()[0].strip()
    for section in parser.sections():
        if section.startswith("env:"):
            return section[len("env:"):]
    fail(f"No build environment found in {PLATFORMIO_INI}")
    raise AssertionError("unreachable")


# --- the anydeck library ----------------------------------------------------
# Everything between the keypad and the PC lives in the anydeck library, which
# platformio.ini names in lib_deps. PlatformIO installs a git dependency once
# and keeps that commit until told otherwise, so a build would go on using
# whatever was fetched first. Asking it to update before every build keeps the
# keypad on the library's newest commit.

ANYDECK_LIBRARY = "anydeck-library"


def anydeck_library_spec(environment: str) -> str | None:
    """The lib_deps entry that names the anydeck library, as written."""
    parser = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";",))
    parser.read(PLATFORMIO_INI)
    for section in (f"env:{environment}", "env"):
        for line in parser.get(section, "lib_deps", fallback="").splitlines():
            if ANYDECK_LIBRARY in line:
                return line.strip()
    return None


# --- access to the private library -----------------------------------------
# The library is a public GitHub repository (platformio.ini). PlatformIO's own
# error for "offline" does not say so, hence the look beforehand.


def git_can_reach(spec: str) -> bool:
    """Whether git reaches the library, without asking anything."""
    url = spec.split("#", 1)[0].strip().removeprefix("git+")
    if not shutil.which("git"):
        fail("git is not installed, and PlatformIO needs it to fetch the anydeck library. "
             "Install it (macOS: xcode-select --install) and run this again.")
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        reached = subprocess.run(["git", "ls-remote", url, "HEAD"],
                                 env=env, capture_output=True, timeout=60).returncode == 0
    except (subprocess.SubprocessError, OSError):
        reached = False
    if not reached:
        print(f"warning: cannot reach {url} - are you offline?", file=sys.stderr)
    return reached


def update_anydeck_library(environment: str) -> None:
    """Fetches the anydeck library's newest commit, if it comes from git.

    A linked folder (symlink://) is always current, and a pinned version
    (...git#v0.2.0) stays where it is pinned - neither is touched. Offline the
    build goes on with the library already installed.
    """
    spec = anydeck_library_spec(environment)
    if spec is None:
        return
    if spec.startswith(("symlink://", "file://")):
        info(f"anydeck library: linked, {spec}")
        return
    if not git_can_reach(spec):
        if not anydeck_library_version(environment):
            fail("the anydeck library is not installed yet and cannot be fetched - see above")
        info("anydeck library: not reachable - building with the one installed")
        return
    if "#" in spec:
        info(f"anydeck library: pinned, {spec}")
        return
    info("anydeck library: fetching its newest commit")
    project = ["--project-dir", str(PROJECT_DIR), "--environment", environment]
    # Installed first: an update finds nothing to update before the first
    # install, or after lib_deps named the library differently.
    commands = (
        [pio_executable(), "pkg", "install", *project, "--silent"],
        [pio_executable(), "pkg", "update", *project, "--library", spec,
         "--no-save", "--skip-dependencies", "--silent"],
    )
    for command in commands:
        print(f"    $ {' '.join(command)}")
        if subprocess.run(command, check=False).returncode != 0:
            info("anydeck library: could not update it - building with the one installed")
            return
    info(f"anydeck library: {anydeck_library_version(environment)}")


def anydeck_library_version(environment: str) -> str:
    """Which anydeck library a build used: its version and commit."""
    libdeps = PROJECT_DIR / ".pio" / "libdeps" / environment
    for link in libdeps.glob("*.pio-link"):
        if ANYDECK_LIBRARY in link.name:
            # The folder's own version and commit: where it lies on this
            # computer says nothing to anybody else.
            try:
                uri = json.loads(link.read_text()).get("spec", {}).get("uri", "")
            except ValueError:
                return "linked"
            folder = (PROJECT_DIR / uri.split("://", 1)[-1]).resolve()
            try:
                version = str(json.loads((folder / "library.json").read_text()).get("version", ""))
            except (OSError, ValueError):
                return "linked"
            commit = git_commit(folder)
            return f"{version}+sha.{commit}" if commit else version
    for manifest in libdeps.glob("*/library.json"):
        try:
            package = json.loads(manifest.read_text())
        except ValueError:
            continue
        if package.get("name") != "anydeck":
            continue
        version = str(package.get("version", ""))
        # Fetched from git, it is a checkout: the commit says more than the
        # version, which only changes when somebody raises it.
        commit = subprocess.run(
            ["git", "-C", str(manifest.parent), "rev-parse", "--short", "HEAD"],
            check=False, capture_output=True, text=True,
        ).stdout.strip()
        return f"{version}+sha.{commit}" if commit else version
    return ""


def pio_core_dir() -> Path:
    try:
        output = subprocess.run(
            [pio_executable(), "system", "info", "--json-output"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        return Path(json.loads(output)["core_dir"]["value"])
    except (subprocess.CalledProcessError, KeyError, ValueError):
        return Path.home() / ".platformio"


def boot_app0_path() -> Path:
    packages = pio_core_dir() / "packages"
    for framework in sorted(packages.glob("framework-arduinoespressif32*")):
        candidate = framework / "tools" / "partitions" / "boot_app0.bin"
        if candidate.exists():
            return candidate
    fail("boot_app0.bin not found - build the project once so PlatformIO installs the framework")
    raise AssertionError("unreachable")


def arduino_core_version() -> str:
    """The Arduino core PlatformIO builds with, e.g. 3.3.13. A release names
    it, so that anyone can build the same firmware again (the core's LGPL)."""
    package = pio_core_dir() / "packages" / "framework-arduinoespressif32" / "package.json"
    try:
        return json.loads(package.read_text())["version"]
    except (OSError, ValueError, KeyError):
        fail(f"No version of the Arduino core in {package}")
        raise AssertionError("unreachable") from None


# --- esptool ----------------------------------------------------------------


def esptool_command() -> list[str]:
    """Return the command prefix used to invoke esptool."""
    core_dir = pio_core_dir()
    bundled = core_dir / "packages" / "tool-esptoolpy" / "esptool.py"
    if bundled.exists():
        python = core_dir / "penv" / ("Scripts" if os.name == "nt" else "bin")
        python = python / ("python.exe" if os.name == "nt" else "python")
        if python.exists():
            return [str(python), str(bundled)]
        return [sys.executable, str(bundled)]
    for candidate in ("esptool.py", "esptool"):
        found = shutil.which(candidate)
        if found:
            return [found]
    return [sys.executable, "-m", "esptool"]


def _esptool_write(port: str, image: Path, offset: int, baud: int, before: str = "", after: str = "") -> None:
    command = esptool_command() + ["--chip", CHIP, "--port", port, "--baud", str(baud)]
    if before:
        command += ["--before", before]
    if after:
        command += ["--after", after]
    command += ["write_flash", hex(offset), str(image)]
    run(command)


def _esptool_write_in_download_mode(port: str, image: Path, offset: int, baud: int) -> None:
    """Flash a chip that is already in download mode.

    Without a reset first, so it is not reset out of the state we need. A
    chip that has sat in the ROM's download mode for a while - after an
    attempt that failed, say - can stop taking data, though: esptool then
    ends with "Write timeout" while still connecting (seen on Linux). A reset
    of the USB-Serial-JTAG peripheral brings it back, and the ROM stays in
    download mode through it.

    Started again by the chip's watchdog: esptool's usual reset, over the USB
    lines, leaves the ESP32-S3 in download mode, every time.
    """
    try:
        _esptool_write(port, image, offset, baud, before="no_reset", after="watchdog-reset")
    except subprocess.CalledProcessError:
        info("The board did not answer - resetting its USB and trying once more")
        _esptool_write(port, image, offset, baud, before="usb_reset", after="watchdog-reset")


# Opening the app's CDC port at 1200 baud is the standard way to put a
# native-USB ESP32 into download mode without touching a button: Arduino's
# USBCDC::_onLineCoding() reacts to that baud rate with
# usb_persist_restart(RESTART_BOOTLOADER), and on the ESP32-S3 that switches the
# USB peripheral over to the ROM's USB-Serial-JTAG interface. It is the same
# mechanism the Arduino IDE uses to upload.
_TOUCH_SCRIPT = (
    "import sys, serial\n"
    "try:\n"
    "    s = serial.Serial(sys.argv[1], 1200)\n"
    "except Exception:\n"
    "    sys.exit(2)\n"
    "try:\n"
    "    s.dtr = False\n"
    "    s.close()\n"
    "except Exception:\n"
    "    pass\n"
)


def _penv_python() -> str:
    """Path to PlatformIO's bundled interpreter, which always has pyserial."""
    base = pio_core_dir() / "penv" / ("Scripts" if os.name == "nt" else "bin")
    candidate = base / ("python.exe" if os.name == "nt" else "python")
    return str(candidate) if candidate.exists() else ""


def _touch_1200_baud(port: str) -> None:
    """Set the port to 1200 baud, asking a running app to reboot into download mode."""
    python = _penv_python()
    if python:
        command = [python, "-c", _TOUCH_SCRIPT, port]
    else:
        # No pyserial reachable: stty can set the line coding just as well.
        flag = "-f" if sys.platform == "darwin" else "-F"
        command = ["stty", flag, port, "1200"]
    try:
        subprocess.run(command, check=False, capture_output=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


def request_download_mode(timeout: float = 25.0) -> str | None:
    """Get the board into download mode without any button presses.

    Returns the port of the ROM's USB-Serial-JTAG interface, or None on timeout.

    The retry loop matters for a board whose app is crashing: its CDC port only
    exists for the fraction of a second between one boot and the next crash, so
    the 1200 baud touch has to be attempted repeatedly until one lands. Once it
    does, the chip stays in download mode until the next reset.
    """
    deadline = time.monotonic() + timeout
    announced = False
    while time.monotonic() < deadline:
        ports = list_serial_ports()

        for port in ports:
            if looks_like_bootloader(port):
                return port["port"]

        candidates = [p["port"] for p in ports if looks_like_espressif(p)]
        if candidates and not announced:
            info("Asking the board to enter download mode (1200 baud touch)")
            announced = True
        for candidate in candidates:
            _touch_1200_baud(candidate)

        time.sleep(0.4)
    return None


def flash_image(port: str, image: Path, offset: int = 0x0, baud: int = DEFAULT_UPLOAD_BAUD) -> None:
    """Write the merged image, surviving a USB re-enumeration mid-flash.

    The board has no USB-to-UART bridge: the serial port is the ESP32-S3's own
    USB peripheral. When esptool resets the chip into download mode, the running
    app's TinyUSB CDC interface is replaced by the ROM's USB-Serial-JTAG
    interface. VID and PID change, so the operating system tears down the device
    node and esptool's open file descriptor dies part-way through the reset
    sequence - on macOS as "OSError: [Errno 6] Device not configured".

    The chip is then in download mode, but usually under a *different* port
    name, which is why retrying the same path cannot work and re-discovering the
    port can.

    So the app's own USB port is not flashed through at all. esptool's reset
    over it does not reach the bootloader with this firmware: every attempt sat
    through a long "Connecting..." and failed, every time. The 1200
    baud touch, which the Arduino core answers by rebooting into download mode,
    goes there straight away. Only a port that is not the board's own - a
    USB-to-UART bridge on another board - is still tried directly first.
    """
    ports = {p["port"]: p for p in list_serial_ports()}

    # Already in download mode: flash it straight away and do not reset it out
    # of the state we need.
    if port in ports and looks_like_bootloader(ports[port]):
        _esptool_write_in_download_mode(port, image, offset, baud)
        return

    if not (port in ports and looks_like_espressif(ports[port])):
        try:
            _esptool_write(port, image, offset, baud)
            return
        except subprocess.CalledProcessError:
            info(f"Flashing through {port} failed - asking the board for download mode instead")

    boot_port = request_download_mode()
    if boot_port is None:
        fail(
            "Could not get the board into download mode. Do it by hand: hold "
            "BOOT, tap RESET, release BOOT, then run this script again."
        )
        raise AssertionError("unreachable")

    info(f"Board is in download mode on {boot_port}")
    try:
        _esptool_write_in_download_mode(boot_port, image, offset, baud)
        return
    except subprocess.CalledProcessError:
        fail(
            f"The board is in download mode on {boot_port} but flashing still "
            "failed. Run the script again and pick that port directly."
        )


# --- serial ports -----------------------------------------------------------

ESPRESSIF_VID = "303A"


def list_serial_ports() -> list[dict]:
    """List connected serial devices as {port, description, hwid} dicts."""
    ports = _ports_via_pyserial() or _ports_via_platformio()
    # Linux names every serial port the chipset could have (/dev/ttyS0-31),
    # whether anything is behind it or not; their hwid is "n/a". Only ports
    # with a device behind them are worth offering.
    real = [port for port in ports if port.get("hwid", "") not in ("", "n/a")]
    return real or _ports_via_glob()


def _ports_via_pyserial() -> list[dict]:
    try:
        from serial.tools import list_ports  # type: ignore
    except ImportError:
        return []
    return [
        {"port": p.device, "description": p.description or "", "hwid": p.hwid or ""}
        for p in list_ports.comports()
    ]


def _ports_via_platformio() -> list[dict]:
    try:
        output = subprocess.run(
            [pio_executable(), "device", "list", "--json-output"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        return [
            {
                "port": entry.get("port", ""),
                "description": entry.get("description", ""),
                "hwid": entry.get("hwid", ""),
            }
            for entry in json.loads(output)
        ]
    except (subprocess.CalledProcessError, ValueError, SystemExit):
        return []


def _ports_via_glob() -> list[dict]:
    patterns = ("/dev/tty.usb*", "/dev/cu.usb*", "/dev/ttyUSB*", "/dev/ttyACM*")
    found: list[dict] = []
    for pattern in patterns:
        directory, _, glob = pattern.rpartition("/")
        for path in sorted(Path(directory).glob(glob)):
            found.append({"port": str(path), "description": "", "hwid": ""})
    return found


def looks_like_espressif(port: dict) -> bool:
    return ESPRESSIF_VID in port.get("hwid", "").upper()


def looks_like_bootloader(port: dict) -> bool:
    """True for the ROM's USB-Serial-JTAG interface, i.e. the board is in download mode."""
    return "JTAG" in port.get("description", "").upper()


def select_port(prompt: str = "Select device") -> str:
    ports = list_serial_ports()
    if not ports:
        fail("No USB serial devices found. Connect the board and try again.")
    print()
    info("Connected USB serial devices:")
    for index, port in enumerate(ports, start=1):
        if looks_like_bootloader(port):
            marker = " (Espressif, download mode - pick this one to flash)"
        elif looks_like_espressif(port):
            marker = " (Espressif)"
        else:
            marker = ""
        description = f" - {port['description']}" if port["description"] else ""
        print(f"    [{index}] {port['port']}{description}{marker}")

    # A board in download mode exposes the ROM's USB-Serial-JTAG interface,
    # which is the only port that stays put while flashing. A boot-looping app
    # keeps tearing its own CDC port down, so prefer the bootloader whenever it
    # is present.
    default_index = 1
    for index, port in enumerate(ports, start=1):
        if looks_like_bootloader(port):
            default_index = index
            break
    else:
        for index, port in enumerate(ports, start=1):
            if looks_like_espressif(port):
                default_index = index
                break

    while True:
        answer = ask(f"{prompt} [1-{len(ports)}]", str(default_index))
        if answer.isdigit() and 1 <= int(answer) <= len(ports):
            return ports[int(answer) - 1]["port"]
        print("Invalid selection.")


def wait_for_port(preferred: str, timeout: float = 10.0, exclude: str = "") -> str | None:
    """Wait for a port to (re-)appear after a reset, e.g. native USB re-enumeration.

    `exclude` names a port that must not be returned. Pass the port that was
    just flashed: that one is the ROM bootloader's USB-Serial-JTAG interface,
    while the running app enumerates as a separate USB device under a different
    name. Without this, the caller would reattach to the bootloader and see
    nothing.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ports = [p for p in list_serial_ports() if p["port"] != exclude]
        names = [port["port"] for port in ports]
        if preferred in names:
            return preferred
        espressif = [port["port"] for port in ports if looks_like_espressif(port)]
        if espressif:
            return espressif[0]
        time.sleep(0.5)
    return None


def wait_for_app_port(timeout: float = 20.0) -> str | None:
    """Wait for the running app's own USB CDC port to show up after a flash.

    Skips the ROM's USB-Serial-JTAG interface: that one belongs to the
    bootloader, so attaching a monitor to it would show nothing. A crashing app
    republishes its port on every boot, so the first sighting wins.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for port in list_serial_ports():
            if looks_like_espressif(port) and not looks_like_bootloader(port):
                return port["port"]
        time.sleep(0.4)
    return None


def remembered_port() -> str | None:
    """The port that last flashed successfully, if it is still connected.

    Returning None for a port that has gone away is the point: a remembered name
    is only useful if it still exists, and re-asking is better than failing
    against a stale one.
    """
    if not PORT_MEMORY.exists():
        return None
    saved = PORT_MEMORY.read_text().strip()
    if not saved:
        return None
    if saved in (port["port"] for port in list_serial_ports()):
        return saved
    return None


def remember_port(port: str) -> None:
    PORT_MEMORY.write_text(port + "\n")


def open_monitor(port: str, environment: str) -> None:
    info(f"Opening serial monitor on {port} (Ctrl+C to exit)")
    try:
        subprocess.run(
            [
                pio_executable(), "device", "monitor",
                "--project-dir", str(PROJECT_DIR),
                "--environment", environment,
                "--port", port,
            ],
            check=False,
        )
    except KeyboardInterrupt:
        pass


# --- artifacts --------------------------------------------------------------


def merge_artifacts(directory: Path) -> Path:
    """Concatenate the flash parts into a single image that is written at 0x0."""
    parts = []
    for name, offset in FLASH_LAYOUT:
        path = directory / name
        if not path.exists():
            fail(f"Missing build artifact: {path}")
        parts.append((offset, path.read_bytes()))

    size = max(offset + len(data) for offset, data in parts)
    image = bytearray(b"\xff" * size)
    for offset, data in parts:
        image[offset:offset + len(data)] = data

    merged = directory / MERGED_IMAGE
    merged.write_bytes(bytes(image))
    return merged


def git_commit(folder: Path = PROJECT_DIR) -> str:
    """Short commit a folder stands at, or "" outside a git checkout; "-dirty"
    after it when something in there is not committed."""
    try:
        result = subprocess.run(
            ["git", "-C", str(folder), "rev-parse", "--short", "HEAD"],
            check=True, capture_output=True, text=True,
        )
    except (subprocess.CalledProcessError, OSError):
        return ""
    dirty = subprocess.run(
        ["git", "-C", str(folder), "status", "--porcelain"],
        check=False, capture_output=True, text=True,
    ).stdout.strip()
    return result.stdout.strip() + ("-dirty" if dirty else "")


def write_manifest(directory: Path, build_id: str, environment: str) -> Path:
    manifest = {
        "build_id": build_id,
        **identity((directory / "firmware.bin").read_bytes()),
        "environment": environment,
        "commit": git_commit(),
        "anydeck_library": anydeck_library_version(environment),
        "arduino_core": arduino_core_version(),
        "chip": CHIP,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "merged_image": {"file": MERGED_IMAGE, "offset": "0x0"},
        "parts": [{"file": name, "offset": hex(offset)} for name, offset in FLASH_LAYOUT],
    }
    path = directory / MANIFEST_NAME
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    return path


def read_manifest(directory: Path) -> dict:
    path = directory / MANIFEST_NAME
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except ValueError:
        return {}
