"""
Facts for corepack, the package manager manager node ships with.
See https://github.com/nodejs/corepack

corepack keeps its state under the folder ``COREPACK_HOME`` points at, defaulting
to ``$XDG_CACHE_HOME/node/corepack`` (or ``~/.cache/node/corepack``): the package
manager versions it downloaded live in ``v1/<name>/<version>``, and the version it
runs outside a project pinning its own is recorded in ``lastKnownGood.json``.
"""

from __future__ import annotations

import json

from typing_extensions import override

from pyinfra import logger
from pyinfra.api import FactBase, QuoteString, StringCommand

from .util.packaging import PackageVersionDict

COREPACK_CMD = "corepack"

# The package managers corepack supports, each mapped to the shim binaries
# ``corepack enable`` creates for it.
PACKAGE_MANAGER_BINARIES: dict[str, tuple[str, ...]] = {
    "npm": ("npm", "npx"),
    "pnpm": ("pnpm", "pnpx"),
    "yarn": ("yarn", "yarnpkg"),
}

# What ``corepack enable``/``corepack disable`` cover when passed no names - npm is
# left out, as shimming it would replace the copy node ships.
DEFAULT_PACKAGE_MANAGERS = ("pnpm", "yarn")

# Mirrors corepack's own ``getCorepackHomeFolder()``, minus its Windows branch.
COREPACK_HOME = "${COREPACK_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/node/corepack}"

# Where, inside the corepack home folder, the two bits of state live.
LAST_KNOWN_GOOD_FILE = "lastKnownGood.json"
INSTALL_FOLDER = "v1"

# Walking the known shim names beats globbing the install directory, which is
# usually a full ``bin`` folder.
_SHIM_LOOP = (
    "for shim in "
    + " ".join(
        sorted({binary for binaries in PACKAGE_MANAGER_BINARIES.values() for binary in binaries})
    )
    + '; do if test -L "$install_directory/$shim"; then '
    'case "$(readlink "$install_directory/$shim")" in '
    '*/corepack/dist/*.js) echo "$shim" ;; '
    "esac; fi; done"
)


class CorepackVersion(FactBase[str]):
    """
    Returns the version of corepack installed:

    .. code:: python

        "0.36.0"
    """

    @override
    @staticmethod
    def default() -> str:
        return ""

    @override
    def requires_command(self) -> str:
        return COREPACK_CMD

    @override
    def command(self) -> str:
        return f"{COREPACK_CMD} --version"

    @override
    def process(self, output: list[str]) -> str:
        return "".join(output).strip()


class CorepackPackages(FactBase[PackageVersionDict]):
    """
    Returns a dict of the package managers corepack has installed system wide:

    .. code:: python

        {
            "pnpm": {"10.15.1"},
        }

    These are the versions ``corepack install --global`` recorded in
    ``lastKnownGood.json``, the ones corepack runs outside a project pinning its own
    ``packageManager``. The integrity hash corepack stores alongside each version is
    stripped.
    """

    @override
    @staticmethod
    def default() -> PackageVersionDict:
        return {}

    @override
    def requires_command(self) -> str:
        return COREPACK_CMD

    @override
    def command(self) -> StringCommand:
        # A fact command that fails fails the host, so guard the file - corepack
        # only writes it once a package manager has been installed globally.
        return StringCommand(
            f'corepack_home="{COREPACK_HOME}";',
            f'! test -e "$corepack_home/{LAST_KNOWN_GOOD_FILE}"',
            "||",
            f'cat "$corepack_home/{LAST_KNOWN_GOOD_FILE}"',
        )

    @override
    def process(self, output: list[str]) -> PackageVersionDict:
        if not output:
            return {}

        try:
            last_known_good = json.loads("\n".join(output))
        except json.JSONDecodeError:
            logger.warning(f"{self.name}: could not parse corepack JSON output: {output}")
            return {}

        if not isinstance(last_known_good, dict):
            logger.warning(f"{self.name}: unexpected corepack JSON output: {output}")
            return {}

        packages: PackageVersionDict = {}

        for name, reference in last_known_good.items():
            # corepack ignores any entry whose value isn't a string, so do the same.
            if not isinstance(reference, str):
                continue
            # A reference is `<version>+<integrity hash>`, or older ones the version alone.
            packages[name] = {reference.split("+", 1)[0]}

        return packages


class CorepackShims(FactBase[list[str]]):
    """
    Returns the corepack shims found in the install directory:

    .. code:: python

        ["pnpm", "pnpx", "yarn", "yarnpkg"]

    Only symlinks into corepack's own ``dist`` folder count, so the ``npm`` node
    ships is not mistaken for the shim ``corepack enable npm`` writes over it.
    """

    @override
    @staticmethod
    def default() -> list[str]:
        return []

    @override
    def requires_command(self, install_directory: str | None = None) -> str:
        return COREPACK_CMD

    @override
    def command(self, install_directory: str | None = None) -> StringCommand:
        if install_directory is None:
            # Where `corepack enable` puts the shims when not told otherwise.
            assignment: str | StringCommand = (
                'install_directory="$(dirname "$(command -v corepack)")";'
            )
        else:
            assignment = StringCommand(
                "install_directory=",
                QuoteString(install_directory),
                ";",
                _separator="",
            )

        return StringCommand(assignment, _SHIM_LOOP)

    @override
    def process(self, output: list[str]) -> list[str]:
        return [line.strip() for line in output if line.strip()]
