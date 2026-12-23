#!/bin/bash
rm -rf resources/ public/ .hugo_build.lock
git add .
git commit -m "chore: rebuild site $(date '+%Y-%m-%d %H:%M')"
git push
sleep 1s
echo "Done!"
sleep 1s
