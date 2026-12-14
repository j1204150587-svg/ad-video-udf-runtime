#!/usr/bin/env bash
# Build the 8-bit x265 3.5 ABI with AArch64 integer kernels from 4.3.
set -euo pipefail
cd "$(dirname "$0")"
test "$(uname -m)" = aarch64
for v in 3.5 4.3; do
    test -f "$v.tar.gz" || curl --fail -L "https://deb.debian.org/debian/pool/main/x/x265/x265_${v}.orig.tar.gz" -o "$v.tar.gz"
done
sha256sum -c <<'SHA'
e70a3335cacacbba0b3a20ec6fecd6783932288ebc8163ad74bcc9606477cae8  3.5.tar.gz
9cfc4c23d697c849d5bee6d2b2d1ee61221883b2736b76ec99e82df3b14068de  4.3.tar.gz
SHA
build=$(mktemp -d "$PWD/native.XXXXXX")
echo "building in $build"
mkdir "$build"/{old,new}
tar xf 3.5.tar.gz -C "$build/old" --strip-components=1
tar xf 4.3.tar.gz -C "$build/new" --strip-components=1
cd "$build"
python3 - <<'PY'
from pathlib import Path
import shutil
old = Path("old/source")
new = Path("new/source")
arm = Path("common/aarch64")
shutil.copytree(new / arm, old / arm, dirs_exist_ok=True)
def patch(file, before, after):
    f = old / file
    s = f.read_text()
    assert s.count(before) == 1, (file, before, s.count(before))
    f.write_text(s.replace(before, after))
patch("CMakeLists.txt", "-std=gnu++98", "-std=gnu++14")
common = (new / "common/common.h").read_text()
helper = common[common.index("static inline int8_t x265_signOf"):common.index("typedef int16_t  coeff_t")]
patch("common/common.h", "typedef int16_t  coeff_t", helper + "typedef int16_t  coeff_t")
patch(arm / "dct-prim.cpp", "BSF64(id_first, cmp_4bit)", "id_first = __builtin_ctzll(cmp_4bit)")
patch(arm / "dct-prim.cpp", "BSR64(id_last, cmp_4bit)", "id_last = __builtin_clzll(cmp_4bit) ^ 63")
# Some 4.3 butterflies subtract in 16 bits before widening. Keep the 3.5
# reference functions, which subtract in 32 bits, for these transforms.
# Changing just the 16x16 forward DCT reproduced a bitstream difference.
for registration in (
    "p.cu[BLOCK_8x8].dct   = dct8_neon;",
    "p.cu[BLOCK_16x16].dct = dct16_neon;",
    "p.cu[BLOCK_32x32].dct = dct32_neon;",
    "p.cu[BLOCK_8x8].idct   = idct8_neon;",
):
    patch(arm / "dct-prim.cpp", registration, "// Keep x265 3.5: " + registration)
patch(arm / "pixel-prim.cpp", "BSF(id, w0)", "id = __builtin_ctz(w0)")
patch("common/CMakeLists.txt", "set(C_SRCS asm-primitives.cpp pixel.h ipfilter8.h)",
      "set(C_SRCS asm-primitives.cpp pixel-prim.cpp filter-prim.cpp dct-prim.cpp loopfilter-prim.cpp intrapred-prim.cpp arm64-utils.cpp sao-prim.cpp filter-neon-dotprod.cpp pixel-prim-neon-dotprod.cpp filter-neon-i8mm.cpp)")
patch("common/CMakeLists.txt", "set(A_SRCS asm.S mc-a.S sad-a.S pixel-util.S ipfilter8.S)",
      "set(A_SRCS asm.S mc-a.S mc-a-common.S sad-a.S pixel-util.S pixel-util-common.S p2s.S p2s-common.S blockcopy8.S ssd-a.S ssd-a-common.S intrapred.S sad-neon-dotprod.S ssd-neon-dotprod.S)")
patch("CMakeLists.txt", "ARGS ${ARM_ARGS} -c ${ASM_SRC}", "ARGS ${ARM_ARGS} -DPIC -DHIGH_BIT_DEPTH=0 -DBIT_DEPTH=8 -DX265_NS=x265 -march=armv8.2-a+dotprod+i8mm -c ${ASM_SRC}")
for size in ("4x4", "8x4"):
    patch("common/pixel.cpp", f"    pixelcmp_t satd_{size} = x265_pixel_satd_{size}_neon;", "    // Dispatched by setupPixelPrimitives_neon.")
patch("common/primitives.h", "aarch64/pixel-util.h", "aarch64/fun-decls.h")
patch("common/primitives.h", "setupInstrinsicPrimitives", "setupIntrinsicPrimitives")
patch("common/primitives.cpp", "#if X265_ARCH_X86\n        setupInstrinsicPrimitives", "#if X265_ARCH_ARM64\n        setupIntrinsicPrimitives")
patch("common/cpu.cpp", "#elif X265_ARCH_ARM64\n    flags |= X265_CPU_NEON;", "#elif X265_ARCH_ARM64\n    flags |= X265_CPU_NEON | X265_CPU_NEON_DOTPROD | X265_CPU_NEON_I8MM;")
patch("x265.h", "/* ARM */", "/* ARM */\n#define X265_CPU_NEON_DOTPROD (1 << 5)\n#define X265_CPU_NEON_I8MM (1 << 6)")
PY
cmake -S old/source -B lib -DCMAKE_BUILD_TYPE=Release -DENABLE_CLI=OFF -DENABLE_ASSEMBLY=ON -DENABLE_SHARED=ON -DCMAKE_CXX_FLAGS="-march=armv8.2-a+dotprod+i8mm -DHAVE_NEON_DOTPROD=1 -DHAVE_NEON_I8MM=1 -include cstdint" -DCMAKE_SHARED_LINKER_FLAGS="-Wl,-z,defs"
cmake --build lib -j 20 --target x265-shared
sha256sum lib/libx265.so.199
