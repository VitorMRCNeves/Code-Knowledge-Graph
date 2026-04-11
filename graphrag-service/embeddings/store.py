import asyncio
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chromadb
import httpx

log = logging.getLogger(__name__)

OLLAMA_HOST = os.getenv("OLLAMA_HOST", "http://localhost:11434")
EMBED_MODEL = os.getenv("EMBED_MODEL", "nomic-embed-text")
CLASSIFIER_MODEL = os.getenv("CLASSIFIER_MODEL", os.getenv("CHAT_MODEL", "qwen2.5:7b"))
ENABLE_BUSINESS_CLASSIFIER = (
    os.getenv("ENABLE_BUSINESS_CLASSIFIER", "false").lower() == "true"
)
EMBED_TIMEOUT_SECONDS = float(os.getenv("EMBED_TIMEOUT_SECONDS", "30"))
CLASSIFIER_TIMEOUT_SECONDS = float(os.getenv("CLASSIFIER_TIMEOUT_SECONDS", "180"))
EMBED_MAX_PARALLEL = int(os.getenv("EMBED_MAX_PARALLEL", "5"))
CLASSIFIER_MAX_PARALLEL = int(os.getenv("CLASSIFIER_MAX_PARALLEL", "1"))
EMBED_BATCH_SIZE = int(os.getenv("EMBED_BATCH_SIZE", "100"))

DEFAULT_BUSINESS_AREAS = {
    "landing": "data-ingestion",
    "bronze": "data-standardization",
    "silver": "data-curation",
    "gold": "business-rules",
    "quality": "data-quality",
    "validator": "data-quality",
    "schema": "data-contract",
    "finance": "financial-processing",
    "faturamento": "billing",
    "receita": "revenue",
    "pedido": "orders",
    "cliente": "customers",
    "movimentacao": "movements",
    "risco": "risk",
    "posicao": "positions",
}


def _post_json(path: str, payload: dict, timeout: float = 30.0) -> dict:
    response = httpx.post(f"{OLLAMA_HOST}{path}", json=payload, timeout=timeout)
    response.raise_for_status()
    return response.json()


def _get_embedding(text: str) -> list[float]:
    response = _post_json(
        "/api/embeddings",
        {"model": EMBED_MODEL, "prompt": text},
        timeout=EMBED_TIMEOUT_SECONDS,
    )
    return response["embedding"]


# def _classify_business_context(node: dict) -> dict[str, str | list[str]]:
#     fallback = _heuristic_business_context(node)
#     if not ENABLE_BUSINESS_CLASSIFIER:
#         return fallback

#     prompt = (
#         "Voce classifica codigo Python de pipelines de dados.\n"
#         "Responda SOMENTE em JSON valido com as chaves "
#         'business_area, business_summary, business_keywords, technical_role.\n'
#         "business_keywords deve ser uma lista curta de strings.\n"
#         "Se o contexto for insuficiente, use termos tecnicos neutros.\n\n"
#         f"Arquivo: {node.get('file_path', '')}\n"
#         f"Tipo: {node.get('node_type', '')}\n"
#         f"Nome: {node.get('qualified_name') or node.get('name', '')}\n"
#         f"Docstring: {node.get('docstring', '')}\n"
#         f"Codigo:\n{node.get('source_code', '')[:2200]}"
#     )

#     try:
#         response = _post_json(
#             "/api/generate",
#             {
#                 "model": CLASSIFIER_MODEL,
#                 "prompt": prompt,
#                 "stream": False,
#                 "format": "json",
#             },
#             timeout=CLASSIFIER_TIMEOUT_SECONDS,
#         )
#         parsed = json.loads(response["response"])
#         keywords = parsed.get("business_keywords") or fallback["business_keywords"]
#         if isinstance(keywords, str):
#             keywords = [part.strip() for part in keywords.split(",") if part.strip()]
#         return {
#             "business_area": parsed.get("business_area") or fallback["business_area"],
#             "business_summary": parsed.get("business_summary") or fallback["business_summary"],
#             "business_keywords": keywords or fallback["business_keywords"],
#             "technical_role": parsed.get("technical_role") or fallback["technical_role"],
#         }
#     except Exception as exc:
#         log.warning("Business classification failed for %s: %s", node.get("id"), exc)
#         return fallback


# def _heuristic_business_context(node: dict) -> dict[str, str | list[str]]:
#     hints = node.get("business_hints") or []
#     business_area = "application-logic"
#     for hint in hints:
#         mapped = DEFAULT_BUSINESS_AREAS.get(hint)
#         if mapped:
#             business_area = mapped
#             break

#     node_type = node.get("node_type", "function")
#     role_map = {
#         "module": "python-module",
#         "class": "class-definition",
#         "function": "business-function",
#         "method": "class-method",
#     }
#     technical_role = role_map.get(node_type, "code-symbol")

#     qualifiers = [
#         node.get("qualified_name") or node.get("name", ""),
#         node.get("docstring", ""),
#         node.get("file_path", ""),
#     ]
#     summary_source = ". ".join(part.strip() for part in qualifiers if part).strip(". ")
#     if not summary_source:
#         summary_source = f"{node_type} sem descricao explicita"

#     return {
#         "business_area": business_area,
#         "business_summary": summary_source[:280],
#         "business_keywords": hints[:6],
#         "technical_role": technical_role,
#     }


async def _run_in_parallel(items: list, worker_fn, max_workers: int = 5) -> list:
    loop = asyncio.get_event_loop()
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        tasks = [loop.run_in_executor(executor, worker_fn, item) for item in items]
        return await asyncio.gather(*tasks)


class EmbeddingStore:
    def __init__(self, data_path: str):
        chroma_path = str(Path(data_path) / "embeddings" / "chroma")
        Path(chroma_path).mkdir(parents=True, exist_ok=True)
        self.client = chromadb.PersistentClient(path=chroma_path)
        self.collection = self.client.get_or_create_collection(
            name="codebase",
            metadata={"hnsw:space": "cosine"},
        )

    def reset(self):
        try:
            self.client.delete_collection("codebase")
        except Exception:
            pass
        self.collection = self.client.get_or_create_collection(
            name="codebase",
            metadata={"hnsw:space": "cosine"},
        )

    async def upsert_nodes_async(self, nodes: list[dict]):
        print(nodes)
        if not nodes:
            return

        ids = []
        documents = []
        metadatas = []

        log.info("Preparing %s nodes for embedding...", len(nodes))
        for node in nodes:
            ids.append(node["id"])
            documents.append(self._node_to_document(node))
            metadatas.append(
                {
                    "name": node.get("name", ""),
                    "qualified_name": node.get("qualified_name", ""),
                    "file_path": node.get("file_path", ""),
                    "node_type": node.get("node_type", ""),
                    "class_name": node.get("class_name", "") or "",
                    "is_dag": str(node.get("is_dag", False)),
                    "is_task": str(node.get("is_task", False)),
                    "lineno": str(node.get("lineno", 0)),
                }
            )

        total = len(ids)
        batch_size = EMBED_BATCH_SIZE
        max_parallel = EMBED_MAX_PARALLEL
        log.info("Generating embeddings for %s nodes...", total)

        for index in range(0, total, batch_size):
            batch_ids = ids[index : index + batch_size]
            batch_docs = documents[index : index + batch_size]
            batch_meta = metadatas[index : index + batch_size]
            embeddings = await _run_in_parallel(
                batch_docs, _get_embedding, max_workers=max_parallel
            )
            self.collection.upsert(
                ids=batch_ids,
                embeddings=embeddings,
                documents=batch_docs,
                metadatas=batch_meta,
            )
            processed = min(index + batch_size, total)
            log.info("Embedding progress: %s/%s", processed, total)
            if processed < total:
                await asyncio.sleep(0.1)

    def upsert_nodes(self, nodes: list[dict]):
        if not nodes:
            return
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
        loop.run_until_complete(self.upsert_nodes_async(nodes))

    async def upsert_functions_async(self, functions: list[dict]):
        await self.upsert_nodes_async(functions)

    def upsert_functions(self, functions: list[dict]):
        self.upsert_nodes(functions)

    def delete_by_file(self, file_path: str):
        results = self.collection.get(where={"file_path": file_path})
        if results["ids"]:
            self.collection.delete(ids=results["ids"])

    def search(
        self,
        query: str,
        n_results: int = 5,
        filter_dag: bool = False,
        node_types: list[str] | None = None,
    ) -> list[dict]:
        embedding = _get_embedding(query)
        where_clauses = []
        if filter_dag:
            where_clauses.append({"is_dag": "True"})
        if node_types:
            if len(node_types) == 1:
                where_clauses.append({"node_type": node_types[0]})
            else:
                where_clauses.append(
                    {"$or": [{"node_type": node_type} for node_type in node_types]}
                )

        where = None
        if len(where_clauses) == 1:
            where = where_clauses[0]
        elif len(where_clauses) > 1:
            where = {"$and": where_clauses}

        count = self.collection.count()
        if count == 0:
            return []

        results = self.collection.query(
            query_embeddings=[embedding],
            n_results=min(n_results, count),
            where=where,
            include=["documents", "metadatas", "distances"],
        )

        output = []
        for index, doc_id in enumerate(results["ids"][0]):
            output.append(
                {
                    "id": doc_id,
                    "document": results["documents"][0][index],
                    "metadata": results["metadatas"][0][index],
                    "score": 1 - results["distances"][0][index],
                }
            )
        return output

    def count(self) -> int:
        return self.collection.count()

    def _node_to_document(self, node: dict) -> str:
        parts = [
            f"Symbol: {node.get('qualified_name') or node.get('name', '')}",
            f"Type: {node.get('node_type', '')}",
            f"File: {node.get('file_path', '')}",
        ]
        if node.get("class_name"):
            parts.append(f"Class: {node['class_name']}")
        if node.get("decorators"):
            parts.append(f"Decorators: {', '.join(node['decorators'])}")
        if node.get("bases"):
            parts.append(f"Bases: {', '.join(node['bases'])}")
        if node.get("args"):
            parts.append(f"Arguments: {', '.join(node['args'])}")
        if node.get("docstring"):
            parts.append(f"Docstring: {node['docstring']}")
        if node.get("imports"):
            parts.append(f"Imports: {', '.join(node['imports'][:20])}")
        if node.get("source_code"):
            parts.append(f"Code:\n{node['source_code'][:2200]}")
        return "\n".join(parts)

    def _node_to_text(
        self, node: dict, classification: dict[str, str | list[str]]
    ) -> str:
        parts = [
            f"Symbol: {node.get('qualified_name') or node.get('name', '')}",
            f"Type: {node.get('node_type', '')}",
            f"File: {node.get('file_path', '')}",
            f"Business area: {classification.get('business_area', '')}",
            f"Business summary: {classification.get('business_summary', '')}",
            f"Technical role: {classification.get('technical_role', '')}",
        ]
        keywords = classification.get("business_keywords", [])
        if keywords:
            parts.append(f"Business keywords: {', '.join(keywords)}")
        if node.get("is_dag"):
            parts.append("Runtime role: Airflow DAG")
        if node.get("is_task"):
            parts.append("Runtime role: Airflow Task")
        if node.get("class_name"):
            parts.append(f"Class: {node.get('class_name')}")
        if node.get("decorators"):
            parts.append(f"Decorators: {', '.join(node['decorators'])}")
        if node.get("bases"):
            parts.append(f"Bases: {', '.join(node['bases'])}")
        if node.get("args"):
            parts.append(f"Arguments: {', '.join(node['args'])}")
        if node.get("docstring"):
            parts.append(f"Docstring: {node['docstring']}")
        if node.get("imports"):
            parts.append(f"Imports: {', '.join(node['imports'][:20])}")
        if node.get("source_code"):
            parts.append(f"Code:\n{node['source_code'][:2200]}")
        return "\n".join(parts)
