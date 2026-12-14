"""Compare encoded files from two run_ad_video.py output directories.

Pass either --out-dir values or the corresponding workflow/build directories.
Only the build files are needed, even if ingestion failed. Exit 0 means equal,
1 means different or incomplete, and 2 means an argument or filesystem error.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path


EXTENSIONS = (".hevc", ".bag")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()


def build_root(path):
    if not path.is_dir():
        raise ValueError(f"Directory not found: {path}")
    # The task entry builds in workflow/build, the legacy entry in build.
    roots = [p for p in (path / "workflow/build", path / "build") if p.is_dir()]
    if len(roots) > 1:
        raise ValueError(f"Multiple builds under {path}. Pass a specific build directory.")
    return roots[0] if roots else path


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def inventory(root):
    def fail(error):
        raise error

    files = {}
    for directory, _, names in os.walk(root, onerror=fail):
        for name in names:
            if not name.lower().endswith(EXTENSIONS):
                continue
            path = Path(directory) / name
            if not path.is_file():
                raise ValueError(f"Expected a regular file: {path}")
            # Camera filenames repeat across scenes. Keep the tier and scene.
            files[path.relative_to(root).as_posix()] = sha256(path)
    return files


def counts_by_type(files):
    return {suffix[1:]: sum(name.lower().endswith(suffix) for name in files) for suffix in EXTENSIONS}


def compare(baseline, candidate):
    roots = build_root(baseline), build_root(candidate)
    if roots[0].samefile(roots[1]):
        raise ValueError("Baseline and candidate refer to the same build directory.")
    before, after = map(inventory, roots)
    errors = []
    counts = {}
    for label, files in (("baseline", before), ("candidate", after)):
        counts[label] = counts_by_type(files)
        for extension, n in counts[label].items():
            if not n:
                errors.append(f"{label} contains no .{extension} files")
        for name in sorted(files):
            if files[name] == EMPTY_SHA256:
                errors.append(f"{label} contains an empty file: {name}")

    missing = sorted(before.keys() - after.keys())
    extra = sorted(after.keys() - before.keys())
    changed = {
        name: {"baseline_sha256": before[name], "candidate_sha256": after[name]}
        for name in sorted(before.keys() & after.keys()) if before[name] != after[name]
    }
    counts["changed"] = counts_by_type(changed)
    counts["missing_in_candidate"] = counts_by_type(missing)
    counts["extra_in_candidate"] = counts_by_type(extra)
    return {
        "identical": not (errors or missing or extra or changed),
        "counts": counts,
        "missing_in_candidate": missing,
        "extra_in_candidate": extra,
        "changed": changed,
        "errors": errors,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args(argv)
    try:
        report = compare(args.baseline, args.candidate)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["identical"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
