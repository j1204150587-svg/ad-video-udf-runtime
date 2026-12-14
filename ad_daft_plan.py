"""Physical fusion of a verified Daft batch projection -> list aggregate -> batch projection.

Only the plan is changed. Both Python kernels are the actual Daft Func objects
from the user's expressions, invoked by Daft's eager batch binding API.
"""
from __future__ import annotations

import hashlib
import os
import sys
from functools import lru_cache, wraps
from pathlib import Path

_LOADER = "runner.ad_video_gop_dataloader"
_CONTAINER = "runner.ad_video_b1_container"
_SOURCES = {
    _LOADER: "d2410198ff8f1f7278e602bf9737887cbbc03f28b861f171c10248368849e48f",
    _CONTAINER: "7ece2b980e8ea0dbb57498de10bc5e79a34e08bf199b98cdd8f6df0e11b77df0",
}
_INPUTS = {
    "B2Decoder": ("group_stream", "targets", "ranges", "gops"),
    "B1ContainerDecoder": ("group_stream", "targets"),
    "EngineDecoder": ("targets",),
    "TensorAssembler": ("outs",),
}
_METHODS = {
    (_LOADER, "_make_b2.<locals>.B2Decoder.__call__"): "B2Decoder",
    (_LOADER, "_make_e.<locals>.EngineDecoder.__call__"): "EngineDecoder",
    (_CONTAINER, "_make_b1c.<locals>.B1ContainerDecoder.__call__"): "B1ContainerDecoder",
    (_LOADER, "_make_tensor_stage.<locals>.TensorAssembler.__call__"): "TensorAssembler",
}
_DAFT = {
    "udf/udf_v2.py": "d652ddd4b12e7e5dbb39b2fb0b5147b0761870c5b53bb283261facb68259b324",
    "dataframe/dataframe.py": "b33047a7eb57147508595a69d854ce7afdae1a8be5d634584a053cd2650ff353",
    "expressions/expressions.py": "72e79108f6d17813b4cf10cffc90a667141f843c958de07453cb0856797452cf",
}


@lru_cache(maxsize=12)
def _sha(filename):
    try:
        return hashlib.sha256(Path(filename).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    except OSError:
        return None


def _candidate(f, args, kwargs):
    method = f._method
    key = (getattr(method, "__module__", None), getattr(method, "__qualname__", None))
    role = _METHODS.get(key)
    if (role is None or kwargs or not f.is_batch or f.is_async or f.is_generator or f.unnest
            or f.gpus or f.use_process is not None or not f.max_concurrency
            or f.max_retries is not None or f.on_error is not None or not f.batch_size):
        return None
    if _sha(method.__code__.co_filename) != _SOURCES[key[0]]:
        return None
    if not all(hasattr(x, "is_column") and x.is_column() for x in args):
        return None
    return role if tuple(x.name() for x in args) == _INPUTS[role] else None


def _make_pipeline(daft, role, decode, assemble, task):
    fields = _INPUTS[role]
    kwargs = {"use_process": False} if task else {"max_concurrency": decode.max_concurrency}

    @daft.cls(**kwargs)
    class BatchPipeline:
        @daft.method.batch(return_dtype=assemble.return_dtype, batch_size=assemble.batch_size)
        def __call__(self, plans):
            # Daft's eager call binds the actual user's class once per worker instance.
            # The verified methods consume only Series.to_pylist(). Keep the large
            # intermediate binary buffers local using Daft's Python-object Series.
            from daft import Series
            result = []
            for batch in plans.to_pylist():
                decoded = []
                for start in range(0, len(batch), decode.batch_size):
                    part = batch[start:start + decode.batch_size]
                    args = [Series.from_pylist([row[k] for row in part], name=k, pyobj="force") for k in fields]
                    decoded.extend(decode(*args))
                result.extend(assemble(Series.from_pylist([decoded], name="outs", pyobj="force")))
            return result

    return BatchPipeline()


def install(daft):
    if daft.__version__ != "0.7.2" or getattr(daft, "_ad_plan_installed", False):
        return False
    root = Path(daft.__file__).parent
    if any(_sha(root / path) != sha for path, sha in _DAFT.items()):
        return False
    from daft.dataframe.dataframe import DataFrame, GroupedDataFrame
    from daft.expressions.expressions import Expression
    from daft.expressions.testing import expr_structurally_equal as eq
    from daft.udf.udf_v2 import Func
    from daft import col
    import daft.functions as F

    call, alias = Func.__call__, Expression.alias
    select, with_col = DataFrame.select, DataFrame.with_column
    aggregate, partition = GroupedDataFrame.agg, DataFrame.into_partitions

    @wraps(call)
    def tagged(f, *args, **kwargs):
        expr = call(f, *args, **kwargs)
        if isinstance(expr, Expression):
            role = _candidate(f, args, kwargs)
            if role:
                expr._ad_kernel = (role, f)
        return expr

    @wraps(alias)
    def named(expr, name):
        result = alias(expr, name)
        if hasattr(expr, "_ad_kernel"):
            result._ad_kernel = expr._ad_kernel
        return result

    @wraps(partition)
    def repartition(df, num):
        result = partition(df, num)
        result._ad_parts = num
        if hasattr(df, "_ad_agg"):
            result._ad_agg = df._ad_agg
        else:
            # Delay the first repartition until the lightweight lists are grouped.
            result._ad_input_builder = df._builder
        return result

    @wraps(with_col)
    def keyed(df, *args, **kwargs):
        result = with_col(df, *args, **kwargs)
        if (hasattr(df, "_ad_first") and not kwargs and len(args) == 2 and args[0] == "tensor_batch_id"
                and eq(args[1], col("out")["items"].get(0)["batch_id"])):
            result._ad_keyed = df._ad_first
        return result

    @wraps(aggregate)
    def grouped(g, *aggs):
        result = aggregate(g, *aggs)
        info = getattr(g.df, "_ad_keyed", None)
        if info and len(g.group_by) == 1 and eq(next(iter(g.group_by)), col("tensor_batch_id")):
            expected = [col("out").list_agg().alias("outs")]
            if info[1] == "B2Decoder":
                expected.extend((col("group_stream").list_agg().alias("group_streams"),
                                 col("ranges").list_agg().alias("ranges_l")))
            if len(aggs) == len(expected) and all(eq(a, b) for a, b in zip(aggs, expected)):
                result._ad_agg = info
        return result

    def fuse(df, output, assemble):
        source, role, decode = df._ad_agg
        parts = getattr(df, "_ad_parts", 0)
        if (parts < 2 or parts != getattr(source, "_ad_parts", None)
                or decode.max_concurrency != assemble.max_concurrency
                or daft.get_or_create_runner().name != "ray"):
            return None
        b2 = role == "B2Decoder"
        names = ["tensor_batch_id"] + (["group_streams", "ranges_l"] if b2 else [])
        if len(output) != len(names) or not all(eq(o, col(n)) for o, n in zip(output, names)):
            return None
        # Aggregate only small inputs. Stream IDs and ranges stay aligned for auditing.
        plan = F.to_struct(*(col(k) for k in _INPUTS[role]))
        aggs = [plan.list_agg().alias("_ad_plans")]
        if b2:
            aggs.extend((col("group_stream").list_agg().alias("group_streams"),
                         col("ranges").list_agg().alias("ranges_l")))
        batches = DataFrame(source._ad_input_builder).groupby("batch_id").agg(*aggs).into_partitions(parts)
        # A task projection needs no additional actor pool if the partition count
        # itself bounds concurrency. Fixed actor profiles keep their pool.
        task = (parts <= decode.max_concurrency and not os.environ.get("VOLC_PRIMARY_EXECUTION")
                and os.environ.get("VOLC_RAY_PROFILE", "smoke") == "smoke"
                and not os.environ.get("VOLC_RAY_PROFILE_FILE"))
        op = _make_pipeline(daft, role, decode, assemble, task)
        result = select(batches, col("batch_id").alias("tensor_batch_id"), *names[1:],
                        op(col("_ad_plans")).alias("t"))
        if os.environ.get("AD_DAFT_TRACE") == "1":
            print(f"[ad-daft] fused {role} -> TensorAssembler parts={parts} task={task}", file=sys.stderr)
        return result

    @wraps(select)
    def projected(df, *columns, **kwargs):
        original = select(df, *columns, **kwargs)
        if not columns or kwargs:
            return original
        marker = getattr(columns[-1], "_ad_kernel", None)
        if not marker:
            return original
        role, kernel = marker
        if role == "TensorAssembler":
            if hasattr(df, "_ad_agg") and columns[-1].name() == "t":
                try:
                    candidate = fuse(df, columns[:-1], kernel)
                except (TypeError, ValueError, AttributeError, NotImplementedError):
                    return original
                if candidate is not None:
                    return candidate
        elif columns[-1].name() == "out" and hasattr(df, "_ad_parts"):
            keep = {"B2Decoder": ("batch_id", "group_stream", "ranges"),
                    "EngineDecoder": ("batch_id",), "B1ContainerDecoder": ("batch_id", "group_stream")}
            if all(isinstance(x, str) for x in columns[:-1]) and columns[:-1] == keep[role]:
                original._ad_first = (df, role, kernel)
        return original

    Func.__call__, Expression.alias = tagged, named
    DataFrame.select, DataFrame.with_column = projected, keyed
    GroupedDataFrame.agg, DataFrame.into_partitions = grouped, repartition
    daft._ad_plan_installed = True
    return True
