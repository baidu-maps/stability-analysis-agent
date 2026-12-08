#!/usr/bin/env bash
# build_python_dist.sh — build and validate Python distributions for PyPI
#
# Usage:
#   bash scripts/pypi_release/build_python_dist.sh
#
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DIST_DIR="$ROOT_DIR/output/pypi_dist"

echo "==> repo : $ROOT_DIR"
echo "==> dist : $DIST_DIR"

python3 -m pip install -U pip --quiet
python3 -m pip install -U build twine --quiet

rm -rf "$DIST_DIR"
mkdir -p "$DIST_DIR"

cd "$ROOT_DIR"
python3 -m build --outdir "$DIST_DIR"
python3 -m twine check "$DIST_DIR"/*

echo "==> Wheel import check (isolated from the source tree)"
WHEEL="$(ls -1 "$DIST_DIR"/stability_analysis_agent-*-py3-none-any.whl)"
CHECK_DIR="$(mktemp -d)"
cleanup_check_dir() {
  rm -rf "$CHECK_DIR"
}
trap cleanup_check_dir EXIT
python3 -m zipfile -e "$WHEEL" "$CHECK_DIR"
for rel in \
  core/output/__init__.py \
  core/output/stage_artifacts.py \
  core/output/report.py \
  core/output/stack_resolve_report.py
do
  if [[ ! -f "$CHECK_DIR/$rel" ]]; then
    echo "ERROR: wheel is missing $rel" >&2
    exit 1
  fi
done
(
  cd "$CHECK_DIR"
  python3 -c "from core.output.stage_artifacts import save_analyze_round_artifact"
  python3 -c "import core.reasoning.analyze_pipeline"
)
echo "==> Wheel import check passed"

echo "==> Build complete:"
ls -lh "$DIST_DIR"

