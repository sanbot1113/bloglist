#!/bin/bash
set -euo pipefail
rm -rf resources/ public/ .hugo_build.lock
git add -A
git commit -m "chore: rebuild site $(date '+%Y-%m-%d %H:%M')" || echo "· 无改动可提交"
# 远端有定时抓取任务会自己提交，推之前先变基，避免 non-fast-forward
git pull --rebase --autostash
git push
echo "Done!"
