@echo off
rem Double-click to update Lossless Press now, instead of waiting for the two-hourly run.
rem It asks GitHub to run the Rebuild workflow; the site is live a few minutes later.
gh workflow run rebuild.yml --repo mswihart/lossless-press && echo Update started. The site refreshes in a few minutes: https://github.com/mswihart/lossless-press/actions
echo.
pause
