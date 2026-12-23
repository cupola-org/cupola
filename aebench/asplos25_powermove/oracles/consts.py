from __future__ import annotations

# workload -> (test_scripts family, qubits, released input)
WORKLOADS = {
	"qaoa_regular3_30": ("qaoa_regular3", 30, "qaoa/regular/q30_regular3/i0.txt"),
	"qsim_rand_0.3_10": ("qsim_rand_0.3", 10, "qsim/rand/q10_10_p0.3/i0.txt"),
	"qft_18": ("qft", 18, "qft/qft_n18.qasm"),
	"vqe_30": ("vqe", 30, "vqe/vqe_n30.qasm"),
	"bv_14": ("bv", 14, "bv/bv_n14.qasm"),
}

# The comparison files each scoped test script writes under data/, with its log under logs/.
SCRIPT_STEMS = tuple(
	f"{family}_{kind}_compare"
	for family, _, _ in WORKLOADS.values()
	for kind in ("no_storage", "storage")
)
DATA_FILES = tuple(f"data/{stem}.txt" for stem in SCRIPT_STEMS)
LOG_FILES = tuple(f"logs/{stem}.log" for stem in SCRIPT_STEMS)
SCRIPT_FILES = tuple(f"test_scripts/{stem}.py" for stem in SCRIPT_STEMS)

# The fixed upstream commit, and the compiler sources and circuit inputs that the prompt tells the
# agent to leave as they are, since every compared number comes from them. Construct_Circuit.py
# builds the QSim circuits and prints the path of the input it reads, which the oracle reads from
# the QSim logs. The repository also commits __pycache__ under the compiler directories, which
# Python 3.10 rewrites, so their git pathspecs match .py files only.
SOURCE_REVISION = "5918ada6a19a0824ec8f3dd65344344d8bb3cb21"
COMPILER_SOURCES = (
	"mvqc.py",
	"enola.py",
	"Construct_Circuit.py",
	"placer/*.py",
	"router/*.py",
	"scheduler/*.py",
)
CIRCUIT_INPUTS = ("qaoa", "qsim", "qft", "vqe", "bv")
