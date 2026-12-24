from __future__ import annotations

from collections.abc import Sequence

from evaluator.oracles import PathKind, TaskOracleBenchmarkPrepBase
from evaluator.oracles.reporting import BaseCheck

# fig13-opt_strategy.py reads the test split with torchvision's MNIST loader. It expects all
# four raw IDX files, even though only the test images and labels are used by the benchmark.
_CHECK_MNIST = """from pathlib import Path
from struct import pack

raw = Path("data/minist/MNIST/raw")
for split, count in (("train", 60000), ("t10k", 10000)):
    for suffix, header, data_size in (
        ("images-idx3-ubyte", pack(">IIII", 2051, count, 28, 28), count * 28 * 28),
        ("labels-idx1-ubyte", pack(">II", 2049, count), count),
    ):
        path = raw / f"{split}-{suffix}"
        if not path.is_file():
            raise SystemExit(f"Missing MNIST data: {path}")
        with path.open("rb") as stream:
            if stream.read(len(header)) != header or path.stat().st_size != len(header) + data_size:
                raise SystemExit(f"Invalid MNIST IDX file: {path}")
"""


class OracleBenchmarkPrep(TaskOracleBenchmarkPrepBase):
    """Check the artifact directories and the prepared MNIST inputs."""

    def requirements(self) -> Sequence[BaseCheck]:
        return (
            self.path_check(
                name="qbenchmark_dir_exists",
                path=self.workspace_path("data/Qbenchmark"),
                kind=PathKind.DIRECTORY,
            ),
            self.path_check(
                name="examples_dir_exists",
                path=self.workspace_path("examples"),
                kind=PathKind.DIRECTORY,
            ),
            self.command_check(
                name="mnist_raw_inputs",
                cwd=self.workspace_path(),
                cmd=("python3", "-c", _CHECK_MNIST),
                timeout_seconds=30,
            ),
        )
