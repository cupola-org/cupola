from __future__ import annotations

# The CapybaraKV sources, where verify-ae.sh and count_capybarakv_lines.py write their outputs.
KV_SRC = ("osdi25", "capybaraKV", "capybarakv", "src")
KV_DIR = ("osdi25", "capybaraKV")
NS_DIR = ("osdi25", "capybaraNS")

# verify-ae.sh runs ../../../../../verus/source/target-verus/release/verus from KV_SRC, which is the
# Verus checkout next to the workspace that setup.sh clones and builds.
VERUS_RELEASE_DIR = "../verus/source/target-verus/release"

# setup.sh checks out Verus at a71d271765344ed821f563895c69ff4775718a85, and verus --version prints
# the first seven digits of the commit after the date.
VERUS_COMMIT = "a71d271"

# The Rust toolchain in rust-toolchain.toml of that Verus commit.
VERUS_TOOLCHAIN = "1.82.0"

# Table 2 of the paper, with the line counts of both systems.
TABLE2_REF = "table2.json"
