"""Exercise the build comparison CLI using synthetic files only."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "compare_build.py"


def make_build(root, tier="s0", scenes=1):
    build = root / "workflow/build"
    for i in range(scenes):
        scene = f"scene-{i:04d}"
        folder = build / tier
        (folder / "bags").mkdir(parents=True, exist_ok=True)
        (folder / "bags" / f"{scene}.bag").write_bytes(scene.encode())
        streams = folder / "streams" / scene
        streams.mkdir(parents=True)
        for camera in range(6):
            (streams / f"CAM_{camera}.hevc").write_bytes(f"{scene} {camera}".encode())
    return build


class CompareBuildTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.a = Path(temp.name) / "original run"
        self.b = Path(temp.name) / "candidate run"

    def cli(self, a, b, status):
        result = subprocess.run([sys.executable, "-I", "-S", str(SCRIPT), str(a), str(b)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, status, result.stderr or result.stdout)
        return json.loads(result.stdout) if status != 2 else result.stderr

    def test_task_output_and_explicit_build_without_ingest(self):
        make_build(self.a)
        build = make_build(self.b)
        (self.a / "ignored.hevc").write_bytes(b"outside the build")
        (build / "bag_manifest.json").write_text("{}", encoding="utf-8")
        report = self.cli(self.a, build, 0)
        self.assertTrue(report["identical"])
        self.assertEqual(report["counts"]["baseline"], {"hevc": 6, "bag": 1})

    def test_duplicate_camera_names_and_multiblock_changes(self):
        a = make_build(self.a, "s10", 10)
        b = make_build(self.b, "s10", 10)
        stream = "s10/streams/scene-0000/CAM_0.hevc"
        bag = "s10/bags/scene-0000.bag"
        prefix = b"x" * (1024 * 1024)
        (a / stream).write_bytes(prefix + b"a")
        (b / stream).write_bytes(prefix + b"b")
        (b / bag).write_bytes(b"changed bag")
        report = self.cli(self.a, self.b, 1)
        self.assertFalse(report["identical"])
        self.assertEqual(report["counts"]["candidate"], {"hevc": 60, "bag": 10})
        self.assertEqual(report["counts"]["changed"], {"hevc": 1, "bag": 1})
        self.assertEqual(set(report["changed"]), {stream, bag})
        self.assertEqual(report["changed"][stream]["candidate_sha256"], hashlib.sha256(prefix + b"b").hexdigest())

    def test_missing_and_extra_even_when_counts_match(self):
        make_build(self.a)
        b = make_build(self.b)
        old = "s0/bags/scene-0000.bag"
        new = "s0/bags/scene-0001.bag"
        (b / old).rename(b / new)
        report = self.cli(self.a, self.b, 1)
        self.assertEqual(report["missing_in_candidate"], [old])
        self.assertEqual(report["extra_in_candidate"], [new])

    def test_empty_and_incomplete_builds(self):
        self.a.mkdir()
        self.b.mkdir()
        self.assertEqual(len(self.cli(self.a, self.b, 1)["errors"]), 4)
        for root in (self.a, self.b):
            (root / "camera.hevc").write_bytes(b"camera")
        self.assertIn("baseline contains no .bag files", self.cli(self.a, self.b, 1)["errors"])
        for root in (self.a, self.b):
            (root / "scene.bag").write_bytes(b"")
        self.assertIn("candidate contains an empty file: scene.bag", self.cli(self.a, self.b, 1)["errors"])

    def test_bad_arguments(self):
        build = make_build(self.a)
        self.assertIn("Directory not found", self.cli(self.a, self.b, 2))
        self.assertIn("same build", self.cli(self.a, build, 2))

    def test_only_bag_files_with_matching_names(self):
        for root in (self.a, self.b):
            (root / "build").mkdir(parents=True)
            (root / "build/scene.bag").write_bytes(b"bag")
        self.assertIn("candidate contains no .hevc files", self.cli(self.a, self.b, 1)["errors"])


if __name__ == "__main__":
    unittest.main()
