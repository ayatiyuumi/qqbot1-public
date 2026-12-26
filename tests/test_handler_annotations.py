"""Python 3.14 会在注册命令时计算注解。缺名字会让整个插件导入失败。"""
import ast
import builtins
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1] / "src" / "plugins"
_BUILTINS = set(dir(builtins))


def _future_annotations(tree: ast.AST) -> bool:
    for node in getattr(tree, "body", []):
        if not isinstance(node, ast.ImportFrom) or node.module != "__future__":
            continue
        if any(alias.name == "annotations" for alias in node.names):
            return True
    return False


def _is_type_checking(test: ast.AST) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _bind_names(tree: ast.AST) -> set[str]:
    names = set(_BUILTINS)
    for node in tree.body:
        if isinstance(node, ast.If) and _is_type_checking(node.test):
            continue
        children = (
            [node]
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            else ast.walk(node)
        )
        for child in children:
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                for alias in child.names:
                    names.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(child.name)
            elif isinstance(child, ast.Assign):
                for target in child.targets:
                    if isinstance(target, ast.Name):
                        names.add(target.id)
            elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                names.add(child.target.id)
    return names


def _annotation_names(node: ast.AST) -> set[str]:
    found: set[str] = set()
    if node is None:
        return found
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            found.add(child.id)
    return found


def _undefined_annotations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    if _future_annotations(tree):
        return []
    defined = _bind_names(tree)
    problems = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        annotations = [node.returns, *(arg.annotation for arg in node.args.args)]
        annotations.extend(arg.annotation for arg in node.args.kwonlyargs)
        if node.args.vararg is not None:
            annotations.append(node.args.vararg.annotation)
        if node.args.kwarg is not None:
            annotations.append(node.args.kwarg.annotation)
        missing = sorted(
            name for annotation in annotations
            for name in _annotation_names(annotation)
            if name not in defined
        )
        if missing:
            problems.append(f"{path.name}:{node.lineno} {node.name} 缺少 {', '.join(missing)}")
    return problems


class HandlerAnnotationTests(unittest.TestCase):
    def test_command_annotations_resolve_without_future_import(self):
        problems = []
        for path in _ROOT.rglob("*.py"):
            if any(part.startswith(".") or part == "__pycache__" for part in path.parts):
                continue
            problems.extend(_undefined_annotations(path))
        self.assertEqual(problems, [])
