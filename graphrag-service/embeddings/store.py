import asyncio
import json
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import chromadb
import httpx
from chromadb.config import Settings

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
EMBED_MIN_BATCH_SIZE = int(os.getenv("EMBED_MIN_BATCH_SIZE", "1"))
DOCSTRING_LIMIT = int(os.getenv("EMBED_DOCSTRING_LIMIT", "500"))
IMPORT_LIMIT = int(os.getenv("EMBED_IMPORT_LIMIT", "12"))
INCLUDE_CODE_CHUNKS = os.getenv("EMBED_INCLUDE_CODE_CHUNKS", "true").lower() == "true"
INLINE_SOURCE_LIMIT = int(os.getenv("EMBED_INLINE_SOURCE_LIMIT", "1200"))
CODE_CHUNK_LINES = int(os.getenv("EMBED_CODE_CHUNK_LINES", "80"))
CODE_CHUNK_OVERLAP = int(os.getenv("EMBED_CODE_CHUNK_OVERLAP", "10"))
CODE_CHUNK_CHAR_LIMIT = int(os.getenv("EMBED_CODE_CHUNK_CHAR_LIMIT", "4000"))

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


def _http_timeout(seconds: float) -> float | None:
    return None if seconds <= 0 else seconds


def _post_json(path: str, payload: dict, timeout: float | None = 30.0) -> dict:
    response = httpx.post(f"{OLLAMA_HOST}{path}", json=payload, timeout=timeout)
    response.raise_for_status()
    return response.json()


def _get_embedding(text: str) -> list[float]:
    response = _post_json(
        "/api/embeddings",
        {"model": EMBED_MODEL, "prompt": text},
        timeout=_http_timeout(EMBED_TIMEOUT_SECONDS),
    )
    return response["embedding"]


def _get_embeddings(texts: list[str]) -> list[list[float]]:
    response = _post_json(
        "/api/embed",
        {"model": EMBED_MODEL, "input": texts},
        timeout=_http_timeout(EMBED_TIMEOUT_SECONDS),
    )
    return response["embeddings"]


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
        self.client = chromadb.PersistentClient(
            path=chroma_path,
            settings=Settings(anonymized_telemetry=False),
        )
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
        if not nodes:
            return

        ids = []
        documents = []
        metadatas = []

        log.info("Preparing %s nodes for embedding...", len(nodes))
        for node in nodes:
            for record in self._node_to_embedding_records(node):
                ids.append(record["id"])
                documents.append(record["document"])
                metadatas.append(record["metadata"])

        total = len(ids)
        batch_size = EMBED_BATCH_SIZE
        log.info("Generating embeddings for %s nodes...", total)

        for index in range(0, total, batch_size):
            batch_ids = ids[index : index + batch_size]
            batch_docs = documents[index : index + batch_size]
            batch_meta = metadatas[index : index + batch_size]
            upserted = await self._upsert_embedding_batch(
                batch_ids,
                batch_docs,
                batch_meta,
            )
            processed = min(index + batch_size, total)
            log.info(
                "Embedding progress: %s/%s (upserted=%s)",
                processed,
                total,
                upserted,
            )
            if processed < total:
                await asyncio.sleep(0.1)

    async def _upsert_embedding_batch(
        self,
        ids: list[str],
        documents: list[str],
        metadatas: list[dict],
    ) -> int:
        if not ids:
            return 0

        try:
            embeddings = await asyncio.get_event_loop().run_in_executor(
                None, _get_embeddings, documents
            )
            if len(embeddings) != len(ids):
                raise RuntimeError(
                    f"Ollama returned {len(embeddings)} embeddings for {len(ids)} documents"
                )
            self.collection.upsert(
                ids=ids,
                embeddings=embeddings,
                documents=documents,
                metadatas=metadatas,
            )
            return len(ids)
        except (httpx.TimeoutException, httpx.HTTPError, RuntimeError) as exc:
            if len(ids) <= max(EMBED_MIN_BATCH_SIZE, 1):
                log.warning(
                    "Skipping embedding after failure id=%s file=%s line=%s chars=%s error=%s",
                    ids[0],
                    metadatas[0].get("file_path"),
                    metadatas[0].get("lineno"),
                    len(documents[0]),
                    exc,
                )
                return 0

            midpoint = len(ids) // 2
            log.warning(
                "Embedding batch failed for %s docs; retrying as %s + %s. Error: %s",
                len(ids),
                midpoint,
                len(ids) - midpoint,
                exc,
            )
            left = await self._upsert_embedding_batch(
                ids[:midpoint],
                documents[:midpoint],
                metadatas[:midpoint],
            )
            right = await self._upsert_embedding_batch(
                ids[midpoint:],
                documents[midpoint:],
                metadatas[midpoint:],
            )
            return left + right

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
        docstring = _compact(node.get("docstring"), DOCSTRING_LIMIT)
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
            parts.append(f"Arguments: {', '.join(node['args'][:20])}")
        if docstring:
            parts.append(f"Docstring: {docstring}")
        if node.get("imports"):
            parts.append(f"Imports: {', '.join(node['imports'][:IMPORT_LIMIT])}")
        return "\n".join(parts)

    def _node_to_embedding_records(self, node: dict) -> list[dict]:
        records = [
            {
                "id": node["id"],
                "document": self._node_to_document(node),
                "metadata": self._node_metadata(node, chunk_kind="summary"),
            }
        ]

        source_code = node.get("source_code") or ""
        if not INCLUDE_CODE_CHUNKS or not source_code:
            return records

        source_lines = source_code.splitlines()
        if len(source_code) <= INLINE_SOURCE_LIMIT:
            document = "\n".join(
                [
                    self._node_to_document(node),
                    f"Code lines {node.get('lineno', 0)}-{node.get('end_lineno', 0)}:",
                    source_code,
                ]
            )
            records.append(
                {
                    "id": f"{node['id']}::code",
                    "document": document,
                    "metadata": self._node_metadata(
                        node,
                        chunk_kind="code",
                        chunk_index=1,
                        chunk_count=1,
                        lineno=node.get("lineno", 0),
                    ),
                }
            )
            return records

        chunks = _chunk_source_lines(
            source_lines,
            start_lineno=int(node.get("lineno", 1) or 1),
            chunk_lines=CODE_CHUNK_LINES,
            overlap=CODE_CHUNK_OVERLAP,
            char_limit=CODE_CHUNK_CHAR_LIMIT,
        )
        for index, chunk in enumerate(chunks, 1):
            document = "\n".join(
                [
                    self._node_to_document(node),
                    f"Code chunk {index}/{len(chunks)} lines {chunk['lineno']}-{chunk['end_lineno']}:",
                    chunk["text"],
                ]
            )
            records.append(
                {
                    "id": f"{node['id']}::chunk:{index}",
                    "document": document,
                    "metadata": self._node_metadata(
                        node,
                        chunk_kind="code",
                        chunk_index=index,
                        chunk_count=len(chunks),
                        lineno=chunk["lineno"],
                    ),
                }
            )
        return records

    def _node_metadata(
        self,
        node: dict,
        chunk_kind: str,
        chunk_index: int = 0,
        chunk_count: int = 0,
        lineno: int | None = None,
    ) -> dict:
        return {
            "name": node.get("name", ""),
            "qualified_name": node.get("qualified_name", ""),
            "file_path": node.get("file_path", ""),
            "node_type": node.get("node_type", ""),
            "class_name": node.get("class_name", "") or "",
            "is_dag": str(node.get("is_dag", False)),
            "is_task": str(node.get("is_task", False)),
            "lineno": str(lineno or node.get("lineno", 0)),
            "parent_id": node.get("id", ""),
            "chunk_kind": chunk_kind,
            "chunk_index": str(chunk_index),
            "chunk_count": str(chunk_count),
        }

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


def _compact(value: str | None, limit: int) -> str:
    if not value:
        return ""
    compact = " ".join(str(value).split())
    return compact[:limit]


def _chunk_source_lines(
    source_lines: list[str],
    start_lineno: int,
    chunk_lines: int,
    overlap: int,
    char_limit: int,
) -> list[dict]:
    if not source_lines:
        return []

    chunk_lines = max(chunk_lines, 1)
    overlap = max(min(overlap, chunk_lines - 1), 0)
    step = chunk_lines - overlap
    chunks = []
    start = 0

    while start < len(source_lines):
        end = min(start + chunk_lines, len(source_lines))
        text_lines = source_lines[start:end]
        text = "\n".join(text_lines)
        while len(text) > char_limit and len(text_lines) > 1:
            text_lines = text_lines[: max(1, len(text_lines) // 2)]
            end = start + len(text_lines)
            text = "\n".join(text_lines)
        chunks.append(
            {
                "lineno": start_lineno + start,
                "end_lineno": start_lineno + end - 1,
                "text": text[:char_limit],
            }
        )
        if end >= len(source_lines):
            break
        start += step

    return chunks
