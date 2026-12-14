"""Validate the encoder command filter without loading or executing x265."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

import ad_codec


class CodecTests(unittest.TestCase):
    def test_other_commands_and_unknown_builders_leave_path_alone(self):
        for argv in (["python"], ["test/build_nusc_h265_rosbag.py"], []):
            with patch.object(sys, "argv", argv), patch.dict(os.environ):
                original = dict(os.environ)
                ad_codec.install()
                self.assertEqual(dict(os.environ), original)

    @unittest.skipUnless(shutil.which("bash") and os.name == "posix", "requires POSIX Bash")
    def test_dispatch(self):
        # Intercept exec in Bash so a matching command never launches an encoder.
        script = Path(__file__).resolve().parents[1] / "ffmpeg"
        args = ("-hide_banner -loglevel error -y -f image2pipe -c:v mjpeg -framerate 12 -i - "
                "-c:v libx265 -preset medium -x265-params "
                "keyint=5:min-keyint=5:scenecut=0:open-gop=0:bframes=0:repeat-headers=1:info=0:"
                "pools=none:frame-threads=1:log-level=error -pix_fmt yuv420p -f hevc").split()
        args.append("camera output.hevc")
        for command, allowed in [(args, True), (["-version"], False), (args[:-1]+["out.mp4"], False),
                                 ([v if v != "medium" else "fast" for v in args], False)]:
            code = 'function exec() { echo "${LD_PRELOAD:-none}"; exit 0; }; source "$0"'
            result = subprocess.check_output(["bash", "-c", code, str(script), *command],
                                              env={"_AD_ORIGINAL_FFMPEG": "dummy"}, text=True)
            self.assertEqual(result.strip(), str(script.parent / "libx265.so.199") if allowed else "none")


if __name__ == "__main__":
    unittest.main()
