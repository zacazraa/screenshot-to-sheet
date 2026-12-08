#!/bin/zsh
set -euo pipefail
/tmp/slipbot-deploy-current-fix.sh
/tmp/slipbot-switch-bot-to-test.sh
