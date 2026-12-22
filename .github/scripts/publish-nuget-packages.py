#!/usr/bin/env python3
"""Publish validated NuGet packages and summarize per-package outcomes.

This script is intended for GitHub Actions. It checks NuGet.org's V3 flat
container before pushing so retries can distinguish packages already present
from packages newly accepted by NuGet.org. It keeps processing after an
individual push failure and exits non-zero after writing the job summary if
any package failed.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

DEFAULT_SOURCE = "https://api.nuget.org/v3/index.json"
USER_AGENT = "Ground-NuGet-Publisher/1.0"


@dataclass(frozen=True)
class Package:
    path: Path
    package_id: str
    version: str


@dataclass(frozen=True)
class Result:
    package_id: str
    version: str
    filename: str
    status: str
    details: str


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def read_package(path: Path, expected_version: str) -> Package:
    try:
        with zipfile.ZipFile(path) as archive:
            bad_entry = archive.testzip()
            if bad_entry:
                raise ValueError(f"corrupt ZIP entry: {bad_entry}")

            nuspecs = [
                name for name in archive.namelist()
                if name.lower().endswith(".nuspec")
            ]
            if len(nuspecs) != 1:
                raise ValueError(
                    f"expected exactly one .nuspec, found {len(nuspecs)}"
                )

            root = ET.fromstring(archive.read(nuspecs[0]))
            metadata = next(
                (element for element in root.iter()
                 if local_name(element.tag) == "metadata"),
                None,
            )
            if metadata is None:
                raise ValueError(".nuspec metadata element is missing")

            values = {
                local_name(element.tag): (element.text or "").strip()
                for element in metadata
            }
            package_id = values.get("id", "")
            version = values.get("version", "")

            if not package_id:
                raise ValueError("package ID is missing")
            if not version:
                raise ValueError("package version is missing")
            if version != expected_version:
                raise ValueError(
                    f"package version is {version}; expected {expected_version}"
                )

            return Package(path, package_id, version)
    except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
        raise ValueError(f"cannot read package: {exc}") from exc


def load_packages(artifacts_dir: Path, expected_version: str) -> list[Package]:
    paths = sorted(artifacts_dir.glob("*.nupkg"))
    if not paths:
        raise ValueError(f"No .nupkg files found in {artifacts_dir}")

    packages: list[Package] = []
    seen_ids: set[str] = set()
    for path in paths:
        package = read_package(path, expected_version)
        key = package.package_id.casefold()
        if key in seen_ids:
            raise ValueError(f"Duplicate package ID in artifacts: {package.package_id}")
        seen_ids.add(key)
        packages.append(package)

    return packages


def get_flat_container_base(source: str, timeout: int) -> str:
    """Resolve NuGet's PackageBaseAddress resource from the V3 service index."""
    request = urllib.request.Request(
        source,
        headers={"Accept": "application/json", "User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        service_index = json.loads(response.read().decode("utf-8"))

    for resource in service_index.get("resources", []):
        resource_type = resource.get("@type", [])
        types = resource_type if isinstance(resource_type, list) else [resource_type]
        if any(str(value).startswith("PackageBaseAddress/") for value in types):
            base = resource.get("@id")
            if base:
                return str(base).rstrip("/")

    raise RuntimeError("NuGet V3 service index has no PackageBaseAddress resource")


def package_exists(
    flat_container_base: str,
    package_id: str,
    version: str,
    timeout: int,
) -> Optional[bool]:
    """Return True if present, False if absent, None if lookup was inconclusive."""
    package_id_lower = package_id.lower()
    version_lower = version.lower()
    package_path = "/".join(
        urllib.parse.quote(part, safe="-._")
        for part in (
            package_id_lower,
            version_lower,
            f"{package_id_lower}.{version_lower}.nupkg",
        )
    )
    url = f"{flat_container_base}/{package_path}"
    request = urllib.request.Request(
        url,
        method="HEAD",
        headers={"User-Agent": USER_AGENT},
    )

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return 200 <= response.status < 300
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise RuntimeError(f"NuGet lookup returned HTTP {exc.code}") from exc


def push_package(
    package: Package,
    api_key: str,
    source: str,
    timeout: int,
) -> tuple[bool, str]:
    command = [
        "dotnet", "nuget", "push", str(package.path),
        "--api-key", api_key,
        "--source", source,
        "--force-english-output",
        "--timeout", str(timeout),
    ]

    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout + 30,
        )
    except subprocess.TimeoutExpired:
        return False, f"Push process timed out after {timeout + 30} seconds"
    except OSError as exc:
        return False, f"Could not start dotnet nuget push: {exc}"

    output = "\n".join(
        part.strip() for part in (completed.stdout, completed.stderr) if part.strip()
    )
    if completed.returncode == 0:
        return True, output or "NuGet push command completed successfully"

    return False, output or f"dotnet nuget push exited with code {completed.returncode}"


def markdown_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def write_summary(
    results: list[Result],
    version: str,
    mode: str,
    summary_path: Optional[Path],
) -> str:
    counts = {
        status: sum(1 for result in results if result.status == status)
        for status in ("Published", "Already present", "Failed", "Dry run")
    }

    lines = [
        "## NuGet publishing results",
        "",
        f"**Release version:** `{version}`  ",
        f"**Mode:** {mode}  ",
        f"**Packages processed:** {len(results)}",
        "",
        "| Package | Version | Result | Details |",
        "|---|---:|---|---|",
    ]

    for result in results:
        lines.append(
            "| "
            + " | ".join(
                markdown_cell(value)
                for value in (
                    result.package_id,
                    result.version,
                    result.status,
                    result.details,
                )
            )
            + " |"
        )

    lines.extend([
        "",
        "### Totals",
        "",
        f"- **Published:** {counts['Published']}",
        f"- **Already present:** {counts['Already present']}",
        f"- **Failed:** {counts['Failed']}",
        f"- **Dry run (not published):** {counts['Dry run']}",
        "",
    ])

    if counts["Failed"]:
        lines.append("**Outcome: FAILED — one or more packages were not published.**")
    elif mode == "Dry run":
        lines.append("**Outcome: VALIDATION ONLY — no packages were published.**")
    else:
        lines.append("**Outcome: SUCCESS — all packages were published or already present.**")

    report = "\n".join(lines)
    if summary_path:
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        with summary_path.open("a", encoding="utf-8") as summary:
            summary.write(report + "\n")
    return report


def process_packages(
    packages: list[Package],
    expected_version: str,
    dry_run: bool,
    api_key: Optional[str],
    source: str,
    timeout: int,
) -> list[Result]:
    if dry_run:
        return [
            Result(
                package.package_id,
                package.version,
                package.path.name,
                "Dry run",
                "Validated; publishing is disabled for this event",
            )
            for package in packages
        ]

    if not api_key:
        return [
            Result(
                package.package_id,
                package.version,
                package.path.name,
                "Failed",
                "NUGET_API_KEY is missing; package was not attempted",
            )
            for package in packages
        ]

    flat_container_base: Optional[str] = None
    lookup_init_error: Optional[str] = None
    try:
        # Keep public-feed lookups short; publishing itself retains the longer timeout.
        lookup_timeout = min(timeout, 20)
        flat_container_base = get_flat_container_base(source, lookup_timeout)
    except Exception as exc:  # Network/service-index errors should be reported.
        lookup_init_error = str(exc)
        print(f"WARNING: Could not resolve NuGet package lookup endpoint: {exc}")

    results: list[Result] = []

    for package in packages:
        print(f"\nProcessing {package.package_id} {package.version}")

        exists_before: Optional[bool] = None
        details_prefix = ""

        if flat_container_base:
            try:
                exists_before = package_exists(
                    flat_container_base, package.package_id, package.version, lookup_timeout
                )
            except Exception as exc:
                details_prefix = f"Pre-push lookup inconclusive: {exc}. "
                print(f"WARNING: {details_prefix.strip()}")

        if exists_before is True:
            result = Result(
                package.package_id,
                package.version,
                package.path.name,
                "Already present",
                "Exact package version already exists on NuGet.org; upload skipped",
            )
            print(f"ALREADY PRESENT: {package.package_id} {package.version}")
            results.append(result)
            continue

        success, push_output = push_package(package, api_key, source, timeout)
        if success:
            details = "NuGet push command completed successfully"
            if details_prefix:
                details = details_prefix + details
            result = Result(
                package.package_id,
                package.version,
                package.path.name,
                "Published",
                details,
            )
            print(f"PUBLISHED: {package.package_id} {package.version}")
        else:
            exists_after: Optional[bool] = None
            lookup_after_error: Optional[str] = None
            if flat_container_base:
                try:
                    exists_after = package_exists(
                        flat_container_base, package.package_id, package.version, lookup_timeout
                    )
                except Exception as exc:
                    lookup_after_error = str(exc)

            if exists_after is True:
                result = Result(
                    package.package_id,
                    package.version,
                    package.path.name,
                    "Already present",
                    "Package appeared on NuGet.org after the push attempt; "
                    "treated as already present. Check push log if unexpected.",
                )
                print(f"ALREADY PRESENT AFTER PUSH ATTEMPT: {package.package_id}")
            else:
                details = push_output
                if lookup_after_error:
                    details += f"; follow-up NuGet lookup also failed: {lookup_after_error}"
                elif exists_after is False:
                    details += "; package was not found on NuGet.org after the failed push"
                elif lookup_init_error:
                    details += f"; NuGet lookup unavailable: {lookup_init_error}"
                result = Result(
                    package.package_id,
                    package.version,
                    package.path.name,
                    "Failed",
                    details,
                )
                print(f"FAILED: {package.package_id} {package.version}: {details}")

        results.append(result)

    return results


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Publish NuGet packages and write per-package outcomes to GitHub job summary."
    )
    parser.add_argument("--artifacts-dir", type=Path, default=Path("artifacts"))
    parser.add_argument("--expected-version", required=True)
    parser.add_argument("--source", default=DEFAULT_SOURCE)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    if args.timeout <= 0:
        parser.error("--timeout must be greater than zero")

    try:
        packages = load_packages(args.artifacts_dir, args.expected_version)
        results = process_packages(
            packages=packages,
            expected_version=args.expected_version,
            dry_run=args.dry_run,
            api_key=os.environ.get("NUGET_API_KEY"),
            source=args.source,
            timeout=args.timeout,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    summary_path_value = os.environ.get("GITHUB_STEP_SUMMARY")
    summary_path = Path(summary_path_value) if summary_path_value else None
    mode = "Dry run" if args.dry_run else "Publish"
    report = write_summary(results, args.expected_version, mode, summary_path)
    print("\n" + report)

    return 1 if any(result.status == "Failed" for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
