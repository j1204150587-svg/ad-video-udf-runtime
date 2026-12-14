# AD Video UDF Runtime

为 [volc_operator_sim 的 run_ad_video.py](https://gitcode.com/XuanYuL5/volc_operator_sim/blob/8bd1ac5fe4103310250fdc9b276f356b6cf40383/scripts/pipelines/run_ad_video.py) 提供 Linux AArch64 运行时优化。平台在已有的两个 Python 环境中各安装一次，业务继续使用原脚本、原参数和原 UDF，无需增加装饰器、开关或启动脚本。

> **请使用 0.2.1。** 0.2.0 在 S10 预构建中有 15 路 HEVC 和 7 个 bag 与原版不同。用同一段输入逐项关闭 SIMD 内核后，单独恢复 x265 3.5 的 16×16 正向 DCT 即可消除该片段的差异。0.2.1 保留 3.5 的 8×8、16×16、32×32 正向 DCT 及 8×8 反向 DCT，避免在 16 位减法后才扩宽的风险。部署前需按下文对照自己的输入，不要更改基线指纹来绕过校验。

## 如何使能

先按上游说明准备好能独立运行原任务的主环境和媒体环境，包括数据、Ray、Daft、Lance、媒体 fork 及 FFmpeg。此仓库只提供加速组件。以下为验证过的组合。

- Linux AArch64，CPython 3.11.18，Daft 0.7.2，Ray 2.48.0。主进程、媒体进程及 Ray worker 均需能加载对应环境的 `site-packages`。
- 编码加速要求所有核支持 `asimd asimddp i8mm atomics asimdhp`，FFmpeg 5.1 搭配 x265 3.5+1、ABI 199。实测 conda 包为 `ffmpeg-5.1.0-gpl_h7bca69d_101` 和 `x265-3.5-hfb1330e_4`，原始可执行文件和库的 SHA-256 必须与 [ad_codec.py](ad_codec.py) 一致。版本号相同也可能是不同构建。
- 在目标架构上编译，需要 Bash、curl、tar、sha256sum、Python 3、支持 DotProd 和 I8MM 的 GCC/G++、CMake 及 make。验证时使用 GCC 12.3.1 和 CMake 3.27.9。使用不含空格和冒号的安装路径。

### 1. 构建 wheel

```bash
git clone https://github.com/j1204150587-svg/ad-video-udf-runtime.git
cd ad-video-udf-runtime
set -eo pipefail
RUNTIME_DIR="$PWD"
python3 -B -m unittest discover -s tests -v
bash build_native.sh 2>&1 | tee build.log
build_dir=$(sed -n 's/^building in //p' build.log | tail -1)
test -n "$build_dir"
python3 build_wheel.py "$build_dir/lib/libx265.so.199"
```

构建脚本下载并校验 x265 3.5 和 4.3 源码。离线构建可将同一版本的 Debian 原始源码包以 `3.5.tar.gz` 和 `4.3.tar.gz` 放在仓库根目录。脚本会检查 SHA-256。

推荐在系统工具链环境编译。如果 CMake 启动时报 OpenSSL 符号错误，检查 `LD_LIBRARY_PATH` 是否混入了其他环境的依赖。可以仅对构建命令使用 `env -u LD_LIBRARY_PATH bash build_native.sh`。

### 2. 在两个环境安装

把下面两个路径换成现有任务使用的主解释器和 `--media-python` 解释器。使用独立虚拟环境，保留原依赖。多节点部署需同步各节点对应环境。

```bash
MAIN=/path/to/main-env/bin/python
MEDIA=/path/to/media-env/bin/python
wheel="$RUNTIME_DIR/ad_daft_runtime-0.2.1-py3-none-linux_aarch64.whl"
for py in "$MAIN" "$MEDIA"; do
    "$py" -m pip install --no-deps "$wheel"
    "$py" -c 'import sys, daft, importlib.metadata as m; print(sys.executable, m.version("ad-daft-runtime"), daft.__version__, getattr(daft, "_ad_plan_installed", False))'
done
```

最后一列为 `True` 表示 Daft 钩子已加载。安装后在新进程中启动作业，常驻 worker 需重新启动。Python 在启动时执行 `.pth`，使用 `python -S` 会跳过该步骤。无需全局设置 `LD_PRELOAD` 或替换系统 FFmpeg。

### 3. 照常运行并验证

直接在上游仓库执行原命令。下面展示默认任务的示例，需先设置数据和依赖路径变量，输出指向新目录。已有可运行命令可以原样沿用。

```bash
cd /path/to/volc_operator_sim
"$MAIN" scripts/pipelines/run_ad_video.py --task tasks/pipeline_ad_video.json \
    --nusc-root "$NUSC_ROOT" --official "$OFFICIAL" \
    --media-fork-root "$MEDIA_FORK_ROOT" --media-python "$MEDIA" \
    --out-dir "$OUT"
```

只在诊断时，在原命令前执行 `export AD_DAFT_TRACE=1`，结束后执行 `unset AD_DAFT_TRACE`。在输出目录的子进程日志中检查实际命中情况。

```bash
grep -RE '\[ad-codec\]|\[ad-daft\]' "$OUT" --include='*.log'
```

| 日志标记 | 优化阶段 | 实现与边界 |
| --- | --- | --- |
| `[ad-codec]` | HEVC 编码及 bag 构建 | 保留 x265 3.5 的编码主流程和参数，移植 4.3 的 NEON、DotProd、I8MM 整数内核。仅在匹配脚本、CPU、程序哈希及完整编码参数时，在该 FFmpeg 子进程加载专用库。版本探针使用原库。 |
| `[ad-daft] media import` | 媒体索引 | 对已验证的本地 Lance 适配器按相机流分组，最多 6 路并行执行原导入逻辑，按首次出现顺序合并后写表一次。 |
| `[ad-daft] fused` | 解码至张量组装 | 核对 Daft、业务模块指纹和算子结构，先聚合小型读取计划，再在同一 worker 调用原始解码和组装函数，减少 RGB 中间数据传输。指定 Ray 资源配置文件时保留 actor 池。 |

各优化独立匹配。不匹配的路径继续执行原逻辑。已开始的导入失败会向上报错。钩子加载成功不代表三个阶段均命中。请用独立输出目录比较原版与优化版的 HEVC、bag、请求、读取区间、媒体索引、最终 RGB 哈希及所有原有校验结果。未通过校验时不要计入性能结果。

保留一次未安装组件时的输出目录 `BASELINE_OUT`，在相同档位、相同数据和相同参数下运行优化版。下面的命令用标准库按相对路径逐个核对两侧的 HEVC 和 bag 文件。即使入湖未通过，也可以运行它。

```bash
python3 "$RUNTIME_DIR/compare_build.py" "$BASELINE_OUT" "$OUT"
```

返回码 0 表示两边编码文件的路径和 SHA-256 一致，1 表示存在差异、空文件或缺少某类文件，2 表示参数或文件访问错误。还需确认两边输出数量符合预期，并独立检查下游结果。

### 4. 回退

```bash
for py in "$MAIN" "$MEDIA"; do
    "$py" -m pip uninstall -y ad-daft-runtime
done
```

卸载后重新启动作业和常驻 worker。

## 已验证的结果

### 0.2.1 的默认任务

在 0.2.1 上用上游默认任务做了一组串行 A/B，入口 `run_wall_s` 从 197.65 秒降至 119.33 秒，降低 **39.63%**。两次均从原始图像重建，6 路 HEVC、1 个 bag 逐文件一致，E 和 B1c 每路 216 个目标结果按原始顺序一致。

仅传入任务文件和必要路径，保持 S0、12 批、16 核、4 分区等默认设置。构建从 140.534 秒降至 81.897 秒，媒体索引从 15.746 秒降至 4.453 秒，E 和 B1c 计时轮分别降低 45.46% 和 53.50%。入湖从 8.016 秒增至 8.139 秒，增加 1.53%。整链外部进程时间从 197.782 秒降至 119.459 秒。该测量为 `formal=false`，样本仅一对。

### 0.2.1 的 S10 缩档对照

在 nuScenes mini 的 10 个场景、60 路相机流、14,008 帧上，用相同的 RGB24 任务和编码参数从原始 JPEG 各自重建。原版和优化版的 60 个 HEVC 和 10 个 bag 的 SHA-256 逐文件相同，都通过了用本机原版输出冻结的独立测试档校验。媒体表按业务键检查 14,068 行，核实并归一化输出目录相关的 URI 和派生 ID 后全字段一致。两条路线各 5,400 个目标的结果表按原始顺序逐行一致。

| 测量项 | 原版 | 0.2.1 | 耗时降幅 |
| --- | ---: | ---: | ---: |
| 入口 `run_wall_s`，含预热 | 917.05 s | 430.26 s | **53.08%** |
| 编码及 bag 构建 | 212.46 s | 141.07 s | 33.60% |
| 入湖 | 104.30 s | 103.69 s | 0.59% |
| 媒体索引准备 | 175.51 s | 33.92 s | 80.67% |
| E 计时轮 | 87.56 s | 21.83 s | 75.07% |
| B1c 计时轮 | 92.64 s | 30.53 s | 67.05% |

这是一组先原版、后优化版的串行测量。168 核，84 分区，UDF 并发 168，批量 4，1 轮预热、1 轮计时。整链包含预热和启动等开销，分段仅列主要阶段，未逐项做消融。两边均为 `formal=false`。缩档使用 S10、300 批、单窗口、144 GiB Ray 预算和 48 GiB 对象存储。正式 BM-AD-05 使用 S100、15,000 批、10 窗口、1,344 GiB 和 600 GiB。缩档基线出现 Ray 对象落盘，减少中间传输的收益可能更大。其他数据、软件构建和资源配置需重新验证。

### 历史版本 0.2.0 的默认 S0 对照

12 批、6 路相机、16 核、4 分区，两组按 AB 和 BA 顺序运行，各自重新构建输入。入口 `run_wall_s` 的两组均值从 200.176 秒降至 112.241 秒，降低 **43.93%**。每组 6 路码流和 1 个 bag 的 SHA-256 相同，E 和 B1c 每路 216 个目标结果相同。两组使用不同核集且运行时间有重叠，样本有限。该结果为 `formal=false` 的专项测量，不能外推至 [BM-AD-05](https://gitcode.com/XuanYuL5/volc_operator_sim/blob/master/baselines/v1/cases/BM-AD-05.md)。

参考 [python-udf-jit](https://github.com/sisibeloved/python-udf-jit) 的延迟接入思路。此版本不依赖或启用 CinderX。仓库中的单元测试使用模拟依赖检查调度、批次、顺序和回退逻辑，真实数据验证仍需上游环境。

## 第三方源码

[build_native.sh](build_native.sh) 记录了从 [Debian x265 源码包](https://deb.debian.org/debian/pool/main/x/x265/) 构建修改版库的全部步骤，修改在本地临时构建目录内完成。x265 许可见 [COPYING.x265](COPYING.x265)。分发含修改版 x265 的二进制文件时须遵守适用许可及对应源码提供要求。仓库不包含业务代码、数据集、预编译库或 wheel。
