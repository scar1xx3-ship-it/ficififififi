import importlib.util
import os
import sys

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if _BASE_DIR not in sys.path:
    sys.path.insert(0, _BASE_DIR)

_SCRIPT_PATH = os.path.join(_BASE_DIR, "5.py")
_SPEC = importlib.util.spec_from_file_location("ig_master_app", _SCRIPT_PATH)
_MODULE = importlib.util.module_from_spec(_SPEC)
sys.modules["ig_master_app"] = _MODULE
_SPEC.loader.exec_module(_MODULE)

app = _MODULE.app
application = app

if __name__ == "__main__":
    port = int(os.getenv("PORT", 10000))
    app.run(host="0.0.0.0", port=port, debug=False)
