#!/bin/zsh
set -euo pipefail

source_dir="${1:-$(cd "$(dirname "$0")/.." && pwd)}"
exec "$source_dir/scripts/deploy_release.sh" "$source_dir"
