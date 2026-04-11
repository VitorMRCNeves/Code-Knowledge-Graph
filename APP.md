 ---                                                                                           
  Visão Geral da Arquitetura                                                                    
                                                                                                
  A aplicação tem 4 serviços Docker trabalhando em conjunto:                                    
                                                                                                
  ┌─────────────────────────────────────────────────────┐                                       
  │  Repositório Python (seu código, read-only)          │                                      
  └────────────────────┬────────────────────────────────┘
                       │ montado em /repo                                                       
                       ▼
  ┌─────────────────────────────────────────────────────┐                                       
  │  graphrag (porta 8000 interna / 8002 externa)        │
  │                                                      │                                      
  │  ASTParser → DependencyGraph → EmbeddingStore        │
  │  FastAPI: /search, /impact, /function-context, /ui   │                                      
  └────────┬─────────────────────────┬───────────────────┘                                      
           │ HTTP                    │ HTTP                                                     
           ▼                         ▼                                                          
  ┌────────────────┐      ┌──────────────────────────┐                                          
  │  ollama        │      │  mcp-server (porta 8001)  │                                         
  │  nomic-embed   │      │  Bridge para agentes IA   │                                         
  │  qwen2.5:7b    │      │  (Cursor, Claude Code)    │                                         
  └────────────────┘      └──────────────────────────┘                                          
                                                                                                
  ---                                                                                           
  Camada 1 — Git Watcher (watcher/git_watcher.py)
                                                                                                
  Propósito: saber quais arquivos precisam ser reindexados, sem reprocessar tudo toda vez.
                                                                                                
  Como funciona:  
  - Salva o hash do último commit indexado em .de-agent/state/last_commit.json                  
  - Na inicialização, compara o commit atual com o salvo via git diff --name-status             
  - Primeira execução: git ls-files *.py — lista todos os .py rastreados pelo git  
  - Execuções seguintes: só arquivos Added, Modified, Deleted, ou Renamed desde o último commit 
  - Isso é inteligente e eficiente — zero custo de reprocessamento para arquivos sem mudança    
                                                                                                
  Limitação importante: o watcher só detecta mudanças entre commits. Se você edita um arquivo   
  mas não faz commit, ele não é reindexado (a não ser que force com reindex force: true). Isso é
   uma escolha consciente — o estado de verdade é o git, não o filesystem.                      
                                                                                                
  ---             
  Camada 2 — AST Parser (ast_parser/parser.py)
                                                                                                
  Propósito: transformar código Python em estrutura de dados.
                                                                                                
  Usa o módulo ast da stdlib do Python (zero dependências externas). Para cada arquivo .py:     
   
  arquivo.py                                                                                    
      └── FileNode
           ├── ModuleNode     (o arquivo em si)                                                 
           ├── [ClassNode]    (classes definidas)
           └── [FunctionNode] (funções e métodos)                                               
                  
  O que cada nó carrega:                                                                        
  - id: chave única no formato "path/arquivo.py::NomeClasse.nome_metodo"
  - qualified_name: nome legível para humanos e para o grafo                                    
  - lineno / end_lineno: para navegação no código           
  - source_code: até 4000 chars do arquivo / corpo da função                                    
  - calls: lista de nomes de funções/métodos que este símbolo chama — isso alimenta as arestas  
  de chamada do grafo                                                                           
  - decorators: detecta @dag, @task do Airflow automaticamente                                  
  - business_hints: palavras-chave encontradas no path/docstring/código (ex: landing, gold,     
  faturamento) — pensado para classificação de domínio de negócio                               
                                                                                                
  O que o parser ignora:                                                                        
  - Dirs: __pycache__, venv, node_modules, tests, test                                          
  - Arquivos com prefixo test_ ou sufixo _test.py                                               
  - Funções built-in comuns (len, print, isinstance...) nas listas de calls
                                                                                                
  ---                                                                                           
  Camada 3 — Knowledge Graph (graph/builder.py)                                                 
                                                                                                
  Propósito: representar toda a estrutura do repositório como um grafo dirigido persistido em
  disco.                                                                                        
  Usa NetworkX DiGraph, salvo em .de-agent/graph/graph.json via nx.node_link_data().            
                  
  Tipos de nós                                                                                  
                  
  ┌───────────┬─────────────────────────────┐                                                   
  │ node_type │         Representa          │
  ├───────────┼─────────────────────────────┤                                                   
  │ module    │ Arquivo .py                 │
  ├───────────┼─────────────────────────────┤
  │ class     │ Definição de classe         │
  ├───────────┼─────────────────────────────┤
  │ function  │ Função top-level            │
  ├───────────┼─────────────────────────────┤                                                   
  │ method    │ Método dentro de uma classe │
  └───────────┴─────────────────────────────┘                                                   
                  
  Tipos de arestas

  ┌──────────┬─────────────────────────────────────────┐
  │   type   │               Significado               │
  ├──────────┼─────────────────────────────────────────┤
  │ contains │ module → class                          │
  ├──────────┼─────────────────────────────────────────┤
  │ defines  │ module/class → function/method          │                                        
  ├──────────┼─────────────────────────────────────────┤
  │ inherits │ class → base_class                      │                                        
  ├──────────┼─────────────────────────────────────────┤
  │ calls    │ function/method → function/method/class │
  └──────────┴─────────────────────────────────────────┘                                        
   
  Como as arestas de chamada são resolvidas (_resolve_relationships)                            
                  
  Este é o coração do grafo. A cada reindexação:                                                
  1. Apaga todas as arestas calls existentes
  2. Constrói dois índices: name → [node_ids] e qualified_name → [node_ids]                     
  3. Para cada função/método, itera sobre sua lista calls                  
  4. Tenta casar pelo qualified name (Classe.metodo) primeiro, depois pelo nome simples         
  5. Adiciona aresta calls para cada match encontrado                                           
                                                                                                
  Limitação crítica desse approach: a resolução é puramente por nome, sem considerar imports. Se
   dois arquivos diferentes têm uma função chamada processar_dados, o grafo vai criar arestas   
  erradas conectando chamadores que não chamam aquela função específica. É um grafo aproximado, 
  não exato.                                                                                    
                  
  Impact Analysis (get_impact)                                                                  
   
  # Para um arquivo dado:                                                                       
  # 1. Encontra todos os símbolos definidos nele
  # 2. Para cada símbolo, percorre quem chama ele (depth=5)                                     
  # 3. Classifica: afeta DAGs? afeta outros símbolos?                                           
  # 4. Retorna risk_level: "high" | "medium" | "low"                                            
                                                                                                
  Esta é uma das funcionalidades mais valiosas — permite ao agente saber o impacto de mudar um  
  arquivo antes de mexer nele.                                                                  
                                                                                                
  ---             
  Camada 4 — Embedding Store (embeddings/store.py)
                                                  
  Propósito: busca semântica por similaridade de texto sobre os nós do grafo.
                                                                                                
  Usa ChromaDB com espaço cosine + embeddings gerados pelo nomic-embed-text via Ollama.         
                                                                                                
  ⚠️  BUG CRÍTICO — Zero Embeddings Sendo Gerados                                                
                  
  Este é o problema mais importante da aplicação hoje. O método upsert_nodes_async (que deveria 
  inserir os nós no ChromaDB) tem o núcleo inteiro comentado:
                                                                                                
  async def upsert_nodes_async(self, nodes: list[dict]):
      ids = []                                                                                  
      documents = []
      metadatas = []                                                                            
                  
      log.info("Preparing %s nodes for embedding...", len(nodes))                               
      # ← TODO: AQUI estava o código que populava ids/documents/metadatas
      # Foi comentado junto com o classificador de negócio                                      
                                                                                                
      total = len(ids)  # ← sempre 0!                                                           
      # O loop de embedding nunca roda                                                          
      for index in range(0, total, batch_size):  # range(0, 0, ...) = vazio                     
          ...                                                                                   
                                                                                                
  O que aconteceu: o desenvolvedor desativou o classificador LLM (_classify_business_context)   
  por performance, mas ao comentar esse bloco, também comentou o código que constrói
  ids/documents/metadatas. Existe um método _node_to_text() escrito e funcional, mas nunca      
  chamado.        

  Consequência: search_codebase (a ferramenta principal dos agentes) sempre retorna vazio. A    
  busca semântica está completamente quebrada.
                                                                                                
  ---             
  Camada 5 — API REST (main.py)
                                                                                                
  GET  /health           → stats do grafo + contagem de embeddings
  GET  /ui               → serve o index.html da UI                                             
  POST /search           → busca semântica (quebrada)                                           
  POST /impact           → análise de impacto por arquivo (funciona)
  POST /function-context → callers/callees/vizinhos de um símbolo (funciona)                    
  GET  /dags             → lista DAGs Airflow indexadas (funciona)                              
  GET  /classes          → lista classes indexadas (funciona)                                   
  GET  /nodes            → grafo completo para a UI (funciona)                                  
  POST /reindex          → reindexação manual (funciona)                                        
                                                                                                
  ---
  Camada 6 — MCP Server (mcp-server/server.py)                                                  
                                              
  Propósito: expor as capacidades do graphrag como ferramentas MCP para agentes de IA (Cursor,
  Claude Code, etc.).                                                                           
   
  O container roda sleep infinity por padrão. Ele é iniciado via docker exec quando um agente   
  precisa dele — arquitetura correta para MCP over stdio.
                                                                                                
  Ferramentas expostas:
  - search_codebase — busca semântica (quebrada)
  - get_function_context — contexto completo de um símbolo
  - get_impact_analysis — análise de impacto              
  - find_similar_dags — busca semântica filtrada a DAGs (quebrada)                              
  - list_dags, list_classes, get_graph_stats, reindex
                                                                                                
  ---             
  Camada 7 — UI (graph-ui/index.html)                                                           
                                                                                                
  Aplicação de página única (~1343 linhas) com D3.js v7 para visualização force-directed do
  grafo. Montada via volume Docker em /app/ui, servida pelo FastAPI em /ui.                     
                  
  Cores por tipo de nó: módulo=rosa, classe=dourado, função=roxo, método=roxo, DAG=ciano,       
  task=verde.     
                                                                                                
  ---             
  Avaliação Honesta: Vai Gerar o Valor Esperado?
                                                                                                
  O que funciona e tem valor real
                                                                                                
  ┌────────────────────┬────────┬───────────────────────────────────────────────────────────┐
  │   Funcionalidade   │ Status │                    Valor para agentes                     │   
  ├────────────────────┼────────┼───────────────────────────────────────────────────────────┤
  │ Grafo estrutural   │ ✅     │ Alto — callers/callees é exatamente o que agentes         │
  │                    │        │ precisam para entender impacto                            │
  ├────────────────────┼────────┼───────────────────────────────────────────────────────────┤   
  │ Impact analysis    │ ✅     │ Alto — "se eu mexer nesse arquivo, quais DAGs quebram?"   │
  ├────────────────────┼────────┼───────────────────────────────────────────────────────────┤   
  │ Lista de           │ ✅     │ Médio — orientação básica no repositório                  │
  │ DAGs/classes       │        │                                                           │   
  ├────────────────────┼────────┼───────────────────────────────────────────────────────────┤
  │ UI visual          │ ✅     │ Médio — mais útil para humanos que para agentes           │   
  ├────────────────────┼────────┼───────────────────────────────────────────────────────────┤   
  │ Indexação          │ ✅     │ Alto — eficiência operacional                             │
  │ incremental        │        │                                                           │   
  └────────────────────┴────────┴───────────────────────────────────────────────────────────┘

  O que está quebrado ou incompleto                                                             
   
  ┌───────────────────┬────────────┬────────────────────────────────────────────────────────┐   
  │     Problema      │ Severidade │                      O que falta                       │
  ├───────────────────┼────────────┼────────────────────────────────────────────────────────┤
  │ Zero embeddings   │            │ Descomentar ~20 linhas em upsert_nodes_async que       │
  │ gerados           │ Crítico    │ constroem ids/documents/metadatas usando o             │
  │                   │            │ _node_to_text() já existente                           │   
  ├───────────────────┼────────────┼────────────────────────────────────────────────────────┤
  │ Resolução de      │ Médio      │ Falsos positivos — funções com mesmo nome em arquivos  │   
  │ calls por nome    │            │ diferentes ficam incorretamente ligadas                │   
  ├───────────────────┼────────────┼────────────────────────────────────────────────────────┤
  │ MCP porta 8002    │ Corrigido  │ —                                                      │   
  │ (recém corrigido) │            │                                                        │   
  └───────────────────┴────────────┴────────────────────────────────────────────────────────┘
                                                                                                
  Conclusão       

  A fundação está correta — a ideia de grafo de conhecimento + MCP para agentes é sólida, e     
  partes como impact analysis e function context são genuinamente úteis. Mas hoje a ferramenta
  mais importante para agentes navegarem pelo código (search_codebase) está morta porque o bloco
   de ~20 linhas que popula o ChromaDB foi acidentalmente comentado.