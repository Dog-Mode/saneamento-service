# saneamento-service

Saneia a base de cadastro de materiais segundo a PDM (padrão descritivo de materiais), no Hackathon VX.
Encontra os cadastros do mesmo material, colapsa cada grupo num registro com a descrição padrão e
grava a base sanitizada, o mapa de códigos e a fila de revisão humana. Cada decisão e cada passo do
agente ficam registrados com horário e hash encadeado.

O frontend fica em `../frontend` (repositório próprio, Next.js). Ele tem seu próprio `AGENTS.md` e
fala com este serviço pela API HTTP.

## Arquitetura

```
front (botão Sanitizar) ──► API HTTP (src/api.py) ──► agente LLM (src/agent) ──► servidor MCP (src/server.py)
linha de comando (src/client.py) ──────┘                                                    │
                                                                       saneamento (src/pipeline) ◄┘
                                                                                │
                            leitura e gravação: local, S3 ou Athena (src/storage) ◄┘
```

- **API HTTP** (`src/api.py`, FastAPI). Recebe as planilhas, dispara o saneamento em segundo plano e
  devolve um `id`, que é o mesmo id da sessão do agente. O front acompanha pelo `id` e baixa os
  arquivos. Há dois modos:
  - `agente`: o LLM escolhe os arquivos e chama as ferramentas MCP;
  - `direto`: chama o pipeline sem LLM.
- **Agente** (`src/agent/agente.py`, `modelos.py`, `prompt_agente.md`). Claude ou OpenAI. Sobe o
  servidor MCP como subprocesso (stdio), entrega as ferramentas ao modelo e executa as chamadas. Grava
  a auditoria antes de qualquer ação.
- **Servidor MCP** (`src/server.py`). Expõe `sanear_arquivo`, `verificar_saneamento`,
  `listar_arquivos` e `listar_tabelas_athena`. Só aceita endereços dentro de `SANEAMENTO_PREFIXOS`.
- **Pipeline** (`src/pipeline/`). Faz o saneamento sem LLM. Os módulos `pdm`, `normalize`,
  `classify`, `extract`, `quality`, `prepare`, `candidates` e `reference` vieram do antigo pacote
  `ml-service`, só sem as partes de treino, snapshot e partições. O `pipeline.py` orquestra:
  1. ler a base e a PDM;
  2. normalizar, classificar e extrair os atributos;
  3. gerar os pares candidatos;
  4. decidir cada par pela **regra 10 da PDM**;
  5. unir só com guardrails;
  6. gravar a saída e verificar.
- **Storage** (`src/storage/`). `local.py` e `s3.py` têm a mesma interface, e a fachada
  `storage/__init__.py` escolhe pelo endereço. `athena.py`:
  - lê uma tabela da base (`athena://banco/tabela`);
  - lê a PDM como uma tabela por aba (`athena://banco[/prefixo]`);
  - publica o resultado como tabelas Parquet no Glue (opcional).

## Comandos

```bash
uv sync                                    # instala (Python 3.11)
uv run saneamento api                      # API HTTP em 127.0.0.1:8000 (docs em /docs)
uv run saneamento agente "Saneie a base de materiais da pasta data" --provedor claude
uv run saneamento sanear --entrada data/01_base_materiais.xlsx --pdm data/03_padrao_cadastro_PDM.xlsx --saida runs/saida/x
uv run saneamento verificar --saida runs/saida/x
uv run saneamento verificar-sessao runs/auditoria/<sessao>
uv run saneamento listar s3://bucket/prefixo      # ou athena://banco
uv run saneamento mcp                      # servidor MCP em stdio
uv run pytest                              # 187 testes (S3, Athena e Glue simulados com moto)
uv run pytest -m dados                     # base real de data/ (~2 min); precisa das planilhas em data/
uv run pytest -m claude                    # agente com o Claude real (tem custo)
uv run ruff check src tests
```

Para testar com o front: suba a API com `SANEAMENTO_PROVEDOR=claude SANEAMENTO_PREFIXOS=data,runs uv run saneamento api`
e, em `../frontend`, rode `GATEWAY_URL=http://127.0.0.1:8080 npm run dev`. A tela fica em
`http://localhost:3000/saneamento`. O Node 24 está em `~/.local/node-v24/bin`, que não está no PATH
por padrão.

## Configuração (`.env` na raiz; o ambiente tem prioridade)

| Variável | Uso |
|---|---|
| `CLAUDE_API_KEY` / `OPENAI_API_KEY` | chave do provedor do agente. O `.env` atual só tem a do Claude |
| `SANEAMENTO_PROVEDOR` | `claude` ou `openai`. **O padrão é `openai`**: sem a chave dela, defina `claude` |
| `SANEAMENTO_PREFIXOS` | endereços liberados ao agente, separados por vírgula (padrão: pasta atual). Ex.: `data,runs,s3://bucket/entrada,athena://materiais` |
| `SANEAMENTO_PDM`, `SANEAMENTO_SAIDA`, `SANEAMENTO_AUDITORIA` | PDM padrão, pasta base de saída (a API usa `runs/saida` se vazia) e auditoria (padrão `runs/auditoria`). Aceitam `s3://` |
| `SANEAMENTO_BANCO_ATHENA` | banco onde publicar o resultado como tabelas (opcional) |
| `SANEAMENTO_UPLOADS`, `SANEAMENTO_CORS`, `SANEAMENTO_MAX_EXECUCOES`, `SANEAMENTO_API_HOST/PORTA` | API: pasta dos envios (padrão `runs/uploads`), origens do front, execuções simultâneas (padrão 1) e endereço |
| `AWS_*`, `AWS_ENDPOINT_URL`, `ATHENA_WORKGROUP`, `ATHENA_OUTPUT`, `ATHENA_TIMEOUT` | cadeia padrão da AWS; workgroup (padrão `primary`), local dos resultados das consultas e espera máxima (600 s) |

O servidor MCP não lê o `.env`: o agente repassa o ambiente, menos as chaves de API.

## Regras que não podem quebrar

- **O LLM nunca decide o que é duplicata.** Quem decide é a regra 10 (`src/pipeline/reference.py`):
  mesma classe, mesmo cabeçalho e mesmos atributos obrigatórios; nas classes de referência, mesmo
  fabricante e mesma referência. Falta de informação vai para `REVISAO`, nunca para união.
- **Guardrails da união** (`pipeline.decide`):
  - a classe precisa ter sido confirmada por regra, não pelo modelo TF-IDF de reserva;
  - ligação completa: todos os pares do grupo precisam ser MESMO;
  - no máximo 100 cadastros por grupo.
- **Base original intocada.** Uma pasta que já tem `manifest.json` não é sobrescrita.
- **Agente:**
  - a auditoria é gravada antes de agir;
  - toda chamada exige justificativa;
  - limite de 12 passos e de 3 erros seguidos;
  - as chaves de API não chegam ao servidor MCP;
  - só usa endereços liberados em `SANEAMENTO_PREFIXOS`.
- **Resultado reprodutível.** Na base de `data/`, o resultado esperado é 23.554 → 21.129 materiais,
  1.803 grupos, 269.190 pares (3.202 MESMO, 59.874 para revisão) e 26 materiais sem classe
  confirmada. Qualquer mudança em `src/pipeline/` precisa rodar `uv run pytest -m dados` e explicar
  diferenças nesses números. As versões de pandas, numpy, scikit-learn e rapidfuzz estão travadas no
  `uv.lock`.
- **Contrato com o front.** Mudou rota ou campo da API? Atualize junto:
  - `../frontend/src/lib/api/saneamento-api.ts` (leitura das respostas);
  - `../frontend/src/lib/saneamento/rotas.ts` (rotas que o proxy deixa passar);
  - `../frontend/docs/api.md`.

## Convenções

- Textos para o usuário, nomes de domínio e comentários em português. Comentários e mensagens no
  código vão sem acento, como no resto do código.
- Ruff com linha de 100 caracteres.
- Testes de AWS usam `moto`. O moto não executa SQL, então o teste enfileira o resultado de cada
  `SELECT` (`tests/test_athena.py`).
- Rode a API, a CLI e os testes a partir da raiz: os caminhos relativos (`data`, `runs`) valem dali.
- `data/` (planilhas do desafio) e `runs/` (saídas, envios e auditoria) estão no `.gitignore`.

## Saída de um saneamento

`<saida>/base_sanitizada.xlsx` tem as abas `RESUMO`, `BASE_SANITIZADA`, `MAPA_CODIGOS` e `REVISAO`.
Ao lado ficam:
- `log_decisoes.jsonl.gz`: cada par decidido, com horário, motivo, estado e hash;
- `antes_depois.jsonl.gz`;
- `manifest.json`: hashes da base, da PDM e dos arquivos.

A auditoria do agente fica em `<auditoria>/<sessao>/eventos.jsonl` e `sessao.json`.

## Estado atual

- Validado com o Claude real pela API, simulando o botão do front. Os detalhes estão em `VALIDACAO.md`.
- S3, Athena e Glue só foram testados com o moto. **Nunca rodaram contra uma conta AWS real.**
- A API HTTP exige INTERNAL_SERVICE_TOKEN e identidade User encaminhada pelo gateway.
  Apenas GET /health e publico. Consulte README.md para a integracao autenticada.
- A OpenAI real nunca rodou: a conta estava sem créditos.

## Próximos passos: ler a base e a PDM direto do S3 ou do Athena (sem enviar arquivo pelo front)

**O backend já suporta isso de ponta a ponta.**
- `POST /api/saneamentos` aceita em `entrada` e `pdm` qualquer endereço liberado, não só caminhos de
  envio:
  - `entrada`: `s3://bucket/chave.xlsx`, `s3://bucket/chave.csv` ou `athena://banco/tabela`;
  - `pdm`: `s3://bucket/pdm.xlsx`, `athena://banco` ou `athena://banco/prefixo`.
- O pipeline, o servidor MCP e o agente já leem esses endereços e gravam a saída e a auditoria em
  `s3://`.
- O que falta é configuração, uma rota de listagem na API e a escolha da origem no front.

### 1. Infraestrutura e configuração

- Base no S3: suba as planilhas (ex.: `s3://materiais/entrada/01_base_materiais.xlsx`).
- Base no Athena: uma tabela com colunas `codigo_material`, `descricao_longa` e as demais da base,
  todas `string`. A leitura é `SELECT *` e os nomes viram maiúsculas.
- PDM no Athena: uma tabela por aba, em minúsculas, com prefixo opcional. Com
  `athena://materiais/pdm`, são lidas:
  - `pdm_classes`, `pdm_atributos`;
  - `pdm_grupos_mercadoria`, `pdm_unidades`, `pdm_ncm_referencia`;
  - `pdm_substantivos_sobressalentes`, `pdm_substantivos_conexoes`;
  - `pdm_regras_gerais`.

  As colunas são as mesmas da planilha. Todas as 8 tabelas são obrigatórias
  (`pipeline.load_pdm` e `athena.read_tables`).
- No `.env` do serviço:

  ```
  SANEAMENTO_PREFIXOS=runs,s3://materiais/entrada,s3://materiais/saida,athena://materiais
  SANEAMENTO_SAIDA=s3://materiais/saida
  SANEAMENTO_AUDITORIA=s3://materiais/auditoria
  ATHENA_OUTPUT=s3://materiais/athena-resultados/
  AWS_DEFAULT_REGION=sa-east-1   # e AWS_PROFILE ou credenciais; em produção, prefira papel IAM
  ```

- Permissões IAM mínimas:
  - S3: `s3:GetObject` na entrada; `s3:PutObject` na saída, na auditoria e em `ATHENA_OUTPUT`;
    `s3:ListBucket` nos buckets;
  - Athena: `athena:StartQueryExecution`, `GetQueryExecution`, `GetQueryResults` e
    `StopQueryExecution`;
  - Glue: `glue:GetDatabase`, `GetTables` e `GetTable` (e `CreateTable`/`UpdateTable`, se for
    publicar o resultado).
- Teste antes pela CLI:

  ```bash
  uv run saneamento listar s3://materiais/entrada
  uv run saneamento listar athena://materiais
  uv run saneamento sanear --entrada athena://materiais/base_materiais --pdm athena://materiais/pdm --saida s3://materiais/saida/teste1
  uv run saneamento verificar --saida s3://materiais/saida/teste1
  ```

  Isso valida credenciais, região, workgroup e tipos de coluna, que o moto não cobre.

### 2. API: listar o que pode ser escolhido

Hoje a API não tem rota de listagem para o front: só o agente lista, via MCP. Acrescente em
`src/api.py`:

- `GET /api/fontes`, que devolve `SANEAMENTO_PREFIXOS` para o front montar a escolha;
- `GET /api/fontes/listar?endereco=...`, que devolve:
  - `storage.list_files(endereco)` para pasta local ou `s3://`;
  - `athena.list_tables(banco)` para `athena://banco`.

  Antes de listar, a rota sempre chama `storage.check_allowed(endereco, storage.allowed_prefixes())`,
  a mesma regra do servidor MCP. Fora dos prefixos: 400.
- Testes em `tests/test_api.py` com `mock_aws`, no padrão de `tests/test_storage.py` e
  `tests/test_athena.py`.
- Opcional: `POST /api/saneamentos` com só um `pedido` em texto (ex.: "Saneie a tabela
  athena://materiais/base_materiais com a PDM athena://materiais/pdm") já funciona no modo `agente`. O
  modelo usa `listar_tabelas_athena` e `listar_arquivos` para achar o resto.

### 3. Front (`../frontend`)

- `src/lib/saneamento/rotas.ts`: liberar `GET fontes` e `GET fontes/listar` no proxy.
- `src/lib/api/tipos.ts` e `src/lib/api/saneamento-api.ts`: métodos `fontes()` e
  `listar(endereco)` na porta `saneamento`, com leitura validada.
- `src/features/saneamento/SaneamentoBase.tsx`, para a base e para a PDM:
  - uma escolha de origem (`Segmented`): "Enviar do computador", "S3" ou "Athena";
  - S3 e Athena: campo de endereço com a lista dos prefixos liberados e um seletor com os objetos ou
    tabelas de `listar`;
  - o valor escolhido vai direto em `entrada` e `pdm` de `iniciar`, sem passar por
    `enviarArquivo`.
- Atualizar `tests/unit/saneamento.test.tsx` e `docs/api.md`. A verificação é
  `npm run verificar`.

### 4. Cuidados ao ler da nuvem

- **Download quando a saída está no S3.** `GET /api/saneamentos/{id}/arquivos/{nome}` lê o objeto
  inteiro na memória da API (o log tem ~17 MB). Com a saída no S3, troque por um redirecionamento
  para uma URL pré-assinada (`boto3 generate_presigned_url`, poucos minutos de validade). Atualize o
  proxy do front para aceitar o redirecionamento ou devolver a URL.
- **Base grande no Athena.** `athena.query` pagina `GetQueryResults` (1.000 linhas por página).
  Funciona para dezenas de milhares de linhas. Para milhões, use `UNLOAD` para Parquet no S3 e leia o
  Parquet com pandas.
- **Tipos.** Tudo é lido como texto. Uma coluna numérica no Athena (ex.: `codigo_material bigint`)
  ainda não foi testada: cuidado com zeros à esquerda.
- **Rastreabilidade.** O manifesto registra o URI e o sha256 do conteúdo lido, mais o id de cada
  consulta do Athena. Mantenha isso, porque é o que permite auditar de onde veio cada saneamento.
- **Segurança.**
  - Com S3 e Athena liberados, `SANEAMENTO_PREFIXOS` passa a ser o controle de acesso aos dados:
    libere só os prefixos e bancos necessários;
  - mantenha a API interna e configure o token compartilhado com o gateway; Cognito autentica User.
