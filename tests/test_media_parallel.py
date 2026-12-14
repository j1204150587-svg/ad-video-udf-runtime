"""Exercise camera indexing and the loader without Arrow, Lance or FFmpeg."""
import importlib.util
import os
import sys
import threading
import unittest
from types import FunctionType, ModuleType, SimpleNamespace
from unittest.mock import Mock, patch, sentinel

import ad_media_parallel as media


class Table:
    column_names = ("camera_id", "frame")
    schema = SimpleNamespace(equals=lambda other, check_metadata: other is Table.schema)

    def __init__(self, rows):
        self.rows = list(rows)
        self.num_rows = len(self.rows)

    def column(self, name):
        index = self.column_names.index(name)
        return SimpleNamespace(to_pylist=lambda: [row[index] for row in self.rows])

    def take(self, indices):
        return Table(self.rows[i] for i in indices)

    def combine_chunks(self):
        return self


def index_cameras(table):
    groups = {}
    for camera, frame in table.rows:
        groups.setdefault(camera, []).append(frame)
    return Table((camera, frame) for camera, frames in groups.items()
                 for frame in ["header", *frames])


def import_table(table, bin_path, dataset_uri, importer, **kwargs):
    # This function is bound to the fake adapter's globals, just like a
    # function defined in the loaded module. Its only write is the last call.
    output = globals()["index_cameras"](table)
    return globals()["lance"].write_dataset_with_blob_info(output, dataset_uri, mode="create")


def make_adapter():
    adapter = ModuleType("ad_video_ads_ffmpeg")
    adapter.pa = SimpleNamespace(
        Table=Table,
        concat_tables=lambda parts: Table(row for part in parts for row in part.rows),
    )
    adapter.lance = SimpleNamespace(write_dataset_with_blob_info=Mock(return_value=sentinel.dataset))
    adapter.index_cameras = Mock(side_effect=index_cameras)
    adapter.import_table = FunctionType(import_table.__code__, vars(adapter))
    return adapter


class MediaImportTests(unittest.TestCase):
    def setUp(self):
        self.adapter = make_adapter()
        self.write = self.adapter.lance.write_dataset_with_blob_info
        self.table = Table([("z", 1), ("a", 2), ("z", 3)])

    def invoke(self, importer="lance-ffmpeg-import", layout="annex_b"):
        run = media._parallel_import(self.adapter, workers=2)
        with patch.object(os.path, "isfile", return_value=True):
            return run(self.table, "media.bin", "media.lance", importer,
                       prefix_layout=layout, timestamp_column="derived_pts")

    def test_concurrent_indexing_and_one_ordered_write(self):
        # Require both workers to enter, then let the second camera finish first.
        rendezvous = threading.Barrier(2, timeout=5)
        second_ready = threading.Event()

        def prepare(part):
            rendezvous.wait()
            if part.rows[0][0] == "z":
                self.assertTrue(second_ready.wait(timeout=5))
                return index_cameras(part)
            result = index_cameras(part)
            second_ready.set()
            return result

        self.adapter.index_cameras.side_effect = prepare
        self.assertIs(self.invoke(), sentinel.dataset)
        self.assertEqual(self.adapter.index_cameras.call_count, 2)
        self.write.assert_called_once()
        (output, uri), options = self.write.call_args
        self.assertEqual(output.rows, [
            ("z", "header"), ("z", 1), ("z", 3), ("a", "header"), ("a", 2),
        ])
        self.assertEqual(uri, "media.lance")
        self.assertEqual(options, {"mode": "create"})

    def test_failed_camera_does_not_write_or_retry(self):
        def prepare(part):
            if part.rows[0][0] == "a":
                raise RuntimeError("camera failed")
            return index_cameras(part)

        self.adapter.index_cameras.side_effect = prepare
        with self.assertRaisesRegex(RuntimeError, "camera failed"):
            self.invoke()
        self.assertEqual(self.adapter.index_cameras.call_count, 2)
        self.write.assert_not_called()

    def test_missing_headers_prevent_write(self):
        self.adapter.index_cameras.side_effect = lambda part: part
        with self.assertRaisesRegex(ValueError, "row count"):
            self.invoke()
        self.write.assert_not_called()

    def test_guard_fallbacks_use_original_whole_table(self):
        for table, arguments in [
            (self.table, {"importer": "other-importer"}),
            (self.table, {"layout": "other"}),
            (Table([("z", 1), ("z", 2)]), {}),
            (Table([("z", 1), (None, 2)]), {}),
        ]:
            with self.subTest(rows=table.rows, arguments=arguments):
                self.table = table
                self.adapter.index_cameras.reset_mock()
                self.write.reset_mock()
                self.assertIs(self.invoke(**arguments), sentinel.dataset)
                self.adapter.index_cameras.assert_called_once_with(table)
                self.write.assert_called_once()


class LoaderTests(unittest.TestCase):
    def test_install_is_idempotent_and_only_wraps_matching_adapter(self):
        for matches in (True, False):
            adapter = make_adapter()
            original = adapter.import_table
            execute = Mock()
            spec = SimpleNamespace(loader=SimpleNamespace(exec_module=execute))
            with self.subTest(matches=matches), \
                    patch.object(media.install, "_installed", False, create=True), \
                    patch.object(sys, "argv", ["build_ad_video_media_reference.py"]), \
                    patch.dict(os.environ, {"LANCE_FFMPEG_DECODER_THREADS": "1"}), \
                    patch.object(os, "sched_getaffinity", return_value={0, 1}, create=True), \
                    patch.object(media, "_matches", side_effect=[True, matches]), \
                    patch.object(importlib.util, "spec_from_file_location", return_value=spec) as find:
                media.install()
                hook = importlib.util.spec_from_file_location
                self.assertIsNot(hook, find)
                media.install()
                self.assertIs(importlib.util.spec_from_file_location, hook)
                hook("other", "other.py")
                self.assertIs(importlib.util.spec_from_file_location, hook)
                loaded = hook(adapter.__name__, "ads_ffmpeg.py")
                self.assertIs(importlib.util.spec_from_file_location, find)
                loaded.loader.exec_module(adapter)
                execute.assert_called_once_with(adapter)
                if matches:
                    self.assertIs(adapter.import_table.__wrapped__, original)
                else:
                    self.assertIs(adapter.import_table, original)


if __name__ == "__main__":
    unittest.main()
