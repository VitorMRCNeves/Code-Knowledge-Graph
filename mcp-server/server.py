import json
import os

import httpx
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server

GRAPHRAG_HOST = os.getenv("GRAPHRAG_HOST", "http://localhost:8000")

app = Server("de-agent")


def graphrag(method: str, endpoint: str, **kwargs) -> dict:
    with httpx.Client(timeout=30.0) as client:
        if method == "GET":
            response = client.get(f"{GRAPHRAG_HOST}{endpoint}", **kwargs)
        else:
            response = client.post(f"{GRAPHRAG_HOST}{endpoint}", **kwargs)
        response.raise_for_status()
        return response.json()


@app.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="search_codebase",
            description=(
                "Busca semantica no codigo indexado, incluindo modulos, classes, funcoes e metodos. "
                "Use para localizar regra de negocio aplicada ao codigo."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "n_results": {"type": "integer", "default": 5},
                    "node_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Opcional: filtre por module, class, function ou method.",
                    },
                },
                "required": ["query"],
            },
        ),
        types.Tool(
            name="get_function_context",
            description=(
                "Retorna contexto de um simbolo do codigo, incluindo callers, callees e vizinhanca estrutural. "
                "Aceita funcoes, metodos e classes."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "function_name": {
                        "type": "string",
                        "description": "Nome do simbolo, por exemplo calcular_margem ou MinhaClasse",
                    },
                    "node_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Opcional: restringe a busca para class, function ou method.",
                    },
                },
                "required": ["function_name"],
            },
        ),
        types.Tool(
            name="get_impact_analysis",
            description="Analisa o impacto de alterar um arquivo Python indexado.",
            inputSchema={
                "type": "object",
                "properties": {"file_path": {"type": "string"}},
                "required": ["file_path"],
            },
        ),
        types.Tool(
            name="list_dags",
            description="Lista DAGs indexadas.",
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        types.Tool(
            name="list_classes",
            description="Lista classes indexadas para explorar dominios e organizacao do codigo.",
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        types.Tool(
            name="get_graph_stats",
            description="Retorna estatisticas do grafo indexado.",
            inputSchema={"type": "object", "properties": {}, "required": []},
        ),
        types.Tool(
            name="reindex",
            description="Forca reindexacao do repositorio.",
            inputSchema={
                "type": "object",
                "properties": {"force": {"type": "boolean", "default": False}},
                "required": [],
            },
        ),
    ]


@app.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    try:
        if name == "search_codebase":
            result = graphrag(
                "POST",
                "/search",
                json={
                    "query": arguments["query"],
                    "n_results": arguments.get("n_results", 5),
                    "node_types": arguments.get("node_types"),
                },
            )
            return [types.TextContent(type="text", text=_format_search(result))]

        if name == "get_function_context":
            result = graphrag(
                "POST",
                "/function-context",
                json={
                    "symbol_name": arguments["function_name"],
                    "node_types": arguments.get("node_types"),
                },
            )
            return [types.TextContent(type="text", text=_format_context(result))]

        if name == "get_impact_analysis":
            result = graphrag(
                "POST", "/impact", json={"file_path": arguments["file_path"]}
            )
            return [types.TextContent(type="text", text=_format_impact(result))]

        if name == "find_similar_dags":
            result = graphrag(
                "POST",
                "/similar-dags",
                json={
                    "query": arguments["description"],
                    "n_results": arguments.get("n_results", 3),
                },
            )
            return [types.TextContent(type="text", text=_format_search(result))]

        if name == "list_dags":
            result = graphrag("GET", "/dags")
            return [
                types.TextContent(
                    type="text",
                    text=_format_symbol_list("DAGs", result.get("dags", [])),
                )
            ]

        if name == "list_classes":
            result = graphrag("GET", "/classes")
            return [
                types.TextContent(
                    type="text",
                    text=_format_symbol_list("Classes", result.get("classes", [])),
                )
            ]

        if name == "get_graph_stats":
            result = graphrag("GET", "/stats")
            return [types.TextContent(type="text", text=json.dumps(result, indent=2))]

        if name == "reindex":
            result = graphrag(
                "POST", "/reindex", json={"force": arguments.get("force", False)}
            )
            return [
                types.TextContent(
                    type="text",
                    text=f"Reindex complete.\n{json.dumps(result, indent=2)}",
                )
            ]

        return [types.TextContent(type="text", text=f"Unknown tool: {name}")]
    except httpx.HTTPError as exc:
        return [types.TextContent(type="text", text=f"GraphRAG service error: {exc}")]
    except Exception as exc:
        return [types.TextContent(type="text", text=f"Error: {exc}")]


def _format_search(result: dict) -> str:
    lines = []
    for index, item in enumerate(result.get("results", []), 1):
        metadata = item.get("metadata", {})
        graph = item.get("graph") or {}
        lines.append(
            f"[{index}] {metadata.get('node_type', 'symbol')}: "
            f"{metadata.get('qualified_name') or metadata.get('name', '?')} "
            f"(score: {item.get('score', 0):.2f})"
        )
        lines.append(
            f"    File: {metadata.get('file_path', '?')}:{metadata.get('lineno', '?')}"
        )
        if metadata.get("business_area"):
            lines.append(f"    Business area: {metadata.get('business_area')}")
        if metadata.get("business_summary"):
            lines.append(f"    Business summary: {metadata.get('business_summary')}")
        if metadata.get("business_keywords"):
            lines.append(f"    Keywords: {metadata.get('business_keywords')}")
        if graph.get("docstring"):
            lines.append(f"    Docstring: {graph['docstring'][:240]}")
        lines.append(
            f"    Lines: {graph.get('lineno', '?')}-{graph.get('end_lineno', '?')}"
        )
        lines.append("")
    return "\n".join(lines) if lines else "No results found."


def _format_context(result: dict) -> str:
    lines = []
    for item in result.get("results", []):
        symbol = item.get("symbol", {})
        lines.append(
            f"Symbol: {symbol.get('qualified_name') or symbol.get('name')} "
            f"[{symbol.get('node_type')}] in {symbol.get('file_path')}:{symbol.get('lineno')}"
        )
        if symbol.get("docstring"):
            lines.append(f"Docstring: {symbol.get('docstring')}")

        callers = item.get("callers", [])
        if callers:
            lines.append(f"Callers ({len(callers)}):")
            for caller in callers[:10]:
                lines.append(
                    f"  - {caller.get('qualified_name') or caller.get('name')} [{caller.get('node_type')}]"
                )

        callees = item.get("callees", [])
        if callees:
            lines.append(f"Callees ({len(callees)}):")
            for callee in callees[:10]:
                lines.append(
                    f"  - {callee.get('qualified_name') or callee.get('name')} [{callee.get('node_type')}]"
                )

        structure = item.get("structure", [])
        if structure:
            lines.append(f"Structure ({len(structure)}):")
            for neighbor in structure[:10]:
                lines.append(
                    f"  - {neighbor.get('qualified_name') or neighbor.get('name')} [{neighbor.get('node_type')}]"
                )
        lines.append("")
    return "\n".join(lines).strip() or "No context found."


def _format_impact(result: dict) -> str:
    lines = [
        f"File: {result.get('file')}",
        f"Risk level: {result.get('risk_level')}",
        "",
    ]
    symbols = result.get("symbols_defined", [])
    if symbols:
        lines.append(f"Defined symbols ({len(symbols)}):")
        for symbol in symbols[:20]:
            lines.append(
                f"  - {symbol.get('qualified_name') or symbol.get('name')} [{symbol.get('node_type')}]"
            )
        lines.append("")

    affected_dags = result.get("affected_dags", [])
    if affected_dags:
        lines.append(f"Affected DAGs ({len(affected_dags)}):")
        for dag in affected_dags[:20]:
            lines.append(f"  - {dag.get('qualified_name') or dag.get('name')}")
        lines.append("")

    affected_symbols = result.get("affected_symbols", [])
    if affected_symbols:
        lines.append(f"Affected symbols ({len(affected_symbols)}):")
        for symbol in affected_symbols[:20]:
            lines.append(
                f"  - {symbol.get('qualified_name') or symbol.get('name')} [{symbol.get('node_type')}]"
            )

    return "\n".join(lines).strip()


def _format_symbol_list(title: str, items: list[dict]) -> str:
    lines = [f"{title}: {len(items)}", ""]
    for item in items[:200]:
        lines.append(
            f"- {item.get('qualified_name') or item.get('name')} "
            f"({item.get('file_path')}:{item.get('lineno', '?')})"
        )
    return "\n".join(lines)


def _indent(text: str) -> str:
    return "\n".join(f"      {line}" for line in text.splitlines())


async def main():
    async with stdio_server() as (read_stream, write_stream):
        await app.run(read_stream, write_stream, app.create_initialization_options())


if __name__ == "__main__":
    import asyncio

    asyncio.run(main())
