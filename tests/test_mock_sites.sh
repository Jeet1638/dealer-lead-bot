#!/usr/bin/env bash
# Offline end-to-end test against six local mock dealer sites (no live submissions):
#  mock_site : JS-rendered inventory, modal form behind a CTA, honeypot, split phone, consent box
#  mock_site2: lead form inside a shadow DOM, two-step widget
#  mock_site3: review-page decoy link; first form never confirms, second one does
#  mock_site5: form re-renders right after opening (wipes typed values); confirmation is a SmartPath-style sales code
#  mock_site6: not a dealership (no inventory link, every platform path is 404) -> must FAIL with a clear reason
#  mock_site4: CarNow-style chat widget: "Yes" quick reply, then a contact card
cd "$(dirname "$0")/.."
rm -f /tmp/leads.log
python3 tests/check_api.py || exit 1
python3 tests/mock_server.py tests/mock_site 8765 & P1=$!
python3 tests/mock_server.py tests/mock_site2 8766 & P2=$!
python3 tests/mock_server.py tests/mock_site3 8767 & P3=$!
python3 tests/mock_server.py tests/mock_site4 8768 & P4=$!
python3 tests/mock_server.py tests/mock_site5 8769 & P5=$!
python3 tests/mock_server.py tests/mock_site6 8770 & P6=$!
sleep 1
python3 -m dealer_lead --headless http://127.0.0.1:8765/ http://127.0.0.1:8766/ http://127.0.0.1:8767/ http://127.0.0.1:8768/ http://127.0.0.1:8769/ http://127.0.0.1:8770/ --out /tmp/dlb-test-runs
echo "--- leads received by mock servers:"; cat /tmp/leads.log
kill $P1 $P2 $P3 $P4 $P5 $P6 2>/dev/null
wait 2>/dev/null
