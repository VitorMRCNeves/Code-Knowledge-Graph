# de-agent — GraphRAG para Engenharia de Dados

Assistente de contexto para repositórios Airflow. Parseia seu repo via AST, constrói um grafo de dependências, e expõe ferramentas via MCP para o Cursor usar automaticamente enquanto você trabalha.

## Como funciona

```
Cursor Agent
    ↓ MCP protocol (stdio)
de-agent MCP Server (porta 8001)
    ↓ HTTP
GraphRAG Service (porta 8000)
    ├── AST Parser     → grafo de dependências real
    ├── networkx       → callers / callees / impact
    ├── chromadb       → busca semântica local
    └── Ollama         → embeddings + classificação de contexto de negócio

Volume .de-agent/     → grafo + embeddings persistidos
Git diff              → reindexação só do que mudou
```

**Custo de LLM externo: zero.** Embeddings rodando localmente via Ollama.  
**Primeiro boot:** indexa tudo uma vez.  
**Boots seguintes:** só reindexam arquivos que mudaram desde o último commit.

Agora o índice inclui:
- módulos Python como contexto macro do arquivo
- classes e métodos como nós próprios do grafo
- código-fonte real embeddado junto com docstring, decorators e imports
- filtros para reduzir ruído de testes unitários e chamadas triviais como `dict.get()`
- classificação de contexto de negócio via Ollama (`ENABLE_BUSINESS_CLASSIFIER=true`)

Parâmetros úteis de tuning no `docker-compose.yml`:
- `CLASSIFIER_TIMEOUT_SECONDS`: tempo máximo por classificação semântica
- `CLASSIFIER_MAX_PARALLEL`: paralelismo do classificador de negócio
- `EMBED_TIMEOUT_SECONDS`: timeout por embedding
- `EMBED_MAX_PARALLEL`: paralelismo de embeddings
- `EMBED_BATCH_SIZE`: tamanho do lote de embeddings

---

## Instalação

### 1. Pré-requisitos

- Docker + Docker Compose
- Cursor IDE

### 2. Clonar o de-agent no seu repo

```bash
# Na raiz do seu repositório Airflow
git clone https://github.com/seu-usuario/de-agent .de-agent-tool
cd .de-agent-tool
```

Ou simplesmente copie a pasta `de-agent/` para onde preferir.

### 3. Subir os serviços

```bash
# Aponte para o seu repositório (padrão: /root/repositorios/airflow-dados/dags)
export REPO_PATH=/caminho/para/seu/repo

# Verificar configuração antes de subir
./diagnose.sh

docker compose up -d
```

**Importante:** O `REPO_PATH` deve apontar para um diretório que:
- Existe e é acessível
- Contém arquivos Python (`.py`)
- Preferencialmente é um repositório git (mas funciona sem git também)

Na primeira vez, o Ollama vai baixar os modelos `nomic-embed-text` e `qwen2.5:7b` e indexar seu repositório completo. Acompanhe com:

```bash
docker compose logs -f graphrag
```

Se o serviço ficar "parado" sem processar arquivos, verifique:
1. Se o `REPO_PATH` está correto: `echo $REPO_PATH`
2. Se o diretório existe e tem arquivos Python
3. Os logs detalhados: `docker compose logs graphrag`

### 4. Conectar ao Cursor

Adicione ao seu `~/.cursor/mcp.json` (ou `Settings > MCP > Add Server`):

```json
{
  "mcpServers": {
    "de-agent": {
      "command": "docker",
      "args": [
        "exec", "-i", "de-agent-mcp",
        "python", "server.py"
      ]
    }
  }
}
```

Reinicie o Cursor. As ferramentas aparecem automaticamente no agente.

---

## Ferramentas disponíveis no Cursor

O agente do Cursor vai chamar essas ferramentas automaticamente conforme o contexto:

| Ferramenta | O que faz |
|---|---|
| `search_codebase` | Busca semântica em módulos, classes, funções e métodos |
| `get_function_context` | Contexto estrutural e de chamadas de um símbolo |
| `get_impact_analysis` | O que quebra se esse arquivo mudar |
| `find_similar_dags` | DAGs existentes similares (para usar como exemplo) |
| `list_dags` | Lista todas as DAGs do repo |
| `list_classes` | Lista classes indexadas |
| `get_graph_stats` | Visão geral do repositório indexado |
| `reindex` | Força reindexação após mudanças |

### Exemplos de uso no Cursor

```
"Cria uma nova DAG de ingestão para a tabela pedidos seguindo os padrões do repo"
→ Cursor chama find_similar_dags + search_codebase automaticamente

"O que acontece se eu refatorar transforms/calcular_margem.py?"
→ Cursor chama get_impact_analysis

"Escreve testes para a função processar_vendas"
→ Cursor chama get_function_context + search_codebase para encontrar testes similares
```

---

## API REST (inspeção manual)

O GraphRAG também expõe uma API REST em `http://localhost:8000`:

```bash
# Status e stats do repo indexado
curl http://localhost:8000/health

# Busca semântica
curl -X POST http://localhost:8000/search \
  -H "Content-Type: application/json" \
  -d '{"query": "conexão com banco de dados", "n_results": 3}'

# Análise de impacto
curl -X POST http://localhost:8000/impact \
  -H "Content-Type: application/json" \
  -d '{"file_path": "transforms/vendas.py"}'

# Contexto de um símbolo (função, método ou classe)
curl -X POST http://localhost:8000/function-context \
  -H "Content-Type: application/json" \
  -d '{"symbol_name": "calcular_margem"}'

# Listar todas as DAGs
curl http://localhost:8000/dags

# Listar classes indexadas
curl http://localhost:8000/classes

# Forçar reindexação completa
curl -X POST http://localhost:8000/reindex \
  -H "Content-Type: application/json" \
  -d '{"force": true}'
```

---

## Volume e persistência

O diretório `.de-agent/` é criado automaticamente na raiz do projeto (ou onde o compose for executado). Estrutura:

```
.de-agent/
├── graph/
│   └── graph.json          # grafo de dependências (networkx)
├── embeddings/
│   └── chroma/             # vetores persistidos (chromadb)
└── state/
    └── last_commit.json    # hash do último commit indexado
```

Adicione ao seu `.gitignore`:

```
.de-agent/
```

---

## Reindexação

A reindexação é automática a cada `docker compose up` — só processa arquivos novos ou modificados desde o último commit.

Para forçar uma reindexação completa:

```bash
docker compose exec graphrag curl -X POST http://localhost:8000/reindex \
  -H "Content-Type: application/json" -d '{"force": true}'
```

### Sobre as requisições ao Ollama

**É normal ver muitas requisições ao Ollama durante a indexação inicial!**

O sistema processa embeddings em **batches paralelos**:
- **Batch size**: 10 funções por vez
- **Paralelismo**: até 5 requisições simultâneas por batch
- **Progresso**: logs mostram o progresso (ex: "Processing batch 3/10...")

**Primeira indexação:**
- Se você tem 100 funções no repositório, serão ~20 batches
- Cada função gera uma requisição HTTP ao Ollama para criar seu embedding
- Isso é necessário apenas uma vez — embeddings são persistidos no ChromaDB

**Indexações subsequentes:**
- Apenas arquivos modificados são re-embeddados
- Muito mais rápido (só o que mudou)

**Otimizações implementadas:**
- ✅ Processamento paralelo (5 requisições simultâneas)
- ✅ Batching inteligente (10 por vez)
- ✅ Logs de progresso detalhados
- ✅ Persistência local (não precisa re-embeddear tudo sempre)

---

## Estrutura do projeto

```
de-agent/
├── docker-compose.yml
├── graphrag-service/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── main.py                  # FastAPI + orquestração
│   ├── ast_parser/parser.py     # Extração AST de módulos, classes, funções e DAGs
│   ├── graph/builder.py         # Grafo networkx tipado + queries
│   ├── embeddings/store.py      # chromadb + Ollama + contexto de negócio
│   └── watcher/git_watcher.py   # Detecção de mudanças via git diff
└── mcp-server/
    ├── Dockerfile
    ├── requirements.txt
    └── server.py                # MCP server com 7 tools
```
