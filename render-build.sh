#!/usr/bin/env bash
# Render build script: yalnızca hafif Python paketleri kurulur (tarayıcı motoru yok).
set -o errexit

pip install -r requirements.txt
