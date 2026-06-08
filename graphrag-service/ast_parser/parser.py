import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


IGNORED_DIRS = {
    "__pycache__",
    "venv",
    ".venv",
    "node_modules",
    "tests",
    "test",
}
IGNORED_FILE_PREFIXES = ("test_",)
IGNORED_FILE_SUFFIXES = ("_test.py", "_tests.py")
IGNORED_CALL_NAMES = {
    "all",
    "any",
    "bool",
    "dict",
    "enumerate",
    "filter",
    "float",
    "getattr",
    "hasattr",
    "int",
    "isinstance",
    "len",
    "list",
    "map",
    "max",
    "min",
    "print",
    "range",
    "set",
    "sorted",
    "str",
    "sum",
    "tuple",
    "type",
    "zip",
}
IGNORED_ATTRIBUTE_CALLS = {
    "append",
    "copy",
    "extend",
    "get",
    "items",
    "keys",
    "lower",
    "setdefault",
    "split",
    "strip",
    "update",
    "upper",
    "values",
    "__init__",
    "execute",
}
BUSINESS_PATH_HINTS = {
    "landing",
    "bronze",
    "silver",
    "gold",
    "etl",
    "schema",
    "quality",
    "validator",
    "finance",
    "faturamento",
    "pedido",
    "cliente",
    "receita",
    "movimentacao",
    "risco",
    "posicao",
}


@dataclass
class FunctionNode:
    id: str
    name: str
    qualified_name: str
    file_path: str
    lineno: int
    end_lineno: int
    docstring: Optional[str]
    decorators: list[str]
    calls: list[str]
    args: list[str]
    source_code: str = ""
    class_name: Optional[str] = None
    is_method: bool = False
    is_task: bool = False
    is_dag: bool = False
    business_hints: list[str] = field(default_factory=list)


@dataclass
class ClassNode:
    id: str
    name: str
    qualified_name: str
    file_path: str
    lineno: int
    end_lineno: int
    docstring: Optional[str]
    decorators: list[str]
    bases: list[str]
    methods: list[str]
    source_code: str = ""
    business_hints: list[str] = field(default_factory=list)


@dataclass
class ModuleNode:
    id: str
    path: str
    imports: list[str] = field(default_factory=list)
    module_docstring: Optional[str] = None
    source_code: str = ""
    business_hints: list[str] = field(default_factory=list)
    is_dag_file: bool = False


@dataclass
class FileNode:
    path: str
    imports: list[str] = field(default_factory=list)
    functions: list[FunctionNode] = field(default_factory=list)
    classes: list[ClassNode] = field(default_factory=list)
    module: Optional[ModuleNode] = None
    is_dag_file: bool = False


class ASTParser:
    def __init__(self, repo_path: str, path_prefix: str = ""):
        self.repo_path = Path(repo_path)
        self.path_prefix = path_prefix.strip("/")

    def parse_file(self, file_path: str) -> Optional[FileNode]:
        path = Path(file_path)
        rel_path = str(path.relative_to(self.repo_path))
        if self._should_skip_path(path):
            return None
        indexed_path = (
            f"{self.path_prefix}/{rel_path}" if self.path_prefix else rel_path
        )

        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (SyntaxError, UnicodeDecodeError):
            return None

        imports = self._extract_imports(tree)
        is_dag_file = self._is_dag_file(tree, imports)
        business_hints = self._business_hints(indexed_path, ast.get_docstring(tree), source)
        source_excerpt = source[:4000]

        file_node = FileNode(
            path=indexed_path,
            imports=imports,
            is_dag_file=is_dag_file,
        )
        file_node.module = ModuleNode(
            id=f"{indexed_path}::module",
            path=indexed_path,
            imports=imports,
            module_docstring=ast.get_docstring(tree),
            source_code=source_excerpt,
            business_hints=business_hints,
            is_dag_file=is_dag_file,
        )
        file_node.classes = self._extract_classes(tree, source, indexed_path)
        file_node.functions = self._extract_functions(tree, source, indexed_path)
        return file_node

    def parse_repo(self) -> list[FileNode]:
        results = []
        for py_file in self.repo_path.rglob("*.py"):
            if self._should_skip_path(py_file):
                continue
            node = self.parse_file(str(py_file))
            if node:
                results.append(node)
        return results

    def _should_skip_path(self, path: Path) -> bool:
        rel_parts = path.relative_to(self.repo_path).parts
        if any(part.startswith(".") or part in IGNORED_DIRS for part in rel_parts[:-1]):
            return True
        file_name = path.name
        if any(file_name.startswith(prefix) for prefix in IGNORED_FILE_PREFIXES):
            return True
        if any(file_name.endswith(suffix) for suffix in IGNORED_FILE_SUFFIXES):
            return True
        return False

    def _extract_imports(self, tree: ast.AST) -> list[str]:
        imports = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(alias.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.append(node.module)
        return sorted(set(imports))

    def _extract_functions(
        self, tree: ast.AST, source: str, file_path: str
    ) -> list[FunctionNode]:
        functions = []
        source_lines = source.splitlines()

        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.append(
                    self._build_function_node(node, source_lines, file_path)
                )
            elif isinstance(node, ast.ClassDef):
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        functions.append(
                            self._build_function_node(
                                child,
                                source_lines,
                                file_path,
                                class_name=node.name,
                            )
                        )

        return functions

    def _build_function_node(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        source_lines: list[str],
        file_path: str,
        class_name: Optional[str] = None,
    ) -> FunctionNode:
        decorators = [
            self._decorator_name(decorator) for decorator in node.decorator_list
        ]
        is_task = any("task" in decorator for decorator in decorators)
        is_dag = any("dag" in decorator for decorator in decorators)
        args = [arg.arg for arg in node.args.args]
        end_lineno = getattr(node, "end_lineno", node.lineno)
        source_code = "\n".join(source_lines[node.lineno - 1 : end_lineno])
        qualified_name = f"{class_name}.{node.name}" if class_name else node.name

        return FunctionNode(
            id=f"{file_path}::{qualified_name}",
            name=node.name,
            qualified_name=qualified_name,
            file_path=file_path,
            lineno=node.lineno,
            end_lineno=end_lineno,
            docstring=ast.get_docstring(node),
            decorators=decorators,
            calls=self._extract_calls(node),
            args=args,
            source_code=source_code,
            class_name=class_name,
            is_method=class_name is not None,
            is_task=is_task,
            is_dag=is_dag,
            business_hints=self._business_hints(
                file_path, ast.get_docstring(node), source_code
            ),
        )

    def _extract_classes(
        self, tree: ast.AST, source: str, file_path: str
    ) -> list[ClassNode]:
        classes = []
        source_lines = source.splitlines()
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue

            end_lineno = getattr(node, "end_lineno", node.lineno)
            source_code = "\n".join(source_lines[node.lineno - 1 : end_lineno])
            methods = [
                child.name
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            ]
            classes.append(
                ClassNode(
                    id=f"{file_path}::{node.name}",
                    name=node.name,
                    qualified_name=node.name,
                    file_path=file_path,
                    lineno=node.lineno,
                    end_lineno=end_lineno,
                    docstring=ast.get_docstring(node),
                    decorators=[
                        self._decorator_name(decorator)
                        for decorator in node.decorator_list
                    ],
                    bases=[
                        self._expr_name(base)
                        for base in node.bases
                        if self._expr_name(base)
                    ],
                    methods=methods,
                    source_code=source_code,
                    business_hints=self._business_hints(
                        file_path, ast.get_docstring(node), source_code
                    ),
                )
            )

        return classes

    def _extract_calls(self, func_node: ast.AST) -> list[str]:
        calls = []
        for node in ast.walk(func_node):
            if not isinstance(node, ast.Call):
                continue
            name = self._call_name(node)
            if name:
                calls.append(name)
        return sorted(set(calls))

    def _call_name(self, node: ast.Call) -> Optional[str]:
        if isinstance(node.func, ast.Name):
            if node.func.id in IGNORED_CALL_NAMES:
                return None
            return node.func.id

        if isinstance(node.func, ast.Attribute):
            attr_name = node.func.attr
            if attr_name in IGNORED_ATTRIBUTE_CALLS:
                return None
            owner = self._expr_name(node.func.value)
            if owner in {"self", "cls"}:
                return attr_name
            return attr_name

        return None

    def _decorator_name(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Call):
            return self._decorator_name(node.func)
        return ""

    def _expr_name(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            parent = self._expr_name(node.value)
            return f"{parent}.{node.attr}" if parent else node.attr
        if isinstance(node, ast.Subscript):
            return self._expr_name(node.value)
        if isinstance(node, ast.Call):
            return self._expr_name(node.func)
        return ""

    def _is_dag_file(self, tree: ast.AST, imports: list[str]) -> bool:
        airflow_imports = any("airflow" in imp for imp in imports)
        has_dag_decorator = any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(
                "dag" in self._decorator_name(decorator)
                for decorator in node.decorator_list
            )
            for node in ast.walk(tree)
        )
        return airflow_imports or has_dag_decorator

    def _business_hints(
        self, file_path: str, docstring: Optional[str], source_code: str
    ) -> list[str]:
        text = " ".join(
            part for part in [file_path, docstring or "", source_code[:1200]] if part
        ).lower()
        hints = [hint for hint in BUSINESS_PATH_HINTS if hint in text]
        return sorted(set(hints))
