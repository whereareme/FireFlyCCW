"""FireFlyCCW application foundation."""

import sys
from pathlib import Path

# Windows packages share a private Qt tree across environment repairs.
def _bundled_qt():
    prefix = Path(sys.prefix)
    if prefix.name == ".venv":
        return prefix.parent / "app/qt"
    if prefix.name == "python" and prefix.parent.name == "app":
        return prefix.parent / "qt"
    return None


QT_ROOT = _bundled_qt() if sys.platform == "win32" else None
if QT_ROOT and (QT_ROOT / "components.json").is_file():
    sys.path.insert(0, str(QT_ROOT))
else:
    QT_ROOT = None
