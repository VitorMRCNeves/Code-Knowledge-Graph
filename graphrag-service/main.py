import logging
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import AliasChoices, BaseModel, Field

from ast_parser.parser import ASTParser
from embeddings.store import EmbeddingStore
from graph.builder import DependencyGraph
from watcher.git_watcher import GitDiffWatcher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

REPO_PATH = os.getenv("REPO_PATH", "/repo")
REPOSITORIES = os.getenv("REPOSITORIES", "")
DATA_PATH = os.getenv("DATA_PATH", "/data")
UI_PATH = Path("/app/ui")
AUTO_INDEX_ON_STARTUP = os.getenv("AUTO_INDEX_ON_STARTUP", "true").lower() == "true"

data_path_obj = Path(DATA_PATH)

def _configured_repositories() -> list[tuple[str, Path]]:
    if not REPOSITORIES:
        path = Path(REPO_PATH)
        return [(path.name or "repo", path)]
    repositories = []
    for entry in REPOSITORIES.split(","):
        name, separator, raw_path = entry.partition("=")
        if not separator or not name.strip() or not raw_path.strip():
            raise RuntimeError(
                "REPOSITORIES must use comma-separated name=/absolute/path entries"
            )
        repositories.append((name.strip(), Path(raw_path.strip())))
    return repositories


repositories = _configured_repositories()

log.info("Configuration:")
for repo_name, repo_path in repositories:
    log.info("  REPOSITORY %s: %s (exists: %s)", repo_name, repo_path, repo_path.exists())
log.info("  DATA_PATH: %s (exists: %s)", DATA_PATH, data_path_obj.exists())

for repo_name, repo_path in repositories:
    if not repo_path.exists() or not repo_path.is_dir():
        raise RuntimeError(f"Repository {repo_name!r} is not a directory: {repo_path}")

graph = DependencyGraph(DATA_PATH)
store = EmbeddingStore(DATA_PATH)
repo_indexes = [
    (
        repo_name,
        repo_path,
        ASTParser(str(repo_path), path_prefix=repo_name),
        GitDiffWatcher(str(repo_path), str(Path(DATA_PATH) / "repos" / repo_name)),
    )
    for repo_name, repo_path in repositories
]


def _reset_index_state():
    graph.reset()
    store.reset()
    repos_state = Path(DATA_PATH) / "repos"
    if repos_state.exists():
        shutil.rmtree(repos_state)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Starting GraphRAG service")
    prefixes = tuple(f"{name}/" for name, _ in repositories)
    has_legacy_paths = any(
        node.get("node_type") == "module"
        and not str(node.get("file_path", "")).startswith(prefixes)
        for node in graph.get_indexable_nodes()
    )
    if graph.requires_rebuild() or has_legacy_paths:
        log.info("Persisted graph schema is outdated; forcing full rebuild")
        _reset_index_state()
    if AUTO_INDEX_ON_STARTUP:
        await index_changes()
        log.info("Indexing complete")
    else:
        log.info("AUTO_INDEX_ON_STARTUP=false; waiting for explicit /reindex")
    yield


async def index_changes():
    for repo_name, repo_path, parser, watcher in repo_indexes:
        changes = watcher.get_changed_files()
        added = changes["added"]
        modified = changes["modified"]
        deleted = [f"{repo_name}/{path}" for path in changes["deleted"]]

        log.info(
            "Changes for %s: added=%s modified=%s deleted=%s",
            repo_name,
            len(added),
            len(modified),
            len(deleted),
        )

        if deleted:
            graph.remove_files(deleted)
            for file_path in deleted:
                store.delete_by_file(file_path)

        file_nodes = []
        for rel_path in added + modified:
            node = parser.parse_file(str(repo_path / rel_path))
            if node:
                file_nodes.append(node)

        if file_nodes:
            graph.update_files(file_nodes)
            changed_paths = {node.path for node in file_nodes}
            changed_nodes = [
                node
                for node in graph.get_indexable_nodes()
                if node.get("file_path") in changed_paths
            ]
            if changed_nodes:
                for file_path in changed_paths:
                    store.delete_by_file(file_path)
                await store.upsert_nodes_async(changed_nodes)

        log.info("Indexed %s files from %s", len(file_nodes), repo_name)
        watcher.mark_indexed()

    log.info("Graph stats: %s", graph.stats())


app = FastAPI(title="de-agent GraphRAG", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class SearchRequest(BaseModel):
    query: str
    n_results: int = 5
    filter_dag: bool = False
    node_types: list[str] | None = None


class ImpactRequest(BaseModel):
    file_path: str


class SymbolRequest(BaseModel):
    symbol_name: str = Field(validation_alias=AliasChoices("symbol_name", "function_name"))
    node_types: list[str] | None = None


class ReindexRequest(BaseModel):
    force: bool = False


@app.get("/health")
def health():
    return {"status": "ok", "stats": graph.stats(), "embeddings": store.count()}


@app.get("/ui", include_in_schema=False)
@app.get("/ui/", include_in_schema=False)
def serve_ui():
    index = UI_PATH / "index.html"
    if not index.exists():
        raise HTTPException(status_code=404, detail="UI not found")
    return FileResponse(str(index))


@app.post("/search")
def search(req: SearchRequest):
    results = store.search(
        req.query,
        n_results=req.n_results,
        filter_dag=req.filter_dag,
        node_types=req.node_types,
    )
    enriched = []
    for result in results:
        parent_id = result.get("metadata", {}).get("parent_id")
        graph_data = graph.get_node(parent_id or result["id"])
        enriched.append({**result, "graph": graph_data})
    return {"results": enriched}


@app.post("/impact")
def impact(req: ImpactRequest):
    result = graph.get_impact(req.file_path)
    if not result["symbols_defined"]:
        raise HTTPException(status_code=404, detail=f"No indexed symbols found in {req.file_path}")
    return result


@app.post("/function-context")
def function_context(req: SymbolRequest):
    matches = graph.find_symbols(req.symbol_name, node_types=req.node_types)
    if not matches:
        raise HTTPException(status_code=404, detail=f"Symbol '{req.symbol_name}' not found")

    result = []
    for match in matches:
        result.append(
            {
                "symbol": match,
                "callers": graph.get_callers(match["id"], depth=2),
                "callees": graph.get_callees(match["id"], depth=2),
                "structure": graph.get_structure_neighbors(match["id"]),
            }
        )
    return {"results": result}


@app.get("/dags")
def list_dags():
    dags = graph.get_dag_list()
    return {"dags": dags, "count": len(dags)}


@app.get("/classes")
def list_classes():
    classes = graph.get_class_list()
    return {"classes": classes, "count": len(classes)}


@app.post("/similar-dags")
def similar_dags(req: SearchRequest):
    results = store.search(req.query, n_results=req.n_results, filter_dag=True)
    return {"results": results}


@app.get("/stats")
def stats():
    return graph.stats()


@app.get("/nodes")
def nodes():
    return graph.get_ui_graph()


@app.post("/reindex")
async def reindex(req: ReindexRequest):
    if req.force:
        _reset_index_state()
        log.info("Forced full reindex requested")
    await index_changes()
    return {"status": "ok", "stats": graph.stats(), "embeddings": store.count()}
