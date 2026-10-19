"""
Manage corepack, the package manager manager node ships with.
See https://github.com/nodejs/corepack

corepack splits what other package managers do in one: ``corepack.packages``
installs package manager versions and picks the default one, while
``corepack.enable`` puts their shims on ``$PATH``.
"""

from __future__ import annotations

from pyinfra import host
from pyinfra.api import OperationError, QuoteString, StringCommand, operation
from pyinfra.facts.corepack import (
    COREPACK_CMD,
    COREPACK_HOME,
    DEFAULT_PACKAGE_MANAGERS,
    INSTALL_FOLDER,
    LAST_KNOWN_GOOD_FILE,
    PACKAGE_MANAGER_BINARIES,
    CorepackPackages,
    CorepackShims,
)

from .util.packaging import PkgInfo, ensure_packages

# corepack has no uninstall command, so removing a package manager means dropping the
# default version it recorded and deleting the versions it cached. node - which ships
# corepack, so it is always around - rewrites `lastKnownGood.json` rather than the
# shell, leaving the integrity hashes of the package managers kept behind intact.
REMOVE_SCRIPT = " ".join(
    (
        'const fs = require("fs"), [home, ...names] = process.argv.slice(1);',
        f'const file = home + "/{LAST_KNOWN_GOOD_FILE}";',
        f'const cache = home + "/{INSTALL_FOLDER}/";',
        "let defaults;",
        'try { defaults = JSON.parse(fs.readFileSync(file, "utf8")); } catch {}',
        'if (typeof defaults !== "object" || defaults === null) defaults = {};',
        "let changed = false;",
        "for (const name of names) {",
        "if (name in defaults) { delete defaults[name]; changed = true; }",
        "fs.rmSync(cache + name, { recursive: true, force: true });",
        "}",
        'if (changed) fs.writeFileSync(file, JSON.stringify(defaults, null, 2) + "\\n");',
    )
)


def _parse_package(package: str) -> PkgInfo:
    """
    Split a ``<name>[@<version>]`` corepack spec into its name and version.

    ``latest`` is the dist-tag corepack resolves a bare name to, so it counts as no
    version - which keeps ``<pkg>@latest`` idempotent.
    """

    name, _, version = package.partition("@")
    return PkgInfo(name, "" if version == "latest" else version, "@", "")


def _drop_version(name: str, operator: str, version: str) -> str:
    """
    Render a package manager as its bare name - removing one takes no version, it
    clears whichever the host has.
    """

    return name


def _check_package_managers(names: list[str]) -> None:
    """Reject anything corepack has no support for, rather than let it fail remotely."""

    unsupported = [name for name in names if name not in PACKAGE_MANAGER_BINARIES]
    if unsupported:
        raise OperationError(
            "corepack does not manage {}, expected one of: {}".format(
                ", ".join(unsupported),
                ", ".join(sorted(PACKAGE_MANAGER_BINARIES)),
            )
        )


@operation()
def packages(
    packages: str | list[str] | None = None,
    present: bool = True,
    latest: bool = False,
):
    """
    Install/remove/update the package managers corepack manages.

    + packages: list of package managers to ensure, each ``npm``, ``pnpm`` or ``yarn``
    + present: whether the package managers should be present
    + latest: whether to upgrade package managers without a specified version

    Versions:
        Pin like corepack: ``<pkg>@<version>``. Only exact versions are compared
        against the installed ones, so ranges and dist-tags (eg ``pnpm@^10``)
        re-apply on every run.

    Note:
        Installing downloads the package manager and makes it the version corepack
        runs outside a project pinning its own ``packageManager``; it does not put
        the package manager on ``$PATH``, which is what ``corepack.enable`` does.
        corepack has no uninstall command, so removing drops that default and
        deletes the versions corepack cached for the package manager.
        ``latest=True`` re-resolves the package managers pinned to no version, and
        with nothing local to compare the newest release against it always reports
        as changed.

    **Example:**

    .. code:: python

        corepack.packages(
            name="Install pnpm 10.15.1 system wide",
            packages=["pnpm@10.15.1"],
            _sudo=True,
        )
    """

    if packages is None:
        return
    if isinstance(packages, str):
        packages = [packages]

    package_infos = [_parse_package(package) for package in packages]
    _check_package_managers([info.name for info in package_infos])

    if not present:
        # The version still has to match what's installed, just not appear in the command.
        package_infos = [info._replace(inst_vers_format_fn=_drop_version) for info in package_infos]

    # `corepack install --global <pkg>` resolves the newest release, so the same
    # command upgrades the package managers pinned to no version.
    install_command = StringCommand(COREPACK_CMD, "install", "--global")

    yield from ensure_packages(
        host,
        package_infos,
        host.get_fact(CorepackPackages),
        present,
        install_command=install_command,
        uninstall_command=StringCommand(
            "node",
            "-e",
            QuoteString(REMOVE_SCRIPT),
            f'"{COREPACK_HOME}"',
        ),
        upgrade_command=install_command,
        latest=latest,
    )


@operation()
def enable(
    enabled: bool = True,
    packages: str | list[str] | None = None,
    install_directory: str | None = None,
):
    """
    Add/remove the corepack shims that put package managers on ``$PATH``.

    + enabled: whether the shims should be installed
    + packages: package manager(s) to shim, defaults to ``pnpm`` and ``yarn``
    + install_directory: where the shims live, defaults to the directory ``corepack``
      itself is in

    Note:
        Enabling only creates the shims - the package manager behind one is
        downloaded the first time it runs, at the version the project it runs in
        pins or the one ``corepack.packages`` installed. Shimming ``npm`` replaces
        the copy node ships, which is why corepack leaves it out by default.

    **Example:**

    .. code:: python

        corepack.enable(
            name="Enable the pnpm and yarn shims",
            _sudo=True,
        )
    """

    if isinstance(packages, str):
        packages = [packages]

    # Dedupe rather than ask corepack for - and check - the same shims twice.
    package_managers = list(
        dict.fromkeys(DEFAULT_PACKAGE_MANAGERS if packages is None else packages)
    )
    _check_package_managers(package_managers)

    current_shims = host.get_fact(CorepackShims, install_directory=install_directory)
    wanted_shims = [
        binary for name in package_managers for binary in PACKAGE_MANAGER_BINARIES[name]
    ]

    if enabled:
        outstanding = [shim for shim in wanted_shims if shim not in current_shims]
    else:
        outstanding = [shim for shim in wanted_shims if shim in current_shims]

    if not outstanding:
        host.noop(
            "corepack shims for {} are {}".format(
                ", ".join(package_managers),
                "installed" if enabled else "not installed",
            )
        )
        return

    command: list[str | QuoteString] = [COREPACK_CMD, "enable" if enabled else "disable"]

    if install_directory is not None:
        command.extend(("--install-directory", QuoteString(install_directory)))

    command.extend(QuoteString(name) for name in package_managers)

    yield StringCommand(*command)
