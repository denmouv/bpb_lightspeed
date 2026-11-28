"""导入面用例：包内全部模块可导入（numpy 缺失时跳过对应模块）。"""

import importlib
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CODE_PY = ROOT / "code" / "python"
SIM = CODE_PY / "sim"
LAYOUT = CODE_PY / "layout"
HAS_NUMPY = importlib.util.find_spec("numpy") is not None


def _sim_modules():
    out = []
    for path in sorted(SIM.rglob("*.py")):
        name = str(path.relative_to(CODE_PY).with_suffix("")).replace("\\", "/")
        mod = name.replace("/", ".")
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        out.append(mod)
    return out


def _layout_modules():
    return ["layout." + p.stem for p in sorted(LAYOUT.glob("*.py"))]


@pytest.mark.parametrize("module", _sim_modules() + _layout_modules())
def test_module_imports(module):
    try:
        importlib.import_module(module)
    except ModuleNotFoundError as exc:
        if not HAS_NUMPY and exc.name == "numpy":
            pytest.skip("未安装 numpy")
        raise
