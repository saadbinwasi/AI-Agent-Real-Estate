"""
pages/admin.py - Single-URL /admin route for Streamlit Community Cloud.

Delegates to admin.py without disturbing standalone `streamlit run admin.py --server.port 8502`.
"""

import os
import runpy
import sys
import time
from pathlib import Path

os.environ["TZ"] = "Asia/Karachi"
try:
    time.tzset()
except Exception:
    pass

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

runpy.run_path(str(ROOT_DIR / "admin.py"), run_name="__main__")
