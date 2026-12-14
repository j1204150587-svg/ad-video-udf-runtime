"""Enable the optimized x265 only for the pinned camera build driver."""
import sys


def install():
    if not sys.argv or not sys.argv[0].endswith("build_nusc_h265_rosbag.py"):
        return
    import hashlib
    import os
    from pathlib import Path
    import shutil

    if (os.environ.get("LD_PRELOAD") or os.environ.get("_AD_ORIGINAL_FFMPEG")
            or sys.platform != "linux" or os.uname().machine != "aarch64"):
        return
    try:
        if hashlib.sha256(Path(sys.argv[0]).read_bytes()).hexdigest() != "739967e124c240d2313fc3783e33c6cec8c8236019ac0102b8fb27c840138954":
            return
        features = [set(line.split(":", 1)[1].split()) for line in Path("/proc/cpuinfo").read_text().splitlines()
                    if line.startswith("Features")]
        if not features or not all({"asimd", "asimddp", "i8mm", "atomics", "asimdhp"} <= f for f in features):
            return
        cmd = shutil.which("ffmpeg")
        if not cmd or not os.path.isabs(cmd):
            return
        ffmpeg = Path(cmd)
        lib = ffmpeg.resolve().parents[1] / "lib/libx265.so.199"
        if hashlib.sha256(ffmpeg.read_bytes()).hexdigest() != "ea0ae686ce0a22e935b0e84c894a977a041d69878db47fe199abff726a1d8833":
            return
        if hashlib.sha256(lib.read_bytes()).hexdigest() != "9aaa8722262eb766d0244b559434a6719b69092594e54005aee890095ebdbf4c":
            return
        folder = Path(__file__).resolve().with_name("_ad_arm64")
        if any(c.isspace() or c == ":" for c in str(folder)):
            return
        if not (folder / "libx265.so.199").is_file() or not os.access(folder / "ffmpeg", os.X_OK):
            return
    except (OSError, IndexError, ValueError):
        return
    os.environ["_AD_ORIGINAL_FFMPEG"] = str(ffmpeg)
    os.environ["PATH"] = str(folder) + os.pathsep + os.environ["PATH"]
