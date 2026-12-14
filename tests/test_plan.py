"""Exercise the fused batch loop without a cluster or a Daft installation."""
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import ad_daft_plan as plan


class Series:
    def __init__(self, data):
        self.data = data

    @classmethod
    def from_pylist(cls, data, **kwargs):
        if kwargs["pyobj"] != "force":
            raise AssertionError("intermediate data must stay local")
        return cls(data)

    def to_pylist(self):
        return self.data


class Assembler:
    batch_size = 4
    return_dtype = "tensor"

    def __call__(self, series):
        return [tuple(items) for items in series.to_pylist()]


class PlanTests(unittest.TestCase):
    def test_original_calls_and_batch_boundaries(self):
        for role, fields in plan._INPUTS.items():
            if role == "TensorAssembler":
                continue
            with self.subTest(role=role), patch.dict(sys.modules, {"daft": SimpleNamespace(Series=Series)}):
                calls = []

                def decode(*args):
                    rows = list(zip(*(a.to_pylist() for a in args)))
                    calls.append(len(rows))
                    return rows

                decode.batch_size = 4
                decode.max_concurrency = 168
                config = {}
                def wrapper(**kwargs):
                    config.update(kwargs)
                    return lambda cls: cls
                daft = SimpleNamespace(cls=wrapper, method=SimpleNamespace(batch=lambda **kw: lambda fn: fn))
                def row(value):
                    return {key: (key, value) for key in fields}
                data = [[row(i) for i in range(6)], [row(1), row(1)]]
                expected = [tuple(tuple(r[k] for k in fields) for r in batch) for batch in data]
                for task in (True, False):
                    calls.clear()
                    config.clear()
                    pipeline = plan._make_pipeline(daft, role, decode, Assembler(), task)
                    self.assertEqual(pipeline(Series(data)), expected)
                    self.assertEqual(calls, [4, 2, 2])
                    self.assertEqual(config, {"use_process": False} if task else {"max_concurrency": 168})

    def test_fail_closed_for_unrecognized_daft_and_functions(self):
        self.assertFalse(plan.install(SimpleNamespace(__version__="unverified")))
        self.assertIsNone(plan._candidate(SimpleNamespace(_method=lambda: None), (), {}))


if __name__ == "__main__":
    unittest.main()
