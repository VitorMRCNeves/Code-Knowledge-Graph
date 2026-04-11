import json
from pathlib import Path
from typing import Any

import networkx as nx

from ast_parser.parser import ClassNode, FileNode, FunctionNode, ModuleNode


class DependencyGraph:
    def __init__(self, data_path: str):
        self.data_path = Path(data_path) / "graph"
        self.data_path.mkdir(parents=True, exist_ok=True)
        self.graph = nx.DiGraph()
        self._load()

    def build_from_files(self, file_nodes: list[FileNode]):
        for file_node in file_nodes:
            self._add_file(file_node)
        self._resolve_relationships()
        self._save()

    def update_files(self, file_nodes: list[FileNode]):
        for file_node in file_nodes:
            self._remove_file(file_node.path)
            self._add_file(file_node)
        self._resolve_relationships()
        self._save()

    def remove_files(self, file_paths: list[str]):
        for file_path in file_paths:
            self._remove_file(file_path)
        self._save()

    def reset(self):
        self.graph = nx.DiGraph()
        self._save()

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        if node_id in self.graph.nodes:
            return dict(self.graph.nodes[node_id])
        return None

    def get_function(self, function_id: str) -> dict[str, Any] | None:
        return self.get_node(function_id)

    def find_symbols(self, symbol_name: str, node_types: list[str] | None = None) -> list[dict[str, Any]]:
        node_type_filter = set(node_types or [])
        results = []
        for node_id, data in self.graph.nodes(data=True):
            if data.get("name") != symbol_name and data.get("qualified_name") != symbol_name:
                continue
            if node_type_filter and data.get("node_type") not in node_type_filter:
                continue
            results.append(self._node_payload(node_id))
        return results

    def get_callers(self, node_id: str, depth: int = 2) -> list[dict]:
        if node_id not in self.graph.nodes:
            return []
        caller_ids = self._related_nodes(node_id, depth=depth, reverse=True, edge_types={"calls"})
        return [self._node_payload(caller_id) for caller_id in caller_ids]

    def get_callees(self, node_id: str, depth: int = 2) -> list[dict]:
        if node_id not in self.graph.nodes:
            return []
        callee_ids = self._related_nodes(node_id, depth=depth, reverse=False, edge_types={"calls"})
        return [self._node_payload(callee_id) for callee_id in callee_ids]

    def get_structure_neighbors(self, node_id: str) -> list[dict]:
        if node_id not in self.graph.nodes:
            return []
        neighbors = set()
        for source, target, data in self.graph.in_edges(node_id, data=True):
            if data.get("type") != "calls":
                neighbors.add(source)
        for source, target, data in self.graph.out_edges(node_id, data=True):
            if data.get("type") != "calls":
                neighbors.add(target)
        return [self._node_payload(neighbor_id) for neighbor_id in neighbors]

    def get_impact(self, file_path: str) -> dict[str, Any]:
        nodes_in_file = [
            node_id
            for node_id, data in self.graph.nodes(data=True)
            if data.get("file_path") == file_path and data.get("node_type") in {"class", "function", "method"}
        ]

        affected_dags = set()
        affected_symbols = set()

        for node_id in nodes_in_file:
            for caller in self.get_callers(node_id, depth=5):
                caller_id = caller.get("id")
                if not caller_id:
                    continue
                if caller.get("is_dag"):
                    affected_dags.add(caller_id)
                else:
                    affected_symbols.add(caller_id)

        return {
            "file": file_path,
            "symbols_defined": [self._node_payload(node_id) for node_id in nodes_in_file],
            "affected_dags": [self._node_payload(node_id) for node_id in affected_dags if node_id in self.graph.nodes],
            "affected_symbols": [self._node_payload(node_id) for node_id in affected_symbols if node_id in self.graph.nodes],
            "risk_level": "high" if affected_dags else ("medium" if affected_symbols else "low"),
        }

    def get_dag_list(self) -> list[dict]:
        return [
            dict(data)
            for _, data in self.graph.nodes(data=True)
            if data.get("is_dag")
        ]

    def get_class_list(self) -> list[dict]:
        return [
            dict(data)
            for _, data in self.graph.nodes(data=True)
            if data.get("node_type") == "class"
        ]

    def get_all_functions(self) -> list[dict]:
        return [
            dict(data)
            for _, data in self.graph.nodes(data=True)
            if data.get("node_type") in {"function", "method"}
        ]

    def get_indexable_nodes(self) -> list[dict]:
        return [
            dict(data)
            for _, data in self.graph.nodes(data=True)
            if data.get("node_type") in {"module", "class", "function", "method"}
        ]

    def get_ui_graph(self) -> dict[str, list[dict[str, Any]]]:
        nodes = []
        for node_id, data in self.graph.nodes(data=True):
            if data.get("node_type") not in {"module", "class", "function", "method"}:
                continue
            node_data = dict(data)
            node_data.setdefault("id", node_id)
            nodes.append(node_data)
        node_ids = {node["id"] for node in nodes}
        edges = [
            {"source": source, "target": target, "type": data.get("type", "calls")}
            for source, target, data in self.graph.edges(data=True)
            if source in node_ids and target in node_ids
        ]
        return {"nodes": nodes, "edges": edges}

    def stats(self) -> dict:
        nodes = list(self.graph.nodes)
        return {
            "total_nodes": len(nodes),
            "total_edges": self.graph.number_of_edges(),
            "file_count": sum(1 for node_id in nodes if self.graph.nodes[node_id].get("node_type") == "module"),
            "class_count": sum(1 for node_id in nodes if self.graph.nodes[node_id].get("node_type") == "class"),
            "function_count": sum(1 for node_id in nodes if self.graph.nodes[node_id].get("node_type") == "function"),
            "method_count": sum(1 for node_id in nodes if self.graph.nodes[node_id].get("node_type") == "method"),
            "dag_count": sum(1 for node_id in nodes if self.graph.nodes[node_id].get("is_dag")),
            "task_count": sum(1 for node_id in nodes if self.graph.nodes[node_id].get("is_task")),
        }

    def requires_rebuild(self) -> bool:
        if not self.graph.nodes:
            return False
        node_types = [data.get("node_type") for _, data in self.graph.nodes(data=True)]
        if any(not node_type for node_type in node_types):
            return True
        return "module" not in set(node_types)

    def _add_file(self, file_node: FileNode):
        if file_node.module:
            self._add_module(file_node.module)

        for class_node in file_node.classes:
            self._add_class(class_node)

        for function_node in file_node.functions:
            self._add_function(function_node)

        self._add_structure_edges(file_node)

    def _add_module(self, module_node: ModuleNode):
        self.graph.add_node(
            module_node.id,
            id=module_node.id,
            name=Path(module_node.path).stem,
            qualified_name=module_node.path,
            file_path=module_node.path,
            lineno=1,
            end_lineno=max(module_node.source_code.count("\n") + 1, 1),
            node_type="module",
            docstring=module_node.module_docstring or "",
            source_code=module_node.source_code,
            imports=module_node.imports,
            business_hints=module_node.business_hints,
            is_dag=module_node.is_dag_file,
            is_task=False,
        )

    def _add_class(self, class_node: ClassNode):
        self.graph.add_node(
            class_node.id,
            id=class_node.id,
            name=class_node.name,
            qualified_name=class_node.qualified_name,
            file_path=class_node.file_path,
            lineno=class_node.lineno,
            end_lineno=class_node.end_lineno,
            node_type="class",
            docstring=class_node.docstring or "",
            decorators=class_node.decorators,
            bases=class_node.bases,
            methods=class_node.methods,
            source_code=class_node.source_code,
            business_hints=class_node.business_hints,
            is_dag=False,
            is_task=False,
        )

    def _add_function(self, function_node: FunctionNode):
        node_type = "method" if function_node.is_method else "function"
        self.graph.add_node(
            function_node.id,
            id=function_node.id,
            name=function_node.name,
            qualified_name=function_node.qualified_name,
            file_path=function_node.file_path,
            lineno=function_node.lineno,
            end_lineno=function_node.end_lineno,
            node_type=node_type,
            class_name=function_node.class_name,
            docstring=function_node.docstring or "",
            decorators=function_node.decorators,
            args=function_node.args,
            calls=function_node.calls,
            source_code=function_node.source_code,
            business_hints=function_node.business_hints,
            is_method=function_node.is_method,
            is_dag=function_node.is_dag,
            is_task=function_node.is_task,
        )

    def _add_structure_edges(self, file_node: FileNode):
        module_id = f"{file_node.path}::module"
        for class_node in file_node.classes:
            self.graph.add_edge(module_id, class_node.id, type="contains")
            for base_name in class_node.bases:
                for base_id in self._node_ids_by_name(base_name, node_types={"class"}):
                    if base_id != class_node.id:
                        self.graph.add_edge(class_node.id, base_id, type="inherits")

        for function_node in file_node.functions:
            if function_node.class_name:
                class_id = f"{file_node.path}::{function_node.class_name}"
                self.graph.add_edge(class_id, function_node.id, type="defines")
            else:
                self.graph.add_edge(module_id, function_node.id, type="defines")

    def _remove_file(self, file_path: str):
        to_remove = [
            node_id
            for node_id, data in self.graph.nodes(data=True)
            if data.get("file_path") == file_path
        ]
        self.graph.remove_nodes_from(to_remove)

    def _resolve_relationships(self):
        call_edges = [
            (source, target)
            for source, target, data in self.graph.edges(data=True)
            if data.get("type") == "calls"
        ]
        self.graph.remove_edges_from(call_edges)

        name_to_ids: dict[str, list[str]] = {}
        qualified_name_to_ids: dict[str, list[str]] = {}
        for node_id, data in self.graph.nodes(data=True):
            name = data.get("name")
            qualified_name = data.get("qualified_name")
            if name:
                name_to_ids.setdefault(name, []).append(node_id)
            if qualified_name:
                qualified_name_to_ids.setdefault(qualified_name, []).append(node_id)

        for node_id, data in self.graph.nodes(data=True):
            if data.get("node_type") not in {"function", "method"}:
                continue

            class_name = data.get("class_name")
            for callee_name in data.get("calls", []):
                candidates = []
                if class_name:
                    candidates.extend(qualified_name_to_ids.get(f"{class_name}.{callee_name}", []))
                candidates.extend(name_to_ids.get(callee_name, []))

                for callee_id in candidates:
                    if callee_id == node_id:
                        continue
                    callee_type = self.graph.nodes[callee_id].get("node_type")
                    if callee_type not in {"class", "function", "method"}:
                        continue
                    self.graph.add_edge(node_id, callee_id, type="calls")

    def _related_nodes(self, node_id: str, depth: int, reverse: bool, edge_types: set[str]) -> list[str]:
        seen = set()
        frontier = {node_id}
        for _ in range(depth):
            next_frontier = set()
            for current_id in frontier:
                edge_iter = self.graph.in_edges(current_id, data=True) if reverse else self.graph.out_edges(current_id, data=True)
                for source, target, data in edge_iter:
                    if data.get("type") not in edge_types:
                        continue
                    related_id = source if reverse else target
                    if related_id in seen or related_id == node_id:
                        continue
                    seen.add(related_id)
                    next_frontier.add(related_id)
            frontier = next_frontier
            if not frontier:
                break
        return sorted(seen)

    def _node_ids_by_name(self, name: str, node_types: set[str] | None = None) -> list[str]:
        matches = []
        for node_id, data in self.graph.nodes(data=True):
            if data.get("name") != name:
                continue
            if node_types and data.get("node_type") not in node_types:
                continue
            matches.append(node_id)
        return matches

    def _node_payload(self, node_id: str) -> dict[str, Any]:
        payload = dict(self.graph.nodes[node_id])
        payload.setdefault("id", node_id)
        return payload

    def _save(self):
        data = nx.node_link_data(self.graph)
        (self.data_path / "graph.json").write_text(json.dumps(data, default=str))

    def _load(self):
        graph_file = self.data_path / "graph.json"
        if graph_file.exists():
            data = json.loads(graph_file.read_text())
            self.graph = nx.node_link_graph(data)
