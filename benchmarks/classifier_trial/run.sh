#!/usr/bin/env bash
# Usage: benchmarks/classifier_trial/run.sh <output-root>
# Needs uv, tesseract on PATH, and network once to fetch the pinned weights.
set -euo pipefail
mkdir -p "$1"
root="$(cd "$1" && pwd)"
here="$(cd "$(dirname "$0")" && pwd)"

[ -x "$root/.venv/bin/python" ] || uv venv --python 3.12 "$root/.venv"
VIRTUAL_ENV="$root/.venv" uv pip install -q -r "$here/requirements.txt"
py="$root/.venv/bin/python"

HF_HOME="$root/hf" "$py" - <<'EOF'
from huggingface_hub import snapshot_download
for repo, rev in [("apple/mobilevit-small", "6c8612545dc98676d27bc518fa521d9e9af23e34"),
                  ("microsoft/dit-base", "9bc15e2112d775c8e8f5a88f4bba876f50b77892")]:
    snapshot_download(repo, revision=rev, allow_patterns=["config.json", "preprocessor_config.json", "pytorch_model.bin", "LICENSE", "README.md"])
EOF

cd "$here"
[ -f "$root/dataset/files.jsonl" ] || "$py" generate.py --out "$root/dataset"
HF_HUB_OFFLINE=1 TRANSFORMERS_VERBOSITY=error "$py" trial.py --data "$root/dataset" --out "$root/run" --hf-home "$root/hf/hub"
"$py" report.py --run "$root/run" --data "$root/dataset"
