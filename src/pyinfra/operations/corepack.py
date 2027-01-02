"""
Manage corepack, which runs the node package managers npm, pnpm and yarn.
See https://github.com/nodejs/corepack

corepack splits what other package managers do in one: ``corepack.packages``
picks the version of a package manager to run by default, while
``corepack.shims`` puts the package managers on ``$PATH``.
"""

from __future__ import annotations

from pyinfra import host
from pyinfra.api import OperationError, QuoteString, StringCommand, operation
from pyinfra.facts.corepack import (
    COREPACK_CMD,
    DEFAULT_PACKAGE_MANAGERS,
    PACKAGE_MANAGER_BINARIES,
    CorepackPackages,
    CorepackShims,
)

from .util.packaging import PkgInfo, ensure_packages


def _parse_package(package: str) -> PkgInfo:
    """
    Split a ``<name>[@<version>]`` corepack spec into the version to compare with the
    default one and, as the ``url``, the spec to install.
    """

    name, _, version = package.partition("@")

    if version in ("", "latest"):
        # corepack resolves a bare name to the newest release, prereleases included
        return PkgInfo(name, "", "@", url=f"{name}@latest")

    # The integrity hash of `<version>+<hash>` is for corepack to check, not to compare
    return PkgInfo(name, version.partition("+")[0], "@", url=package)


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
    latest: bool = False,
):
    """
    Set the default version of the package managers corepack runs.

    + packages: list of package managers to ensure, each ``npm``, ``pnpm`` or ``yarn``
    + latest: whether to upgrade package managers without a specified version

    Versions:
        Pin like corepack: ``<pkg>@<version>``, optionally followed by the
        ``+<hash>`` corepack writes into ``package.json``. Only exact versions are
        compared against the default one, so ranges and dist-tags other than
        ``latest`` (eg ``pnpm@^10``) re-apply on every run. Without a version the
        ``latest`` release is installed, and kept until ``latest=True`` asks for
        the newest one again.

    Note:
        The default is the version corepack runs outside a project pinning its own
        ``packageManager``. It is kept per user - in ``~/.cache/node/corepack``,
        unless ``COREPACK_HOME`` points elsewhere - so it applies to the user the
        operation runs as. Nothing is put on ``$PATH``, that is what
        ``corepack.shims`` does.

        There is no ``present`` argument: corepack has no uninstall command, and
        records a default again the next time a package manager without one runs.
        It also moves the default by itself, to any newer release of the same major
        version it downloads (unless ``COREPACK_DEFAULT_TO_LATEST=0`` is set where
        that happens); a pinned version is then put back on the next run.

        ``latest=True`` has nothing local to compare the newest release against, so
        it always reports as changed.

    **Example:**

    .. code:: python

        corepack.packages(
            name="Default to pnpm 10.15.1",
            packages=["pnpm@10.15.1"],
        )
    """

    if packages is None:
        return
    if isinstance(packages, str):
        packages = [packages]

    package_infos = [_parse_package(package) for package in dict.fromkeys(packages)]
    names = [info.name for info in package_infos]
    _check_package_managers(names)

    conflicting = sorted({name for name in names if names.count(name) > 1})
    if conflicting:
        raise OperationError(
            "corepack has one default version per package manager, got several for: {}".format(
                ", ".join(conflicting),
            )
        )

    install_command = StringCommand(COREPACK_CMD, "install", "--global")

    yield from ensure_packages(
        host,
        package_infos,
        host.get_fact(CorepackPackages),
        present=True,
        install_command=install_command,
        uninstall_command="",
        upgrade_command=install_command,
        latest=latest,
    )


@operation()
def shims(
    packages: str | list[str] | None = None,
    present: bool = True,
    install_directory: str | None = None,
):
    """
    Add/remove the corepack shims that put package managers on ``$PATH``.

    + packages: package manager(s) to shim, defaults to ``pnpm`` and ``yarn``
    + present: whether the shims should be present
    + install_directory: where the shims live, defaults to the directory ``corepack``
      itself is in

    Note:
        A shim only forwards to corepack - the package manager behind it is
        downloaded the first time it runs, at the version the project it runs in
        pins or the default ``corepack.packages`` set. Each package manager has
        two: ``pnpm`` and ``pnpx``, ``yarn`` and ``yarnpkg``, ``npm`` and ``npx``.

        Adding shims replaces whatever has their name in the install directory, be
        it a ``yarn`` or ``pnpm`` installed another way or - why corepack leaves it
        out by default - the ``npm`` node ships. Removing leaves a package manager
        alone unless corepack shimmed it.

    **Examples:**

    .. code:: python

        corepack.shims(
            name="Put pnpm and yarn on $PATH",
            _sudo=True,
        )

        corepack.shims(
            name="Remove the yarn shims",
            packages=["yarn"],
            present=False,
            _sudo=True,
        )
    """

    if isinstance(packages, str):
        packages = [packages]

    package_managers = list(
        dict.fromkeys(DEFAULT_PACKAGE_MANAGERS if packages is None else packages)
    )
    _check_package_managers(package_managers)

    current_shims = host.get_fact(CorepackShims, install_directory=install_directory)
    shimmed = {
        name: [binary in current_shims for binary in PACKAGE_MANAGER_BINARIES[name]]
        for name in package_managers
    }

    # corepack overwrites or deletes every binary of the package managers it is passed,
    # its own shim or not, so it only gets the ones there is something to do for.
    if present:
        outstanding = [name for name in package_managers if not all(shimmed[name])]
    else:
        outstanding = [name for name in package_managers if any(shimmed[name])]

    if not outstanding:
        host.noop(
            "corepack shims for {} are {}".format(
                ", ".join(package_managers),
                "present" if present else "not present",
            )
        )
        return

    command: list[str | QuoteString] = [COREPACK_CMD, "enable" if present else "disable"]

    if install_directory is not None:
        command.extend(("--install-directory", QuoteString(install_directory)))

    command.extend(QuoteString(name) for name in outstanding)

    yield StringCommand(*command)
