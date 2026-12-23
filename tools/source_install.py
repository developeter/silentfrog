from __future__ import annotations

import argparse
import enum
import json
import os
import platform
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from stat import S_IXGRP, S_IXOTH, S_IXUSR

MIN_PYTHON = (3, 12)
MAX_PYTHON = (3, 15)
SUPPORTED_PYTHON_LABEL = "Python 3.12, 3.13, or 3.14"
_PEP621_PAREN_RE = re.compile(r"^([^\s(]+)\s*\(([^)]+)\)\s*$")
MACOS_PYTHON_CANDIDATES = (
    "python3.14",
    "python3.13",
    "python3.12",
    "/usr/local/bin/python3.14",
    "/opt/homebrew/bin/python3.14",
    "/Library/Frameworks/Python.framework/Versions/3.14/bin/python3",
    "/usr/local/bin/python3.13",
    "/opt/homebrew/bin/python3.13",
    "/Library/Frameworks/Python.framework/Versions/3.13/bin/python3",
    "/usr/local/bin/python3.12",
    "/opt/homebrew/bin/python3.12",
    "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3",
)
NON_MACOS_PYTHON_CANDIDATES = ("python3.14", "python3.13", "python3.12", "python3")

# Desktop extras bundled by a stock install so a fresh venv doesn't leave the
# GEO rendering checkboxes, "Connect Google..." button, and crawl charts
# greyed out (the reinstall regression this PR fixes). `stealth` and
# `embeddings` stay opt-in only: stealth pulls curl_cffi/scrapling, and
# embeddings drags the ~2 GB torch stack that most users never enable.
DEFAULT_EXTRAS: tuple[str, ...] = ("geo-render", "google", "charts")


@dataclass(frozen=True)
class InstallerPaths:
    root: Path
    venv_dir: Path
    python: Path
    launcher: Path


@dataclass(frozen=True)
class RuntimeRequirements:
    pip_args: tuple[str, ...]
    extras: tuple[str, ...] = ()


def _normalize_pep508(spec: str) -> str:
    stripped = spec.strip()
    match = _PEP621_PAREN_RE.match(stripped)
    if match is None:
        return stripped
    name, version = match.group(1), match.group(2).strip()
    return f"{name}{version}"


def _extra_specs(project: Mapping[str, object], extras: tuple[str, ...], pyproject: Path) -> list[str]:
    """Resolve each named extra to its normalized pip specs. Raises with the
    valid extra names (from this pyproject.toml, not just DEFAULT_EXTRAS) so
    a typo or a renamed extra fails loudly instead of silently installing
    the base set."""
    raw_available = project.get("optional-dependencies")
    available = raw_available if isinstance(raw_available, dict) else {}
    specs: list[str] = []
    for name in extras:
        if name not in available:
            valid = ", ".join(sorted(available)) or "(no extras defined)"
            raise RuntimeError(f"Unknown extra {name!r} in {pyproject}. Valid extras: {valid}")
        specs.extend(_normalize_pep508(str(spec)) for spec in available[name])
    return specs


def load_runtime_requirements(pyproject: Path, extras: tuple[str, ...] = DEFAULT_EXTRAS) -> RuntimeRequirements:
    if not pyproject.is_file():
        raise RuntimeError(f"pyproject.toml not found at {pyproject}")
    with pyproject.open("rb") as fh:
        data = tomllib.load(fh)
    project = data.get("project")
    if not isinstance(project, dict):
        raise RuntimeError(f"pyproject.toml has no [project] table: {pyproject}")
    raw_deps = project.get("dependencies")
    if not isinstance(raw_deps, list):
        raise RuntimeError(f"pyproject.toml has no [project].dependencies list: {pyproject}")
    normalized = [_normalize_pep508(str(spec)) for spec in raw_deps]
    normalized.extend(_extra_specs(project, extras, pyproject))
    return RuntimeRequirements(pip_args=tuple(normalized), extras=extras)


def resolve_extras(raw: str | None) -> tuple[str, ...]:
    """Turn the --extras CLI value into an extras tuple: omitted keeps the
    default desktop bundle, 'none' means base-only, otherwise a
    comma-separated list of extra names (e.g. to add 'stealth')."""
    if raw is None:
        return DEFAULT_EXTRAS
    stripped = raw.strip()
    if stripped.lower() == "none":
        return ()
    return tuple(part.strip() for part in stripped.split(",") if part.strip())


def is_windows(system_name: str | None = None) -> bool:
    return (system_name or platform.system()).lower().startswith("win")


def validate_python_version(version: tuple[int, int], system_name: str | None = None) -> str | None:
    if MIN_PYTHON <= version < MAX_PYTHON:
        return None
    found = ".".join(map(str, version))
    return f"{SUPPORTED_PYTHON_LABEL} is required. Found {found}."


def installer_paths(root: Path, system_name: str | None = None) -> InstallerPaths:
    venv_dir = root / ".venv"
    if is_windows(system_name):
        bin_dir = venv_dir / "Scripts"
        launcher = bin_dir / "silentfrog.exe"
        python = bin_dir / "python.exe"
    else:
        bin_dir = venv_dir / "bin"
        launcher = bin_dir / "silentfrog"
        python = bin_dir / "python"
    return InstallerPaths(root=root, venv_dir=venv_dir, python=python, launcher=launcher)


def desktop_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Desktop"


_LAUNCHER_SCRIPT_NAMES = (
    "run_silentfrog.bat",
    "run_silentfrog.sh",
    "install_silentfrog.bat",
    "install_silentfrog.sh",
    "install_silentfrog.command",
    "reinstall_silentfrog.sh",
    "reinstall_silentfrog.command",
    "uninstall_silentfrog.sh",
    "uninstall_silentfrog.command",
    "uninstall_silentfrog.bat",
)


def launcher_script_paths(root: Path) -> tuple[Path, ...]:
    return tuple(root / name for name in _LAUNCHER_SCRIPT_NAMES)


_PYTHON_ORG_FRAMEWORK_RE = re.compile(r"/Library/Frameworks/Python\.framework/Versions/(?P<minor>3\.\d+)/")


def detect_python_org_certificate_installer(python_exe: Path) -> Path | None:
    match = _PYTHON_ORG_FRAMEWORK_RE.search(str(python_exe))
    if match is None:
        return None
    candidate = Path(f"/Applications/Python {match.group('minor')}/Install Certificates.command")
    return candidate if candidate.is_file() else None


def run_certificate_installer(installer: Path) -> int:
    try:
        completed = subprocess.run(["/bin/sh", str(installer)], check=False)
    except OSError as exc:
        print(f"[install] Certificate installer could not be launched: {exc}")
        return 1
    return completed.returncode


def strip_quarantine(target: Path) -> int:
    if platform.system().lower() != "darwin":
        return 0
    try:
        completed = subprocess.run(
            ["xattr", "-dr", "com.apple.quarantine", str(target)],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return 0
    return completed.returncode


def app_data_dir(
    system_name: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    env_map = env if env is not None else os.environ
    override = env_map.get("SILENTFROG_DATA_DIR")
    if override:
        return Path(override)
    home_path = home or Path.home()
    name = (system_name or platform.system()).lower()
    if name.startswith("win"):
        base = env_map.get("LOCALAPPDATA") or str(home_path / "AppData" / "Local")
        return Path(base) / "Silentfrog"
    if name == "darwin":
        return home_path / "Library" / "Application Support" / "Silentfrog"
    xdg = env_map.get("XDG_DATA_HOME") or str(home_path / ".local" / "share")
    return Path(xdg) / "silentfrog"


@dataclass(frozen=True)
class UninstallTargets:
    root: Path
    venv_dir: Path
    desktop_lnk: Path
    desktop_command: Path
    launcher_scripts: tuple[Path, ...]
    user_data_dir: Path


def uninstall_targets(
    root: Path,
    system_name: str | None = None,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> UninstallTargets:
    paths = installer_paths(root, system_name)
    desktop = desktop_dir(home)
    return UninstallTargets(
        root=root,
        venv_dir=paths.venv_dir,
        desktop_lnk=desktop / "Silentfrog.lnk",
        desktop_command=desktop / "Silentfrog.command",
        launcher_scripts=launcher_script_paths(root),
        user_data_dir=app_data_dir(system_name=system_name, home=home, env=env),
    )


def install_plan(
    root: Path,
    interpreter: str,
    system_name: str | None = None,
    requirements: RuntimeRequirements | None = None,
) -> list[list[str]]:
    paths = installer_paths(root, system_name)
    if requirements is None:
        requirements = load_runtime_requirements(root / "pyproject.toml")
    # A git clone is the developer's copy: installed editable, the app runs
    # src/ directly and edits show up on restart. User installs have no .git
    # (same rule as updater.read_local_revision) and get a normal copy.
    source = ["--editable", "."] if (root / ".git").exists() else ["."]
    return [
        [interpreter, "-m", "venv", str(paths.venv_dir)],
        [str(paths.python), "-m", "pip", "install", "--upgrade", "pip", "setuptools", "wheel", "poetry-core"],
        [
            str(paths.python),
            "-m",
            "pip",
            "install",
            "--upgrade",
            # Prefer wheels for heavy desktop deps (PyQt / numpy / lxml /
            # Pillow) but allow source builds for pure-Python transitive
            # deps that don't ship wheels: `--only-binary=:all:` aborts
            # the entire install on the first one.
            "--prefer-binary",
            # Belt-and-braces: heavy compiled deps must stay wheel-only.
            "--only-binary=pyside6,qtpy,numpy,pandas,lxml,pillow,aiohttp",
            *requirements.pip_args,
        ],
        [str(paths.python), "-m", "pip", "install", "--upgrade", "--no-deps", "--no-build-isolation", *source],
        [
            str(paths.python),
            "-c",
            "import importlib.resources as r; p = r.files('silentfrog').joinpath('assets/icon.png'); assert p.is_file(), p",
        ],
    ]


def post_install_plan(root: Path, requirements: RuntimeRequirements, system_name: str | None = None) -> list[list[str]]:
    """Best-effort steps that run after install_plan()'s fail-hard commands.
    Currently just the Chromium download Playwright needs for the GEO
    rendering checks (SSR parity, per-bot SSR, JS-rendered links,
    accessibility audit) when geo-render was selected. Kept out of
    install_plan() and run separately so a blocked/slow browser download
    (proxies, disk space, offline CI) never fails the install itself."""
    if "geo-render" not in requirements.extras:
        return []
    paths = installer_paths(root, system_name)
    return [[str(paths.python), "-m", "playwright", "install", "chromium"]]


def render_run_bat() -> str:
    return (
        "\n".join(
            [
                "@echo off",
                "REM Launch Silentfrog from the local .venv when available.",
                "REM Falls back to Poetry for developers.",
                "",
                "setlocal",
                "pushd %~dp0",
                'set "QT_API=pyside6"',
                'set "LAUNCHER=%~dp0.venv\\Scripts\\silentfrog.exe"',
                'if exist "%LAUNCHER%" (',
                "  REM Windowed gui-script exe: launch detached so this",
                "  REM console does not linger for the whole session.",
                '  start "" "%LAUNCHER%" %*',
                "  popd",
                "  exit /b 0",
                ")",
                "REM Developer fallback: keep the console open so errors",
                "REM from the poetry-run session stay visible.",
                "poetry run silentfrog %*",
                "echo.",
                "echo Silentfrog exited. Press any key to close this window.",
                "pause >nul",
                "popd",
            ]
        )
        + "\n"
    )


def render_run_sh() -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                "# Launch Silentfrog from the local .venv when available.",
                "# Falls back to Poetry for developers.",
                "",
                "set -eu",
                'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)',
                'cd "$script_dir"',
                'export QT_API="${QT_API:-pyside6}"',
                "",
                'launcher="$script_dir/.venv/bin/silentfrog"',
                'if [ -x "$launcher" ]; then',
                '  exec "$launcher" "$@"',
                "fi",
                "",
                'exec poetry run silentfrog "$@"',
            ]
        )
        + "\n"
    )


def render_desktop_command_launcher(root: Path) -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                f"cd {json.dumps(str(root))}",
                f'exec {json.dumps(str(root / "run_silentfrog.sh"))} "$@"',
            ]
        )
        + "\n"
    )


# macOS .app bundle scaffolding. A native bundle is the only way to
# get the menu bar to read "Silentfrog" instead of "Python" (macOS reads
# the app menu name from CFBundleName in Info.plist; without a bundle it
# falls back to the process name, which is the Python interpreter). The
# bundle also removes the Terminal popup that a .command would open.


def render_macos_app_info_plist(version: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n'
        "<dict>\n"
        "    <key>CFBundleName</key>\n"
        "    <string>Silentfrog</string>\n"
        "    <key>CFBundleDisplayName</key>\n"
        "    <string>Silentfrog</string>\n"
        "    <key>CFBundleIdentifier</key>\n"
        "    <string>com.silentfrog.app</string>\n"
        f"    <key>CFBundleVersion</key>\n"
        f"    <string>{version}</string>\n"
        f"    <key>CFBundleShortVersionString</key>\n"
        f"    <string>{version}</string>\n"
        "    <key>CFBundleExecutable</key>\n"
        "    <string>Silentfrog</string>\n"
        "    <key>CFBundleIconFile</key>\n"
        "    <string>icon.icns</string>\n"
        "    <key>CFBundlePackageType</key>\n"
        "    <string>APPL</string>\n"
        "    <key>LSMinimumSystemVersion</key>\n"
        "    <string>11.0</string>\n"
        "    <key>NSHighResolutionCapable</key>\n"
        "    <true/>\n"
        "    <key>LSArchitecturePriority</key>\n"
        "    <array>\n"
        "        <string>arm64</string>\n"
        "        <string>x86_64</string>\n"
        "    </array>\n"
        "</dict>\n"
        "</plist>\n"
    )


def render_macos_app_launcher() -> str:
    # LaunchServices selects Rosetta (x86_64) when launching a shell-script
    # bundle on Apple Silicon, which then can't load the arm64 wheels we
    # installed (numpy, lxml, etc. crash with "incompatible architecture").
    # Detect Apple Silicon hardware via sysctl — independent of the
    # Rosetta-masked uname output — and re-exec under `arch -arm64`.
    # Intel Macs (hw.optional.arm64 = 0) keep the native x86_64 path.
    return (
        "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                'DIR="$(cd "$(dirname "$0")" && pwd)"',
                'ROOT="$(cd "$DIR/../../.." && pwd)"',
                'export QT_API="${QT_API:-pyside6}"',
                'if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || echo 0)" = "1" ]; then',
                '    exec /usr/bin/arch -arm64 "$ROOT/.venv/bin/silentfrog" "$@"',
                "fi",
                'exec "$ROOT/.venv/bin/silentfrog" "$@"',
            ]
        )
        + "\n"
    )


def project_version(pyproject: Path | None = None) -> str:
    """Read [project].version from pyproject.toml; fallback to '0.0.0'.

    Kept as a small helper rather than importing from tools.package_app so
    source_install stays self-contained even on installs where the
    packaging tooling has been pruned.
    """
    path = pyproject or (Path(__file__).resolve().parents[1] / "pyproject.toml")
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError):
        return "0.0.0"
    project = data.get("project") if isinstance(data, dict) else None
    version = project.get("version") if isinstance(project, dict) else None
    return version if isinstance(version, str) and version else "0.0.0"


def create_macos_app_bundle(root: Path, icon_source: Path | None = None) -> Path:
    """Build (or refresh) ``<root>/Silentfrog.app`` as a native macOS bundle.

    Returns the path to the bundle root. Idempotent: safe to re-run.
    """
    bundle = root / "Silentfrog.app"
    contents = bundle / "Contents"
    macos_dir = contents / "MacOS"
    resources = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)
    info_plist = contents / "Info.plist"
    info_plist.write_text(render_macos_app_info_plist(project_version()), encoding="utf-8")
    launcher = macos_dir / "Silentfrog"
    _write_file(launcher, render_macos_app_launcher(), executable=True)
    icon_src = icon_source or (root / "src" / "silentfrog" / "assets" / "icon.icns")
    icon_dest = resources / "icon.icns"
    if icon_src.is_file():
        import shutil

        shutil.copyfile(icon_src, icon_dest)
    return bundle


def windows_shortcut_command(root: Path, shortcut_path: Path) -> list[str]:
    # Target the venv's gui-script wrapper directly. `run_silentfrog.bat`
    # would do the same thing semantically but it forces a `cmd` window
    # to flash on every launch; the .exe wrapper (gui-script flavour
    # since the `[project.gui-scripts]` move in pyproject.toml) has no
    # console attached and double-click is silent. The .bat sticks
    # around as a terminal-friendly debug entry point.
    target = root / ".venv" / "Scripts" / "silentfrog.exe"
    icon = root / "src" / "silentfrog" / "assets" / "icon.ico"
    script = "\n".join(
        [
            "$shell = New-Object -ComObject WScript.Shell",
            f"$shortcut = $shell.CreateShortcut({json.dumps(str(shortcut_path))})",
            f"$shortcut.TargetPath = {json.dumps(str(target))}",
            f"$shortcut.WorkingDirectory = {json.dumps(str(root))}",
            f"$shortcut.IconLocation = {json.dumps(str(icon))}",
            "$shortcut.Save()",
        ]
    )
    return ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script]


_BAT_DONE_HINTS = {
    "install": "You can close this window and start Silentfrog from the Desktop shortcut.",
    "uninstall": "You can close this window.",
}


def _bat_footer_lines(noun: str, rc: str, indent: str = "") -> list[str]:
    """Footer shared by the install/uninstall .bat files: report the outcome,
    keep the window open (double-click would otherwise close it before the
    user can read anything), then exit with the preserved exit code.
    ``SILENTFROG_NO_PAUSE`` / ``CI`` skip the pause so automation never hangs.
    """
    lines = [
        "echo.",
        f'if "{rc}"=="0" (',
        f"  echo Silentfrog {noun} finished. {_BAT_DONE_HINTS[noun]}",
        ") else (",
        f"  echo Silentfrog {noun} FAILED ^(exit code {rc}^). Scroll up for the [{noun}] error above.",
        ")",
        "if not defined SILENTFROG_NO_PAUSE if not defined CI pause",
        "popd",
        f"exit /b {rc}",
    ]
    return [indent + line for line in lines]


def render_install_bat() -> str:
    return (
        "\n".join(
            [
                "@echo off",
                "setlocal",
                "pushd %~dp0",
                "where py >nul 2>nul",
                "if %errorlevel%==0 (",
                "  py -3 install_silentfrog.py %*",
                ") else (",
                "  python install_silentfrog.py %*",
                ")",
                'set "SF_RC=%errorlevel%"',
                *_bat_footer_lines("install", "%SF_RC%"),
            ]
        )
        + "\n"
    )


def render_install_sh() -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)',
                'cd "$script_dir"',
                *_macos_python_selector_lines(),
                'exec "$silentfrog_python" install_silentfrog.py "$@"',
            ]
        )
        + "\n"
    )


def render_install_command() -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)',
                'cd "$script_dir"',
                'xattr -dr com.apple.quarantine "$script_dir" >/dev/null 2>&1 || true',
                'echo "Installing Silentfrog..."',
                '"$script_dir/install_silentfrog.sh" "$@"',
                "status=$?",
                'echo ""',
                'if [ "$status" -eq 0 ]; then',
                '  echo "Silentfrog installed. You can now use the Desktop launcher or run_silentfrog.sh."',
                "else",
                '  echo "Silentfrog installation failed with exit code $status."',
                "fi",
                'echo "Press Return to close this window."',
                "read -r _",
                'exit "$status"',
            ]
        )
        + "\n"
    )


def render_reinstall_sh() -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)',
                'cd "$script_dir"',
                *_macos_python_selector_lines(),
                'exec "$silentfrog_python" install_silentfrog.py --recreate-venv "$@"',
            ]
        )
        + "\n"
    )


def render_reinstall_command() -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)',
                'cd "$script_dir"',
                'xattr -dr com.apple.quarantine "$script_dir" >/dev/null 2>&1 || true',
                'echo "Reinstalling Silentfrog with a fresh local .venv..."',
                '"$script_dir/reinstall_silentfrog.sh" "$@"',
                "status=$?",
                'echo ""',
                'if [ "$status" -eq 0 ]; then',
                '  echo "Silentfrog reinstalled. You can now use the Desktop launcher or run_silentfrog.sh."',
                "else",
                '  echo "Silentfrog reinstall failed with exit code $status."',
                "fi",
                'echo "Press Return to close this window."',
                "read -r _",
                'exit "$status"',
            ]
        )
        + "\n"
    )


def render_uninstall_sh() -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                "set -eu",
                'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)',
                'cd "$script_dir"',
                *_macos_python_selector_lines(),
                'exec "$silentfrog_python" -m tools.source_uninstall "$@"',
            ]
        )
        + "\n"
    )


def render_uninstall_command() -> str:
    return (
        "\n".join(
            [
                "#!/bin/sh",
                'script_dir=$(CDPATH= cd "$(dirname "$0")" && pwd)',
                'cd "$script_dir"',
                'echo "Uninstalling Silentfrog..."',
                '"$script_dir/uninstall_silentfrog.sh" "$@"',
                "status=$?",
                'echo ""',
                'if [ "$status" -eq 0 ]; then',
                '  echo "Silentfrog uninstalled. Local crawl history was preserved unless --purge was used."',
                "else",
                '  echo "Silentfrog uninstall failed with exit code $status."',
                "fi",
                'echo "Press Return to close this window."',
                "read -r _",
                'exit "$status"',
            ]
        )
        + "\n"
    )


def render_uninstall_bat() -> str:
    # cmd re-reads a running batch file from disk, and a deleted one makes it
    # print "batch file cannot be found" and return 1 whatever the Python exit
    # code was. So the uninstaller is told to leave this file in place
    # (--keep-launcher); the footer then reports the real exit code. The body
    # stays one parenthesised block (parsed once) with delayed expansion.
    return (
        "\n".join(
            [
                "@echo off",
                "setlocal EnableDelayedExpansion",
                "pushd %~dp0",
                "(",
                "  where py >nul 2>nul",
                "  if !errorlevel!==0 (",
                "    py -3 -m tools.source_uninstall --keep-launcher uninstall_silentfrog.bat %*",
                "  ) else (",
                "    python -m tools.source_uninstall --keep-launcher uninstall_silentfrog.bat %*",
                "  )",
                '  set "SF_RC=!errorlevel!"',
                *_bat_footer_lines("uninstall", "!SF_RC!", indent="  "),
                ")",
            ]
        )
        + "\n"
    )


def _macos_python_selector_lines() -> list[str]:
    return [
        'silentfrog_python=""',
        "try_silentfrog_python() {",
        "  candidate=$1",
        '  [ -n "$candidate" ] || return 1',
        '  if command -v "$candidate" >/dev/null 2>&1; then',
        '    version=$("$candidate" -c \'import sys; print("%d.%d" % sys.version_info[:2])\' 2>/dev/null || true)',
        '    case "$version" in',
        "      3.12|3.13|3.14)",
        '        silentfrog_python="$candidate"',
        "        return 0",
        "        ;;",
        "    esac",
        "  fi",
        "  return 1",
        "}",
        'if [ -n "${SILENTFROG_PYTHON:-}" ]; then',
        '  try_silentfrog_python "$SILENTFROG_PYTHON" || true',
        "fi",
        'if [ -z "$silentfrog_python" ] && [ "$(uname -s)" = "Darwin" ]; then',
        _shell_candidate_loop(MACOS_PYTHON_CANDIDATES),
        '    try_silentfrog_python "$candidate" && break',
        "  done",
        "fi",
        'if [ -z "$silentfrog_python" ] && [ "$(uname -s)" != "Darwin" ]; then',
        _shell_candidate_loop(NON_MACOS_PYTHON_CANDIDATES),
        '    try_silentfrog_python "$candidate" && break',
        "  done",
        "fi",
        'if [ -z "$silentfrog_python" ]; then',
        '  echo "[install] Python 3.12, 3.13, or 3.14 was not found."',
        '  echo "[install] Install one supported Python version, then run this installer again."',
        "  exit 1",
        "fi",
    ]


def _shell_candidate_loop(candidates: tuple[str, ...]) -> str:
    return f"  for candidate in {' '.join(candidates)}; do"


def _launcher_newline(path: Path) -> str:
    """cmd.exe batch files need CRLF (label/goto parsing is unreliable with
    LF); shell and .command launchers must stay LF."""
    return "\r\n" if path.suffix.lower() == ".bat" else "\n"


def _write_file(path: Path, content: str, executable: bool = False) -> None:
    path.write_text(content, encoding="utf-8", newline=_launcher_newline(path))
    if executable:
        current = path.stat().st_mode
        path.chmod(current | S_IXUSR | S_IXGRP | S_IXOTH)


def write_launchers(root: Path) -> None:
    _write_file(root / "run_silentfrog.bat", render_run_bat())
    _write_file(root / "run_silentfrog.sh", render_run_sh(), executable=True)
    _write_file(root / "install_silentfrog.bat", render_install_bat())
    _write_file(root / "install_silentfrog.sh", render_install_sh(), executable=True)
    _write_file(root / "install_silentfrog.command", render_install_command(), executable=True)
    _write_file(root / "reinstall_silentfrog.sh", render_reinstall_sh(), executable=True)
    _write_file(root / "reinstall_silentfrog.command", render_reinstall_command(), executable=True)
    _write_file(root / "uninstall_silentfrog.sh", render_uninstall_sh(), executable=True)
    _write_file(root / "uninstall_silentfrog.command", render_uninstall_command(), executable=True)
    _write_file(root / "uninstall_silentfrog.bat", render_uninstall_bat())


def create_desktop_launcher(root: Path, system_name: str | None = None, home: Path | None = None) -> Path | None:
    desktop = desktop_dir(home)
    desktop.mkdir(parents=True, exist_ok=True)
    if is_windows(system_name):
        shortcut = desktop / "Silentfrog.lnk"
        subprocess.run(windows_shortcut_command(root, shortcut), check=True)
        return shortcut

    # macOS: build a native .app bundle inside the install dir so the
    # menu bar reads "Silentfrog" (from CFBundleName) instead of the
    # interpreter name "Python", and so double-click no longer spawns a
    # Terminal window. Drop a Desktop symlink pointing at it. Keep
    # Silentfrog.command around as a terminal-friendly debug entry.
    real_launcher = root / "Silentfrog.command"
    _write_file(real_launcher, render_desktop_command_launcher(root), executable=True)
    bundle = create_macos_app_bundle(root)
    desktop_link = desktop / "Silentfrog.app"
    if desktop_link.is_symlink() or desktop_link.exists():
        if desktop_link.is_symlink() or desktop_link.is_file():
            desktop_link.unlink()
        else:
            import shutil

            shutil.rmtree(desktop_link)
    desktop_link.symlink_to(bundle)
    # The pre-bundle install layout dropped a Silentfrog.command symlink
    # on the Desktop. Tidy it up so users see exactly one Silentfrog
    # entry on their Desktop after the upgrade.
    stale_command = desktop / "Silentfrog.command"
    if stale_command.is_symlink() or stale_command.is_file():
        stale_command.unlink()
    return desktop_link


def _run(command: Iterable[str], cwd: Path) -> None:
    printable = " ".join(command)
    print(f"[install] {printable}")
    subprocess.run(list(command), cwd=str(cwd), check=True)


def _is_dependency_wheel_preflight(command: list[str]) -> bool:
    # Matches both the legacy `--only-binary=:all:` form and the v1.1
    # `--prefer-binary` + targeted `--only-binary=<heavy-deps>` form
    # introduced after a wheel-less pure-Python transitive broke CI.
    return "--prefer-binary" in command or "--only-binary=:all:" in command


def _print_dependency_wheel_failure() -> None:
    print("[install] Dependency wheel preflight failed.")
    print("[install] Silentfrog requires binary wheels for Python 3.12, 3.13, or 3.14 on your OS/CPU.")
    print("[install] This source installer does not compile desktop dependencies from source.")
    print("[install] Use a packaged Silentfrog app, or try another supported Python version.")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Install Silentfrog from source into a local .venv")
    parser.add_argument(
        "--recreate-venv", action="store_true", help="Delete and recreate the local .venv before installing"
    )
    parser.add_argument(
        "--revision",
        default=None,
        help=(
            "Commit sha to record in .silentfrog_revision for the in-app "
            "updater. Set by the bootstrap script; omit for dev clones."
        ),
    )
    parser.add_argument(
        "--extras",
        default=None,
        help=(
            "Comma-separated optional extras to bundle "
            f"(default: {','.join(DEFAULT_EXTRAS)}). Use 'none' for a "
            "base-only install, or add e.g. 'stealth' or 'embeddings' to "
            "the list to opt into those heavier extras."
        ),
    )
    return parser.parse_args(argv)


class ChromiumStatus(enum.Enum):
    """Outcome of the best-effort Chromium download, reported in the summary."""

    OK = "ok"
    FAILED = "failed"
    NOT_REQUESTED = "not requested"


@dataclass(frozen=True)
class InstallSummary:
    version: str
    venv_dir: Path
    python: Path
    extras: tuple[str, ...]
    chromium: ChromiumStatus
    launcher: Path | None
    run_hint: str


# One human label per install_plan() command, in plan order (kept in sync by
# test_step_labels_cover_install_plan).
_STEP_LABELS: tuple[str, ...] = (
    "creating .venv",
    "upgrading pip",
    "installing dependencies - this can take a few minutes",
    "installing Silentfrog",
    "verifying assets",
)


def step_label(index: int, total: int) -> str:
    """Progress line for the 1-based install step ``index`` of ``total``."""
    label = _STEP_LABELS[index - 1] if 0 < index <= len(_STEP_LABELS) else "running command"
    return f"[install] Step {index}/{total}: {label}"


def _chromium_line(summary: InstallSummary) -> str:
    remedy = f"FAILED - run: {summary.python} -m playwright install chromium"
    lines = {
        ChromiumStatus.OK: "OK",
        ChromiumStatus.FAILED: remedy,
        ChromiumStatus.NOT_REQUESTED: "not requested",
    }
    return f"Chromium for GEO rendering checks: {lines[summary.chromium]}"


def render_install_summary(summary: InstallSummary) -> list[str]:
    """Final block printed by main(); pure so it is unit-testable."""
    launcher = str(summary.launcher) if summary.launcher is not None else "not created"
    body = [
        f"Silentfrog {summary.version} installed in {summary.venv_dir}",
        f"Optional extras: {', '.join(summary.extras) if summary.extras else 'none'}",
        _chromium_line(summary),
        f"Desktop launcher: {launcher}",
        f"Start Silentfrog from the Desktop launcher or with: {summary.run_hint}",
    ]
    banner = "==================== Install complete ===================="
    return [f"[install] {line}" for line in (banner, *body)]


def _fail(reason: str, code: int = 1) -> int:
    print(f"[install] Install FAILED: {reason}")
    return code


def _run_step(command: list[str], root: Path) -> None:
    try:
        _run(command, root)
    except subprocess.CalledProcessError:
        if _is_dependency_wheel_preflight(command):
            _print_dependency_wheel_failure()
        raise


def _run_install_plan(root: Path, plan: list[list[str]]) -> None:
    for index, command in enumerate(plan, start=1):
        print(step_label(index, len(plan)))
        _run_step(command, root)


def _install_launchers(root: Path) -> Path | None:
    write_launchers(root)
    try:
        return create_desktop_launcher(root)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"[install] Desktop launcher not created: {exc}")
        return None


def _prepare_install(args: argparse.Namespace) -> tuple[Path, tuple[str, ...], RuntimeRequirements] | int:
    version_error = validate_python_version((sys.version_info.major, sys.version_info.minor), platform.system())
    if version_error:
        print(f"[install] {version_error}")
        return _fail("install Python 3.12, 3.13, or 3.14, then run this command again.")

    root = Path(__file__).resolve().parents[1]
    if not (root / "pyproject.toml").exists():
        return _fail("pyproject.toml not found. Run this script from the project root copy.")

    extras = resolve_extras(args.extras)
    print(f"[install] Optional extras: {', '.join(extras) if extras else 'none'}")
    try:
        requirements = load_runtime_requirements(root / "pyproject.toml", extras=extras)
    except RuntimeError as exc:
        return _fail(str(exc))
    return root, extras, requirements


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    prepared = _prepare_install(args)
    if isinstance(prepared, int):
        return prepared
    root, extras, requirements = prepared

    paths = installer_paths(root)
    if args.recreate_venv and paths.venv_dir.exists():
        import shutil

        print(f"[install] Removing {paths.venv_dir}")
        shutil.rmtree(paths.venv_dir)

    try:
        _run_install_plan(root, install_plan(root, sys.executable, requirements=requirements))
        launcher_path = _install_launchers(root)
    except subprocess.CalledProcessError as exc:
        return _fail(f"command exited with code {exc.returncode}.", exc.returncode or 1)

    chromium = _run_chromium_post_step(root, requirements, paths)
    _post_install_macos_helpers(root, paths.python)
    if args.revision:
        _persist_revision(root, args.revision)
    summary = InstallSummary(
        version=project_version(root / "pyproject.toml"),
        venv_dir=paths.venv_dir,
        python=paths.python,
        extras=extras,
        chromium=chromium,
        launcher=launcher_path,
        run_hint="run_silentfrog.bat" if is_windows() else "./run_silentfrog.sh",
    )
    print("\n".join(render_install_summary(summary)))
    return 0


def _run_chromium_post_step(root: Path, requirements: RuntimeRequirements, paths: InstallerPaths) -> ChromiumStatus:
    plan = post_install_plan(root, requirements)
    if not plan:
        return ChromiumStatus.NOT_REQUESTED
    print("[install] Downloading Chromium for GEO rendering checks - this can take a few minutes")
    for command in plan:
        try:
            _run(command, root)
        except subprocess.CalledProcessError:
            print("[install] Chromium download for GEO rendering checks failed (network, proxy, or disk space).")
            print("[install] The install itself is fine; the exact command to retry is shown in the summary below.")
            return ChromiumStatus.FAILED
    return ChromiumStatus.OK


REVISION_FILE_NAME = ".silentfrog_revision"


def _persist_revision(root: Path, revision: str) -> None:
    # The installer runs under the user's host Python before .venv is
    # populated, so we cannot import silentfrog itself. Write the file
    # directly; src/silentfrog/updater.py knows the same filename.
    path = root / REVISION_FILE_NAME
    path.write_text(revision.strip() + os.linesep, encoding="utf-8")
    print(f"[install] Recorded revision {revision[:7]} in {path.name}")


def _post_install_macos_helpers(root: Path, venv_python: Path) -> None:
    if platform.system().lower() != "darwin":
        return
    strip_quarantine(root)
    installer = detect_python_org_certificate_installer(venv_python)
    if installer is None:
        return
    print(f"[install] Running macOS certificate helper: {installer}")
    status = run_certificate_installer(installer)
    if status:
        print(f"[install] Certificate helper exited with code {status}. If HTTPS fetches fail later, run it manually.")


if __name__ == "__main__":
    raise SystemExit(main())
