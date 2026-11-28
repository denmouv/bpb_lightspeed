"""用例公共配置：把 `code/python` 加入导入路径。"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CODE_PY = ROOT / "code" / "python"
if str(CODE_PY) not in sys.path:
    sys.path.insert(0, str(CODE_PY))
