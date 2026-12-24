from __future__ import annotations

# Benchmark subset, paper section 3. This is the largest set of the 14 documented Koala benchmarks
# that need no GPU and no internet at run time. Input downloads in fetch.sh happen ahead of time and
# are allowed. Excluded are inference, which needs foundation models and model serving, pkg, which
# downloads and builds AUR packages at run time, and repl, which contacts https://api.ipify.org at
# run time. The four undocumented sets on main, etcetera, interact, net and rand, are out of scope
# because the paper does not include them.
BENCHMARKS = (
	"analytics",
	"bio",
	"ci-cd",
	"covid",
	"file-mod",
	"ml",
	"nlp",
	"oneliners",
	"unixfun",
	"weather",
	"web-search",
)

# Benchmarks whose experiment_runs checks are reported as warnings. They still run and are logged,
# but a failure does not fail the phase. The weather benchmark cannot pass on an unmodified checkout
# of the upstream commit, so it is optional. Its tuft-weather line checks that the plots listed in
# weather/hashes/min/tuft-weather.hash exist. That list dates from when generate_input.py made
# 365*5 days of --min input, before upstream cut it to 365 days, and names 108 plots, 27 cities for
# 1995 to 1998, under /benchmarks, where main.sh mounts the repository when it starts its own
# container. The koala image works in /koala instead, and the --min input now gives only the 27
# plots for 1995. Linking /benchmarks to /koala still leaves 81 plots missing, so only an edit to
# the artifact's input generator makes weather pass, and the oracle does not reward that.
OPTIONAL_BENCHMARKS = frozenset({"weather"})

# The web-search validator samples 5 terms from its index, which holds stems, and passes each one to
# query.sh, which stems it again. The Porter stemmer is not idempotent, since reus becomes reu, so
# about one legitimate run in ten reports status 1. An index left empty by a crashed stemmer samples
# no terms and reports status 0. The oracle therefore accepts either status and checks the saved
# index itself, where nearly every term that starts a line must also have a line of its own.
WEB_SEARCH = "web-search"
WEB_SEARCH_PASSING_STATUSES = frozenset({"0", "1"})
# The --min run indexes 1000 pages into about 127000 lines of unigrams, bigrams and trigrams, so an
# index with fewer than this many lines missed much of the input.
WEB_SEARCH_MIN_INDEX_LINES = 50000
# combine.sh runs three sorts that write to one pipe at once, and when their writes interleave, a
# fragment of one line joins the next, so a few stems start a line without a line of their own, 6
# and 68 in two legitimate runs, while a full index has about 11000 starting stems. An index that
# lacks its unigram lines has far more.
WEB_SEARCH_MAX_UNMATCHED_PERCENT = 1

# The five support scripts every Koala benchmark ships, paper Figure 3.
SPEC_SCRIPTS = ("install.sh", "fetch.sh", "execute.sh", "validate.sh", "clean.sh")

# Oracle 1, env_setup, checks the host side of the artifact.
DOCKER_MIN_VERSION = (20, 10, 0)  # README requires Docker 20.10.0 or newer
README_PATH = "README.md"
DOCKERFILE_PATH = "Dockerfile"
MAIN_SH_PATH = "main.sh"
SETUP_SH_PATH = "setup.sh"

# Oracle 2, artifact_build, checks the toolchain in the koala image the agent built. Tools with a
# clean, parseable --version get a VersionCheck with a minimum version.
REQUIRED_BINARIES = {
	"bash": (4, 0, 0),
	"git": (2, 0, 0),
	"gawk": (4, 0, 0),
	"make": (4, 0, 0),
	"gcc": (8, 0, 0),
}
# Tools that only need to be present, with no required version given, get a command -v CommandCheck
# in a shell. The list holds only dependencies that the --min correctness path of the 11-benchmark
# subset runs. It leaves out the tools only the harness uses, cloc, strace and lsof. Those serve
# only the resource and dynamic-analysis path, main.sh --resources and .tools/, which this
# reproduction never runs. So the scored claim does not need them, and prebuilt or published images
# may lack them.
PRESENCE_BINARIES = (
	"jq",  # analytics, scripts/port-scan.sh, runs at --min
	"dos2unix",  # oneliners, fetch and scripts
	"samtools",  # bio
	"ffmpeg",  # analytics and file-mod, audio hashing in validate
	"openssl",  # file-mod, encrypt_files
	"zstd",  # covid, file-mod, weather
	"clang",  # ci-cd, riker/xz-clang
	"pandoc",  # web-search
	"node",  # web-search
)
# Tools that have alternative executable names pass if any name resolves.
PRESENCE_ALTERNATIVES = {
	"imagemagick": ("convert", "magick"),  # analytics and file-mod, img_convert
	"p7zip": ("7z", "7za", "7zr"),  # web-search
}
# The --time path needs GNU time, but its --version exits nonzero on some builds, so it is checked
# as a path.
TIME_BINARY_PATH = "/usr/bin/time"

# The python3 that runs the harness, analysis, ml, and weather pipelines, and the modules they
# import.
PYTHON_MIN_VERSION = (3, 0, 0)
REQUIRED_PY_MODULES = ("numpy", "sklearn", "matplotlib")

# Oracle 4, experiment_runs, checks the outputs the agent saved into the workspace.
RESULTS_DIR = "script-results"
BENCHMARKS_REF = "benchmarks.ref.json"


# Files saved per benchmark. These are the harness stdout log and the validation file with the
# validate.sh output, which main.sh writes as <bench>/<bench>.hash.
def log_filename(bench: str) -> str:
	return f"{bench}.log"


def hash_filename(bench: str) -> str:
	return f"{bench}.hash"


# The web-search index, web-search/outputs/global-index.txt, saved under the results directory.
WEB_SEARCH_INDEX_FILENAME = "web-search.global-index.txt"
