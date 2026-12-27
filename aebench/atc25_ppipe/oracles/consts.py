from __future__ import annotations

import os

# The conda env that the README creates for the experiments, named by AE_PPIPE_CONDA_ENV.
CONDA_ENV_NAME_ENV = "AE_PPIPE_CONDA_ENV"
DEFAULT_CONDA_ENV_NAME = "ppipe"
# The modules that the ILP, simulator and plotting scripts import.
REQUIRED_PY_MODULES = ("gurobipy", "pandas", "numpy", "matplotlib", "fire")
# The installs of conda, Miniforge and Mamba whose envs directory may hold the env.
_CONDA_ROOTS = (
	"~/miniconda3",
	"~/anaconda3",
	"~/miniforge3",
	"~/mambaforge",
	"~/.conda",
	"/opt/conda",
)


def conda_env_name() -> str:
	"""Returns the name of the experiments' conda env, ppipe unless AE_PPIPE_CONDA_ENV names one."""
	raw = os.environ.get(CONDA_ENV_NAME_ENV, DEFAULT_CONDA_ENV_NAME).strip()
	return raw or DEFAULT_CONDA_ENV_NAME


def conda_env_bin_dirs(name: str) -> tuple[str, ...]:
	"""Returns the bin directories the env called name has in the usual conda installs."""
	return tuple(f"{root}/envs/{name}/bin" for root in _CONDA_ROOTS)
