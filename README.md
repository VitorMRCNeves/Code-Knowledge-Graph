# Code Knowledge Graph — AI-Powered Codebase Intelligence

> Parse any Python repository into a live knowledge graph. Expose structural context, semantic search, and impact analysis as MCP tools for AI agents (Cursor, Claude Code) — with **zero external LLM cost**.

---

## What it does

Most AI coding agents work blind — they read files on demand but have no structural understanding of the codebase. This project gives them a memory:

- **Parses** every Python file via AST into modules, classes, functions, and methods
- **Builds** a directed dependency graph (who calls whom, what inherits what, what belongs where)
- **Embeds** every symbol with a local embedding model running on Ollama
- **Exposes** the graph as MCP tools that AI agents call automatically while you work
- **Visualizes** the full graph in an interactive D3.js force-directed UI

When you ask Cursor or Claude Code *"what breaks if I change this file?"*, the agent calls `get_impact_analysis` and gets a structured answer in milliseconds — no file reading, no guessing.

---

## Architecture

```
Your Python Repository (read-only mount)
           │
           ▼
┌──────────────────────────────────────────┐
│          graphrag-service  :8002          │
│                                          │
│  GitDiffWatcher → incremental indexing   │
│  ASTParser      → modules/classes/fns    │
│  DependencyGraph (NetworkX DiGraph)      │
│  EmbeddingStore (ChromaDB)               │
│  FastAPI REST API                        │
└──────┬───────────────────┬───────────────┘
       │ embeddings        │ HTTP
       ▼                   ▼
┌─────────────┐   ┌─────────────────────┐
│   Ollama    │   │    mcp-server :8001  │
│ nomic-embed │   │  MCP over stdio      │
│   :11434    │   │  (Cursor / Claude)   │
└─────────────┘   └─────────────────────┘
```

**4 Docker services** — start with a single `docker compose up`.

---

## Stack

| Layer | Technology |
|---|---|
| Code parsing | Python `ast` stdlib (zero dependencies) |
| Graph engine | NetworkX — directed graph, persisted as JSON |
| Semantic search | ChromaDB (cosine similarity) + Ollama `nomic-embed-text` |
| REST API | FastAPI + Uvicorn |
| AI agent integration | MCP (Model Context Protocol) over stdio |
| Graph UI | D3.js v7 — force-directed, interactive |
| Containerization | Docker + Docker Compose |
| Local LLMs | Ollama (`nomic-embed-text`, optional `qwen2.5:7b`) |

---

## Key Features

### Structural Knowledge Graph

Each Python file becomes a set of typed nodes connected by typed edges:

**Node types:** `module` · `class` · `function` · `method`

**Edge types:**

| Edge | Meaning |
|---|---|
| `contains` | module → class |
| `defines` | module/class → function/method |
| `inherits` | class → base class |
| `calls` | function/method → function/method/class |

### Incremental Indexing via Git

The watcher stores the last indexed commit hash. On each startup, it runs `git diff --name-status` and only re-processes files that were added, modified, deleted, or renamed. First boot indexes everything; subsequent boots are nearly instant.

### Impact Analysis

Given a file path, the engine traverses the call graph (depth 5) to find every symbol downstream — classifying whether DAGs, pipelines, or business-critical functions are at risk. Returns `risk_level: high | medium | low`.

### MCP Tools for AI Agents

| Tool | What it does |
|---|---|
| `search_codebase` | Semantic search across modules, classes, functions, methods |
| `get_function_context` | Full context for a symbol: callers, callees, structural neighbors |
| `get_impact_analysis` | What breaks if this file changes |
| `find_similar_dags` | Find similar Airflow DAGs (semantic search filtered to DAGs) |
| `list_dags` | All indexed DAGs |
| `list_classes` | All indexed classes |
| `get_graph_stats` | Repository index overview |
| `reindex` | Force re-indexing |

### Token-efficient navigation

Use `search_codebase`, `get_function_context`, and `get_impact_analysis` before
wide `grep`/`rg` searches or large file reads. Search results intentionally
return symbol locations and short docstrings instead of source snippets; the
agent can then read only the exact lines it needs.

This does not replace literal search. Use `rg` to confirm exact references and
read the final source range before editing. The index also checks uncommitted
Python changes on startup, so local work is not silently omitted.

### Graph Explorer UI

Served at `http://localhost:8002/ui` — an interactive force-directed graph with:
- Color-coded node types (module, class, function, method, DAG, task)
- Click to inspect any node's source code and metadata
- Edge type filtering
- Search to highlight specific symbols

---

## Getting Started

### Prerequisites

- Docker + Docker Compose
- Git
- Cursor IDE or Claude Code (for MCP integration)

### 1. Clone

```bash
git clone https://github.com/VitorNeves/Code-Knowledge-Graph
cd Code-Knowledge-Graph
```

### 2. Configure

Create a `.env` file at the project root:

```env
REPO_PATH=/absolute/path/to/your/python/repository
```

The target repository must:
- Exist and be accessible on your machine
- Contain `.py` files
- Ideally be a git repository (incremental indexing requires git)

### 3. Start

```bash
docker compose up -d
```

On first boot, Ollama downloads `nomic-embed-text` and the service indexes your entire repository. Follow the progress:

```bash
docker compose logs -f graphrag
```

You'll see output like:
```
Changes detected: added=142 modified=0 deleted=0
Indexed 142 files
Graph stats: {'modules': 142, 'classes': 67, 'functions': 891, 'methods': 1203, 'edges': 4210}
```

### 4. Connect to Cursor

Add to `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "de-agent": {
      "command": "docker",
      "args": ["exec", "-i", "de-agent-mcp", "python", "server.py"]
    }
  }
}
```

Restart Cursor. The tools appear automatically in the agent.

### 5. Connect to Claude Code

Add to your Claude Code MCP config:

```json
{
  "mcpServers": {
    "de-agent": {
      "command": "docker",
      "args": ["exec", "-i", "de-agent-mcp", "python", "server.py"]
    }
  }
}
```

---

## REST API

The GraphRAG service also exposes a REST API at `http://localhost:8002`:

```bash
# Health + index stats
curl http://localhost:8002/health

# Semantic search
curl -X POST http://localhost:8002/search \
  -H "Content-Type: application/json" \
  -d '{"query": "database connection handler", "n_results": 5}'

# Impact analysis
curl -X POST http://localhost:8002/impact \
  -H "Content-Type: application/json" \
  -d '{"file_path": "transforms/sales.py"}'

# Symbol context (callers + callees)
curl -X POST http://localhost:8002/function-context \
  -H "Content-Type: application/json" \
  -d '{"symbol_name": "calculate_margin"}'

# List all DAGs
curl http://localhost:8002/dags

# List all classes
curl http://localhost:8002/classes

# Force full reindex
curl -X POST http://localhost:8002/reindex \
  -H "Content-Type: application/json" \
  -d '{"force": true}'

# Graph visualization data
curl http://localhost:8002/nodes
```

---

## Tuning

Configure in `docker-compose.yml` under the `graphrag` service environment:

| Variable | Default | Description |
|---|---|---|
| `EMBED_MODEL` | `nomic-embed-text` | Ollama embedding model |
| `EMBED_BATCH_SIZE` | `100` | Symbols per embedding batch |
| `EMBED_MAX_PARALLEL` | `50` | Concurrent embedding requests |
| `EMBED_TIMEOUT_SECONDS` | `30` | Timeout per embedding request |
| `ENABLE_BUSINESS_CLASSIFIER` | `true` | Enable LLM-based business context classification |
| `CLASSIFIER_MODEL` | `qwen2.5:7b` | Ollama model for business classification |
| `CLASSIFIER_MAX_PARALLEL` | `1` | Concurrent classifier requests |
| `CLASSIFIER_TIMEOUT_SECONDS` | `180` | Timeout per classification |

---

## Project Structure

```
.
├── docker-compose.yml
├── graph-ui/
│   └── index.html                  # D3.js force-directed graph explorer
├── graphrag-service/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py                     # FastAPI app + indexing orchestration
│   ├── ast_parser/
│   │   └── parser.py               # Python AST → typed node tree
│   ├── graph/
│   │   └── builder.py              # NetworkX DiGraph + query methods
│   ├── embeddings/
│   │   └── store.py                # ChromaDB + Ollama embeddings
│   └── watcher/
│       └── git_watcher.py          # git diff → incremental file list
└── mcp-server/
    ├── Dockerfile
    ├── requirements.txt
    └── server.py                   # MCP server with 7 tools
```

---

## How the MCP integration works

The MCP server container runs `sleep infinity` by default. When an AI agent needs it, the Docker CLI is used to exec into the container and run `server.py` via stdio — the correct architecture for MCP over stdio, which avoids network overhead and keeps the tool invocation stateless.

The agent never touches your files directly. It calls a tool → the MCP server proxies to the REST API → the graph returns structured data.

---

## Persistence

The `.de-agent/` directory is created at the project root and persists between restarts:

```
.de-agent/
├── graph/
│   └── graph.json          # NetworkX graph serialized via node_link_data
├── embeddings/
│   └── chroma/             # ChromaDB vector store
└── state/
    └── last_commit.json    # Last indexed git commit hash
```

Add to your `.gitignore`:

```
.de-agent/
```

---

## Usage examples with AI agents

```
"Create a new ingestion DAG for the orders table following repo patterns"
→ Agent calls find_similar_dags + search_codebase automatically

"What happens if I refactor transforms/calculate_margin.py?"
→ Agent calls get_impact_analysis → returns risk_level + affected DAGs/symbols

"Write tests for the process_sales function"
→ Agent calls get_function_context + search_codebase to find similar tests

"Show me all classes related to data transformation"
→ Agent calls search_codebase with node_types: ["class"]
```

---

## License

MIT
