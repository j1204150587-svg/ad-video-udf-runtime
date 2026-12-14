"""Build the Linux/AArch64 wheel from the verified 8-bit x265 library."""
from base64 import urlsafe_b64encode
from hashlib import sha256
from pathlib import Path
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

root = Path(__file__).resolve().parent
native = Path(sys.argv[1]).read_bytes()
if native[:6] != b"\x7fELF\x02\x01" or native[18:20] != b"\xb7\x00":
    raise SystemExit("Expected an AArch64 ELF binary")
stem = "ad_daft_runtime-0.2.0"
info = stem + ".dist-info/"
files = {n:(root / n).read_bytes().replace(b"\r\n", b"\n") for n in
         ("ad_daft_boot.py", "ad_daft_plan.py", "ad_codec.py", "ad_media_parallel.py")}
files["ad_daft_runtime.pth"] = (b"import ad_daft_boot\nimport ad_codec; ad_codec.install()\n"
                               b"import ad_media_parallel; ad_media_parallel.install()\n")
files["_ad_arm64/ffmpeg"] = (root / "ffmpeg").read_bytes().replace(b"\r\n", b"\n")
files["_ad_arm64/libx265.so.199"] = native
files[info+"COPYING.x265"] = (root / "COPYING.x265").read_bytes()
files[info+"METADATA"] = b"""Metadata-Version: 2.1
Name: ad-daft-runtime
Version: 0.2.0
Summary: AD video plan fusion, parallel camera indexing and x265 3.5 with AArch64 kernels from 4.3
Requires-Python: >=3.10
Requires-Dist: daft==0.7.2
"""
files[info+"WHEEL"] = b"""Wheel-Version: 1.0
Generator: ad-daft-runtime
Root-Is-Purelib: false
Tag: py3-none-linux_aarch64
"""
record = []
for path, data in files.items():
    key = urlsafe_b64encode(sha256(data).digest()).decode("ascii").rstrip("=")
    record.append(f"{path},sha256={key},{len(data)}\n")
record.append(info+"RECORD,,\n")
files[info+"RECORD"] = "".join(record).encode()
out = root / (stem + "-py3-none-linux_aarch64.whl")
with ZipFile(out, "w") as archive:
    for path, data in files.items():
        entry = ZipInfo(path, (2026, 12, 14, 0, 0, 0))
        entry.create_system = 3
        entry.external_attr = (0o100755 if path.endswith("/ffmpeg") else 0o100644) << 16
        archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
print(out.name, sha256(out.read_bytes()).hexdigest(), "libx265", sha256(native).hexdigest())
