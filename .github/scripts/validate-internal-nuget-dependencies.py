#!/usr/bin/env python3
"""Validate first-party Ground package dependencies in generated .nupkg files.

For the current Ground lockstep-versioning policy, every dependency whose
package ID starts with the configured internal prefix must:
  1. also be present in this release's generated package artifacts; and
  2. allow the current release version as its minimum inclusive version.

NuGet's bare dependency version form (for example, "10.0.3") means
"10.0.3 or higher". The equivalent interval form "[10.0.3, )" is accepted.
The exact range form "[10.0.3]" is also accepted, although it is generally
more restrictive than needed for a lockstep package family.

This script validates the dependency metadata actually embedded in the
.nupkg files, rather than relying only on the source .csproj files.
"""

from __future__ import annotations

import argparse
import re
import sys
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


VERSION_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


@dataclass(frozen=True)
class Dependency:
    package_id: str
    version_spec: str | None
    target_framework: str


@dataclass
class Package:
    path: Path
    package_id: str
    version: str
    dependencies: list[Dependency] = field(default_factory=list)


def local_name(tag: str) -> str:
    """Return an XML element's local name, ignoring any namespace."""
    return tag.rsplit("}", 1)[-1]


def child_text(parent: ET.Element, wanted_name: str) -> str | None:
    for child in parent:
        if local_name(child.tag) == wanted_name:
            return (child.text or "").strip() or None
    return None


def collect_dependencies(metadata: ET.Element) -> list[Dependency]:
    dependencies: list[Dependency] = []

    for element in metadata.iter():
        if local_name(element.tag) != "dependency":
            continue

        package_id = (element.attrib.get("id") or "").strip()
        version_spec = (element.attrib.get("version") or "").strip() or None
        if not package_id:
            # Missing IDs are invalid nuspec metadata; report through the
            # package-level validation path rather than silently ignoring it.
            dependencies.append(Dependency("", version_spec, ""))
            continue

        parent = None
        # Locate the containing dependency group, when present.
        for candidate in metadata.iter():
            if element in list(candidate):
                parent = candidate
                break

        target_framework = "(ungrouped)"
        if parent is not None and local_name(parent.tag) == "group":
            target_framework = parent.attrib.get("targetFramework", "(default)")

        dependencies.append(
            Dependency(package_id, version_spec, target_framework)
        )

    return dependencies


def read_package(path: Path) -> Package:
    try:
        with zipfile.ZipFile(path) as archive:
            bad_entry = archive.testzip()
            if bad_entry:
                raise ValueError(f"corrupt ZIP entry: {bad_entry}")

            nuspec_paths = [
                name for name in archive.namelist()
                if name.lower().endswith(".nuspec")
            ]
            if len(nuspec_paths) != 1:
                raise ValueError(
                    f"expected exactly one .nuspec, found {len(nuspec_paths)}"
                )

            root = ET.fromstring(archive.read(nuspec_paths[0]))
            metadata = next(
                (element for element in root.iter()
                 if local_name(element.tag) == "metadata"),
                None,
            )
            if metadata is None:
                raise ValueError(".nuspec metadata element is missing")

            package_id = child_text(metadata, "id")
            version = child_text(metadata, "version")
            if not package_id:
                raise ValueError("package ID is missing from .nuspec")
            if not version:
                raise ValueError("package version is missing from .nuspec")

            return Package(
                path=path,
                package_id=package_id,
                version=version,
                dependencies=collect_dependencies(metadata),
            )
    except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
        raise ValueError(f"cannot read package: {exc}") from exc


def _stable_version_tuple(value: str) -> tuple[int, int, int] | None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", value):
        return None
    return tuple(int(part) for part in value.split("."))


def dependency_allows_expected_version(version_spec: str, expected: str) -> bool:
    """Return whether a NuGet dependency range includes the expected release.

    NuGet's bare version form is an inclusive minimum. Interval notation is
    checked for both lower and upper bounds so an empty/irrelevant range cannot
    pass merely because its lower bound matches.
    """
    value = version_spec.strip()

    # A bare version means >= that version (inclusive).
    if value and value[0] not in "[(":
        return VERSION_RE.fullmatch(value) is not None and value == expected

    # Exact version: [10.0.3]
    if value.startswith("[") and value.endswith("]") and "," not in value:
        return value[1:-1].strip() == expected

    # Interval: [10.0.3, ) or [10.0.3, 11.0.0)
    if len(value) < 3 or value[0] not in "[(" or value[-1] not in ")]" or "," not in value:
        return False

    lower, upper = (part.strip() for part in value[1:-1].split(",", 1))
    if lower != expected or value[0] != "[":
        return False

    # An empty upper bound is unbounded and therefore includes expected.
    if not upper:
        return True

    expected_tuple = _stable_version_tuple(expected)
    upper_tuple = _stable_version_tuple(upper)
    if expected_tuple is None or upper_tuple is None:
        return False

    if expected_tuple < upper_tuple:
        return True
    if expected_tuple == upper_tuple and value[-1] == "]":
        return True
    return False


def validate(
    artifacts_dir: Path,
    expected_version: str,
    internal_prefixes: tuple[str, ...],
) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    report: list[str] = []

    if not VERSION_RE.fullmatch(expected_version):
        return [f"Expected version is not a stable three-part version: {expected_version}"], report

    package_paths = sorted(artifacts_dir.glob("*.nupkg"))
    if not package_paths:
        return [f"No .nupkg files found in {artifacts_dir}"], report

    packages: list[Package] = []
    for path in package_paths:
        try:
            packages.append(read_package(path))
        except ValueError as exc:
            errors.append(f"{path.name}: {exc}")

    package_ids: dict[str, Package] = {}
    for package in packages:
        key = package.package_id.casefold()
        if key in package_ids:
            errors.append(
                f"Duplicate package ID '{package.package_id}' in "
                f"{package_ids[key].path.name} and {package.path.name}"
            )
        else:
            package_ids[key] = package

        if package.version != expected_version:
            errors.append(
                f"{package.package_id}: package version is {package.version}; "
                f"expected {expected_version}"
            )

    for package in packages:
        first_party_dependencies = [
            dependency for dependency in package.dependencies
            if any(
                dependency.package_id.casefold().startswith(prefix.casefold())
                for prefix in internal_prefixes
            )
        ]

        report.append(
            f"{package.package_id} {package.version}: "
            f"{len(first_party_dependencies)} internal Ground dependency(ies)"
        )

        for dependency in first_party_dependencies:
            location = (
                f"{package.package_id} -> {dependency.package_id} "
                f"(framework: {dependency.target_framework})"
            )

            if not dependency.version_spec:
                errors.append(f"{location}: dependency version is missing")
                continue

            dependency_package = package_ids.get(dependency.package_id.casefold())
            if dependency_package is None:
                errors.append(
                    f"{location}: internal dependency has no package in this "
                    "release artifacts. Check that its project is included and "
                    "IsPackable=true, or review the dependency ID/prefix."
                )
                continue

            if not dependency_allows_expected_version(
                dependency.version_spec, expected_version
            ):
                errors.append(
                    f"{location}: version constraint '{dependency.version_spec}' "
                    f"does not accept the current release version as its "
                    f"minimum inclusive version ({expected_version})."
                )
                continue

            report.append(
                f"  OK: {dependency.package_id} >= {expected_version} "
                f"[{dependency.target_framework}]"
            )

    return errors, report


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate internal Ground dependencies in NuGet package artifacts."
    )
    parser.add_argument("--artifacts-dir", type=Path, default=Path("artifacts"))
    parser.add_argument("--expected-version", required=True)
    parser.add_argument(
        "--internal-prefix",
        action="append",
        default=None,
        help="First-party package ID prefix. May be supplied more than once. "
             "Defaults to Ground.",
    )
    args = parser.parse_args()

    prefixes = tuple(args.internal_prefix or ["Ground."])
    errors, report = validate(args.artifacts_dir, args.expected_version, prefixes)

    print("Internal Ground NuGet dependency validation")
    print(f"Expected release version: {args.expected_version}")
    print(f"Internal package prefixes: {', '.join(prefixes)}")
    print()

    for line in report:
        print(line)

    if errors:
        print("\nVALIDATION FAILED:", file=sys.stderr)
        for error in errors:
            print(f"- {error}", file=sys.stderr)
        return 1

    print("\nVALIDATION PASSED: all internal Ground dependencies are aligned.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
