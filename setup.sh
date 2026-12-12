#!/usr/bin/env bash
# One-time setup: virtualenv + Patchright/Playwright + Chromium
set -e
cd "$(dirname "$0")"
python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
python -m patchright install chromium
python -m playwright install chromium
echo "Setup done. Run:  source .venv/bin/activate && python -m dealer_lead https://www.example-dealer.com"
