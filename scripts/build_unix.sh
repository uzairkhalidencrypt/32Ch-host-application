#!/usr/bin/env bash
set -euo pipefail

python3 -m venv .venv_build
source .venv_build/bin/activate
python3 -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller
pyinstaller --clean --noconfirm EEG32Host.spec
echo ""
echo "Built standalone executable inside ./dist/"
