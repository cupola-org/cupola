from __future__ import annotations

# The oldest Python for the analysis scripts, and the third-party modules they import.
PYTHON_MIN_VERSION = (3, 7, 0)
REQUIRED_PY_MODULES = ("matplotlib", "numpy", "pandas", "scipy", "seaborn")

# The directory of the analysis scripts, which read the data by paths relative to it, and the
# scripts of the four scoped analyses.
ANALYSIS_DIR = "analysis"
ANALYSIS_SCRIPTS = ("cold_starts.py", "overhead.py", "overhead_storage.py", "invo_lat.py")
