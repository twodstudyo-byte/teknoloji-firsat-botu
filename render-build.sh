#!/usr/bin/env bash
# Render build script: bağımlılıkları kurar ve Playwright Chromium'u hazırlar.
set -o errexit

pip install -r requirements.txt
python -m playwright install --with-deps chromium || python -m playwright install chromium
