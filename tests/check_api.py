"""Static check: every __dlb.<fn> the runner calls is exported by page_logic.js.
(A missing export fails silently at runtime - ev() returns the default - so check it here.)"""
import re, sys
from pathlib import Path
root = Path(__file__).resolve().parent.parent / "dealer_lead"
js = (root / "page_logic.js").read_text()
py = (root / "runner.py").read_text()
export = js[js.index("window.__dlb = {"):]
export = export[:export.index("};")]
exported = set(re.findall(r"\b([A-Za-z_]\w*)\b\s*(?=[,:\n])", export))
used = set(re.findall(r"__dlb\.(\w+)", py))
missing = sorted(used - exported)
if missing:
    print("MISSING exports:", missing); sys.exit(1)
print(f"OK: all {len(used)} page functions used by runner.py are exported")
