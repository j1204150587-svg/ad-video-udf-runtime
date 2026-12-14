"""Parallel camera indexing for the pinned local Lance media adapter."""
import sys


_SCRIPT = "564262ef51868e61bd358866e924b1432621befa3dc48e8ff5ce224f58804974"
_ADAPTER = "23e5480190290002bc1be1e6c77e14030f7e5a013b56e038030c7f42d9fe1fb2"


def _matches(path, digest):
    import hashlib
    from pathlib import Path

    try:
        data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    except OSError:
        return False
    return hashlib.sha256(data).hexdigest() == digest


def _parallel_import(adapter, workers):
    from concurrent.futures import ThreadPoolExecutor
    from functools import wraps
    import os
    from types import FunctionType, SimpleNamespace

    original = adapter.import_table
    pa = adapter.pa
    write = adapter.lance.write_dataset_with_blob_info

    # The adapter's last operation is its sole dataset write. Defer that call
    # in a private function namespace, without patching Lance for other users.
    def defer(table, uri, **options):
        return table, uri, options

    namespace = dict(original.__globals__, lance=SimpleNamespace(write_dataset_with_blob_info=defer))
    prepare = FunctionType(original.__code__, namespace, original.__name__, original.__defaults__)
    prepare.__kwdefaults__ = original.__kwdefaults__

    @wraps(original)
    def run(table, bin_path, dataset_uri, importer, **kwargs):
        if ("://" in bin_path or "://" in dataset_uri or not os.path.isfile(bin_path)
                or os.path.basename(importer) != "lance-ffmpeg-import"
                or kwargs != {"prefix_layout": "annex_b", "timestamp_column": "derived_pts"}
                or "camera_id" not in table.column_names):
            return original(table, bin_path, dataset_uri, importer, **kwargs)
        groups = {}
        for i, camera in enumerate(table.column("camera_id").to_pylist()):
            if not isinstance(camera, str):
                return original(table, bin_path, dataset_uri, importer, **kwargs)
            groups.setdefault(camera, []).append(i)
        if len(groups) < 2:
            return original(table, bin_path, dataset_uri, importer, **kwargs)

        def index(indices):
            return prepare(table.take(indices), bin_path, dataset_uri, importer, **kwargs)

        # dict and map preserve first-seen camera order, including interleaved
        # source rows. Never retry a failed import or publish a partial dataset.
        n = min(workers, len(groups))
        if os.environ.get("AD_DAFT_TRACE") == "1":
            print(f"[ad-daft] media import cameras={len(groups)} workers={n}", file=sys.stderr, flush=True)
        with ThreadPoolExecutor(max_workers=n) as pool:
            parts = list(pool.map(index, groups.values()))
        first, uri, options = parts[0]
        for part, dest, opts in parts:
            if (dest != dataset_uri or opts != options
                    or not first.schema.equals(part.schema, check_metadata=True)):
                raise ValueError("Inconsistent Lance media schema or write options")
        output = pa.concat_tables([part for part, _, _ in parts]).combine_chunks()
        if output.num_rows != table.num_rows + len(groups):
            raise ValueError("Incorrect media row count before Lance write")
        return write(output, uri, **options)

    return run


def install():
    """Install a one-shot loader only in the matching media preparation CLI."""
    if getattr(install, "_installed", False) or not sys.argv or not sys.argv[0].endswith("build_ad_video_media_reference.py"):
        return
    import importlib.util as util
    import os

    if not hasattr(os, "sched_getaffinity") or not _matches(sys.argv[0], _SCRIPT):
        return
    try:
        threads = int(os.environ.get("LANCE_FFMPEG_DECODER_THREADS", "1"))
    except ValueError:
        return
    workers = min(6, len(os.sched_getaffinity(0)) // max(threads, 1))
    if workers < 2 or threads < 1:
        return
    find = util.spec_from_file_location

    def find_adapter(name, location=None, *args, **kwargs):
        spec = find(name, location, *args, **kwargs)
        if name != "ad_video_ads_ffmpeg":
            return spec
        util.spec_from_file_location = find
        if (not location or not _matches(location, _ADAPTER)
                or not spec or not hasattr(spec.loader, "exec_module")):
            return spec
        execute = spec.loader.exec_module

        def load(adapter):
            execute(adapter)
            if (getattr(adapter.import_table, "__code__", None) and not adapter.import_table.__closure__
                    and adapter.import_table.__globals__ is vars(adapter)
                    and callable(getattr(adapter.lance, "write_dataset_with_blob_info", None))
                    and hasattr(adapter.pa, "concat_tables") and hasattr(adapter.pa.Table, "take")):
                adapter.import_table = _parallel_import(adapter, workers)

        spec.loader.exec_module = load
        return spec

    install._installed = True
    util.spec_from_file_location = find_adapter
