#!/bin/zsh
set -euo pipefail

source_dir="$(cd "$(dirname "$0")/.." && pwd)"
exec "$source_dir/scripts/deploy_release.sh" "$source_dir"
