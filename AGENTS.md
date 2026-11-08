# Saneamento service

This is the canonical developer briefing. `CLAUDE.md` points here so both coding agents use the same
requirements. Implementation status is explicit below; a proposed phase is not a delivered feature.

## Owner
Service owner to be confirmed; Matheus owns gateway/deployment integration (DogMode#78).

## Responsibility
Generate reviewable cleansing proposals without changing original datasets. Shared S3 publication
follows the plan below. Cadastro owns validated registration and its evidence; User approves proposals.

## Stack
Python 3.11, uv, FastAPI, MCP, pandas and scikit-learn; uv.lock pins dependencies.

## Commands
Use the commands in the briefing below. `docker build -t dogmode-saneamento .` builds the non-root runtime.

## Conventions
Preserve Portuguese domain names and existing Ruff conventions. Every non-health route requires
internal authentication before data access. Source datasets are never overwritten by this service.

## Contracts
Frontend → gateway → this service. The gateway verifies Cognito group User and supplies
`X-Internal-Token`, `X-User-Id` and `X-User-Role=cadastrista`. Only `GET /health` is public.
The shared analyst workspace has no company-tenancy model. Route changes require matching gateway
allowlists and frontend parsers. The proposed new endpoints below are not implemented yet.

## Data and integration status
- Region: **us-east-1**. Reuse the existing project-files bucket; no new S3 bootstrap.
- Original PDM is read-only. Cleansing outputs are proposals until explicitly approved.
- Shared exchange format: 15-column `base_materiais.csv`, accumulated code map, versioned current
  manifest and immutable `novos_cadastros/<date>/<code>.json` objects.
- Cadastro#20 prepares private CSV snapshot persistence for requests/materials/evidence/outbox in S3.
  That internal archive is **not** the shared current CSV or a new input format for Saneamento.
  The registration publisher and shared-current-state synchronization remain part of DogMode#78.
- Cognito public login is deployed and verified. Local protected routing/container checks passed;
  real S3 reading/output verification passed; current-base approval and registration consolidation remain unimplemented.
- Compose currently persists local Saneamento output in `saneamento-data`. Source workbooks are
  gitignored under `data/`; the three original challenge workbooks are present and uploaded to private S3 keys.
- HTTP jobs persist under `SANEAMENTO_AUDITORIA/_http/<session>.json`, locally or in S3.
  Initial reservation precedes202; 30s heartbeats keep active leases fresh. Completed direct/agent
  jobs survive restarts; a lease older than120s is reported interrupted without automatic replay.
  Graceful shutdown records interruption. Failed terminal writes never announce completion.
  Legacy agent session audits remain readable. Histories use the existing shared User workspace.
- IAM examples are a target per-service boundary. Containers in the same ECS task share one task role;
  that arrangement cannot claim per-container IAM isolation.

## Domain and S3 implementation briefing

# saneamento-service

Saneia a base de cadastro de materiais segundo a PDM (padrão descritivo de materiais), no Hackathon VX.
Encontra os cadastros do mesmo material, colapsa cada grupo num registro com a descrição padrão e
grava a base sanitizada, o mapa de códigos e a fila de revisão humana. Cada decisão e cada passo do
agente ficam registrados com horário e hash encadeado.

O frontend fica em `../frontend` (submódulo próprio, Next.js). Seu proxy de mesma origem chama
apenas o gateway. O gateway valida Cognito e encaminha `/saneamento/api/*` para `/api/*` neste serviço.

## Arquitetura

```
front (botão Sanitizar) ──► gateway autenticado ──► API HTTP (src/api.py) ──► agente LLM (src/agent) ──► servidor MCP (src/server.py)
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
uv run pytest                              # testes sem credenciais; S3/Athena/Glue simulados com moto
uv run pytest -m dados                     # base real de data/ (~2 min); precisa das planilhas em data/
uv run pytest -m claude                    # agente com o Claude real (tem custo)
uv run ruff check src tests
```

Para testar com o front: suba a API com `SANEAMENTO_PROVEDOR=claude SANEAMENTO_PREFIXOS=data,runs uv run saneamento api`
e, em `../frontend`, rode `GATEWAY_URL=http://127.0.0.1:8080 npm run dev`. A tela fica em
`http://localhost:3000/saneamento`. O Node 24 está em `~/.local/node-v24/bin`, que não está no PATH
por padrão. Configure o mesmo token interno no gateway e no serviço, e as variáveis públicas de
Cognito no frontend; `GATEWAY_URL` sozinho não autentica as chamadas. O papel humano é User.

## Configuração (`.env` na raiz; o ambiente tem prioridade)

| Variável | Uso |
|---|---|
| `CLAUDE_API_KEY` / `OPENAI_API_KEY` | chave do provedor do agente. Não inspecione nem versione valores reais do `.env` |
| `INTERNAL_SERVICE_TOKEN` | segredo interno compartilhado com o gateway; toda rota exceto `GET /health` exige também `X-User-Id` e `X-User-Role=cadastrista` |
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
- Hoje o front envia a base e a PDM (`POST /api/arquivos`, gravadas em `runs/uploads/`). Isso é
  provisório: o destino é ler do S3, sem envio, conforme a seção abaixo.

## Próximos passos: armazenamento no S3

### A proposta

- Um bucket com três pastas:
  - `arquivos_originais`: arquivos de origem;
  - `arquivos_sanitizados`: PDM e base de materiais limpas;
  - `agent_logs`: logs do agente.
- O usuário não envia arquivos pelo front: eles já estão no S3. O back lê do S3 e, quando o usuário
  aperta "Sanitizar", grava o resultado em `arquivos_sanitizados`.
- Novos materiais passam pelo backend de cadastro, que evita preenchimento errado. Depois, são
  concatenados à base de materiais de `arquivos_sanitizados`.

### Avaliação

**Faz sentido e fica como está:**
- um bucket só, com pastas (prefixos) por papel;
- originais separados das saídas;
- o front sem upload, com o back lendo do S3;
- os logs do agente à parte;
- o cadastro validado antes de entrar na base.

O código atual já grava cada saneamento numa pasta nova (`<SANEAMENTO_SAIDA>/<sessao>/`) e a
auditoria em `<SANEAMENTO_AUDITORIA>/<sessao>/`, e nunca sobrescreve. Com as variáveis da seção
"O que já funciona só com configuração", isso cai direto nas pastas propostas.

**Pontos de maior atenção, e como ficam:**

1. **Não pode existir "uma" base sanitizada sobrescrita a cada clique.**
   - Problema: perde o histórico, quebra a auditoria (o manifesto e o log apontam para arquivos que
     mudaram), e dois cliques ao mesmo tempo se atropelam.
   - Correção: cada saneamento grava em `arquivos_sanitizados/execucoes/<sessao>/`, que é imutável.
     A base em uso fica em `arquivos_sanitizados/vigente/`, que só muda por aprovação (item 3) e por
     consolidação (item 5).
2. **A PDM não é sanitizada.**
   - A PDM é o padrão, a régua: o serviço lê, nunca limpa nem grava.
   - Correção: ela fica em `arquivos_originais/pdm/<versao>/`. O manifesto de cada execução registra
     qual PDM foi usada (URI + sha256). Em `arquivos_sanitizados` só entra a base de materiais.
3. **"Sanitizado" ainda não é "aprovado".**
   - As consolidações são propostas: a regra 10 decide os pares, mas a junção de códigos precisa de
     aprovação humana antes de valer.
   - Correção: uma etapa explícita "Aprovar e tornar vigente", com responsável e data. Só a base
     vigente recebe novos cadastros e serve de entrada para o próximo saneamento.
4. **Log de decisões não é log do agente.**
   - `log_decisoes.jsonl.gz`, `antes_depois.jsonl.gz` e `manifest.json` são a prova da execução, e o
     manifesto amarra os hashes deles à saída. Eles ficam junto da execução.
   - `agent_logs/` recebe só a auditoria do agente (`eventos.jsonl` e `sessao.json`), que é o que
     `SANEAMENTO_AUDITORIA` já grava.
5. **Concatenar cada novo cadastro direto na planilha da base não funciona.**
   - Problemas:
     - reescrever um `.xlsx` de 6,6 MB a cada cadastro é lento;
     - dois cadastros simultâneos perdem um deles, porque o S3 não tem trava de arquivo;
     - o histórico some.
   - Correção, em duas partes:
     - append-only: cada cadastro aprovado vira um objeto pequeno e imutável em
       `arquivos_sanitizados/novos_cadastros/AAAA/MM/DD/<codigo>.json`;
     - uma **consolidação** periódica junta a vigente com os novos e gera a próxima vigente.
   - A fonte da verdade dos novos cadastros continua sendo o cadastro-service, com persistência no S3
     por decisão do Matheus. O objeto `novos_cadastros` é a publicação que alimenta o saneamento;
     não substitui pedidos, evidências e aprovações internos do Cadastro.
6. **A base sanitizada e a base de materiais têm colunas diferentes.**
   - `BASE_SANITIZADA` tem 16 colunas próprias: `CODIGO_SUGERIDO`, `CODIGOS_ORIGEM`,
     `DESCRICAO_PADRAO_PDM`, `UNIDADE_PDM` etc.
   - A base de materiais tem 15: `CODIGO_MATERIAL`, `DESCRICAO_CURTA`, `DESCRICAO_LONGA`, `CENTRO`,
     `ESTOQUE_ATUAL`, `PRECO_MEDIO_UNITARIO` etc.
   - Sem um formato comum, não há como concatenar os novos cadastros nem usar o resultado como
     entrada do próximo saneamento.
   - Correção: o pipeline passa a gravar também `base_materiais.csv` no **layout original de 15
     colunas** (mapeamento em "Formato de `base_materiais.csv`"). Esse é o formato da vigente, dos
     novos cadastros e da entrada dos próximos saneamentos. O `.xlsx` continua para leitura humana.
7. **O ciclo precisa fechar.**
   - O segundo saneamento em diante lê `base_materiais.csv` da versão indicada por `vigente/vigente.json` (já com os novos consolidados), e
     não `arquivos_originais/`. Se lesse os originais, descartaria os novos cadastros e as aprovações.
   - Sanear de novo a vigente também pega duplicatas entre um cadastro novo e um antigo que tenham
     escapado da checagem do cadastro.
8. **Códigos absorvidos não podem voltar.**
   - Um código que virou ABSORVIDO no `MAPA_CODIGOS` não pode ser gerado de novo pelo cadastro.
   - A vigente guarda o mapa acumulado (`vigente/mapa_codigos.csv`) para o cadastro-service e a
     consolidação conferirem.
9. **Concorrência.**
   - Troca da vigente: gravação condicional (`If-Match` com o ETag lido; o boto3 instalado aceita
     `IfMatch` e `IfNoneMatch`).
   - Novos cadastros: `If-None-Match: *`, para nunca sobrescrever um objeto.
   - Um saneamento por processo: `SANEAMENTO_MAX_EXECUCOES=1`, que já é o padrão.
    Isso não trava tarefas distintas durante rollout; publicação precisa de CAS independentemente do semáforo.
10. **Segurança do bucket.**
    - Acesso público bloqueado, versionamento ligado, criptografia padrão.
    - Permissões por pasta. Nenhum serviço apaga objetos, e só a carga manual grava em
      `arquivos_originais/`.

### Layout do bucket

```
s3://<bucket>/        bucket existente privado, versionado e criptografado, em us-east-1
├── arquivos_originais/                          entrada; somente leitura para os serviços
│   ├── base_materiais/AAAA-MM-DD/01_base_materiais.xlsx    extração do ERP, nunca editada
│   └── pdm/v1/03_padrao_cadastro_PDM.xlsx                   padrão de referência (não é saneado)
├── arquivos_sanitizados/
│   ├── execucoes/<sessao>/                      um saneamento (proposta), imutável
│   │   ├── base_sanitizada.xlsx                 RESUMO, BASE_SANITIZADA, MAPA_CODIGOS, REVISAO
│   │   ├── base_materiais.csv                   NOVO: layout original de 15 colunas
│   │   ├── log_decisoes.jsonl.gz, antes_depois.jsonl.gz
│   │   └── manifest.json                        hashes de entrada, PDM e arquivos
│   ├── vigente/                                 a base aprovada, em uso
│   │   ├── versoes/<id>/                        objetos imutáveis de uma versão aprovada
│   │   │   ├── base_materiais.csv               entrada do próximo saneamento e do cadastro
│   │   │   ├── base_materiais.xlsx              cópia para leitura humana
│   │   │   └── mapa_codigos.csv                 código antigo -> vigente, acumulado
│   │   └── vigente.json                         ponteiro atômico: prefixo, aprovação, hashes, versão
│   └── novos_cadastros/AAAA/MM/DD/<codigo>.json  um objeto por cadastro aprovado (append-only)
└── agent_logs/<sessao>/eventos.jsonl, sessao.json        auditoria do agente
```

- Nomes em ASCII, sem espaços nem acentos. Datas em UTC (`AAAA-MM-DD`). `<sessao>` é o id da sessão
  do agente (ex.: `20261108T042132Z-a1f332`), que também é o `id` da API.
- O S3 não tem pastas de verdade: os prefixos passam a existir quando o primeiro objeto é gravado.
  Para elas aparecerem no console desde o início, crie objetos vazios terminados em `/`.
- Os arquivos de cada versão são imutáveis; leitores nunca juntam arquivos de versões distintas.
- Versões antigas do ponteiro ficam pelo versionamento do bucket e por
  `vigente/historico/<versao>/vigente.json`.

`vigente.json`:

```json
{
  "versao": 3,
  "execucao": "s3://<bucket>/arquivos_sanitizados/execucoes/20261108T042132Z-a1f332",
  "tipo": "saneamento",
  "prefixo": "s3://<bucket>/arquivos_sanitizados/vigente/versoes/<id-imutavel>",
  "aprovado_por": "usuario@empresa",
  "aprovado_em": "2026-11-08T05:00:00+00:00",
  "observacao": "revisado pela equipe de cadastro",
  "materiais": 21129,
  "novos_cadastros_ate": "2026-11-08T04:21:32+00:00",
  "arquivos": {"base_materiais.csv": "<sha256>", "mapa_codigos.csv": "<sha256>"}
}
```

`tipo` vale `saneamento` ou `consolidacao`. `novos_cadastros_ate` é informativo: não é um cursor suficiente para entregas atrasadas do outbox.
O manifesto da consolidação deve registrar as chaves/versões e hashes exatos consumidos, sem depender
apenas de horário. Uma entrega tardia não pode ficar esquecida por ter data anterior ao corte.

Novo cadastro (`novos_cadastros/2026/11/09/29384756.json`):

```json
{
  "material": {"CODIGO_MATERIAL": "29384756", "DESCRICAO_CURTA": "...", "DESCRICAO_LONGA": "...",
               "UNIDADE_MEDIDA": "PC", "NCM": "7318.15.00", "...": "as 15 colunas da base"},
  "id_pdm": "PDM001",
  "pedido": "SC-202600011",
  "checagem_duplicidade": {"resultado": "SEM_DUPLICATA", "base_vigente_versao": 3},
  "cadastrado_por": "usuario@empresa",
  "cadastrado_em": "2026-11-09T13:02:11+00:00"
}
```

### Formato de `base_materiais.csv`

- UTF-8, separador `;`, uma linha por material, as 15 colunas da base original na mesma ordem.
  `pipeline.read_base` já lê CSV.
- Mapeamento a partir de cada linha de `BASE_SANITIZADA` e do cadastro sobrevivente:

| Coluna | Valor |
|---|---|
| `CODIGO_MATERIAL` | `CODIGO_SUGERIDO` |
| `DESCRICAO_LONGA` | `DESCRICAO_PADRAO_PDM` (com classe) ou `DESCRICAO_ORIGINAL` (sem classe) |
| `DESCRICAO_CURTA` | gerada da descrição padrão, no máximo 40 caracteres, mesma regra de `../frontend/src/lib/pdm/descricao.ts` |
| `UNIDADE_MEDIDA` | `UNIDADE_PDM`, ou `UNIDADE_ORIGINAL` sem classe |
| `NCM`, `FABRICANTE`, `REFERENCIA_FABRICANTE` | da linha sanitizada |
| `GRUPO_MERCADORIA` | `GRUPO_MERCADORIA_PDM`, ou o original sem classe |
| `STATUS` | `STATUS_ORIGINAL` do sobrevivente |
| `CENTRO`, `DATA_CRIACAO`, `USUARIO_CRIACAO`, `DATA_ULTIMA_MOVIMENTACAO`, `PRECO_MEDIO_UNITARIO` | do cadastro sobrevivente (ler da base de entrada pelo código) |
| `ESTOQUE_ATUAL` | **decisão de negócio pendente**. Proposta: soma do grupo quando todos têm a mesma unidade; senão, o do sobrevivente, com aviso no `RESUMO` |

### Fluxos

1. **Carga inicial.** A equipe de dados sobe a extração do ERP e a PDM para `arquivos_originais/`
   (AWS CLI ou console). Nenhum serviço grava ali.
2. **Saneamento (botão).**
   - O front mostra a entrada padrão: `base_materiais.csv` da versão indicada por `vigente/vigente.json` se existir; senão, a base mais
     recente de `arquivos_originais/base_materiais/`. Mostra também a PDM mais recente. O usuário pode
     trocar a escolha numa lista.
   - Ao apertar, a API inicia o agente com `entrada` e `pdm` em `s3://`.
   - O resultado vai para `execucoes/<sessao>/` e a auditoria para `agent_logs/<sessao>/`.
3. **Aprovação.**
   - Na tela de resultado, o responsável aperta "Aprovar e tornar vigente" e confirma num diálogo.
   - A API confere a execução (`pipeline.verify`), grava CSV/XLSX/mapa em um prefixo imutável da
     versão e publica somente o ponteiro `vigente.json` com `If-Match` no ETag anterior. Os leitores
     resolvem todas as chaves e hashes pelo mesmo ponteiro; copiar vários arquivos mutáveis antes
     da troca não é uma transação e pode expor versões misturadas.
     Se a vigente mudou no meio, a aprovação falha com 409 e pede para recarregar.
4. **Novo cadastro.**
   - O cadastro-service valida o preenchimento (PDM, atributos, NCM) e faz a checagem de duplicidade
     contra a vigente (manifesto `vigente/vigente.json` e o CSV no prefixo imutável referenciado).
   - Depois de persistir material, evidências e outbox no estado durável do Cadastro no S3, publica `novos_cadastros/AAAA/MM/DD/<codigo>.json` com
     `If-None-Match: *`. O publicador recuperável do outbox do próprio Cadastro deve executar essa cópia e confirmar
     a entrega depois do sucesso. O antigo `worker-service` foi retirado; não é uma dependência ativa.
   - O código novo não pode existir na vigente nem no `mapa_codigos.csv`.
5. **Consolidação** (agendada, por exemplo diária, ou por um botão "Consolidar novos cadastros").
   - Lê a vigente e os objetos de `novos_cadastros/` ainda não incluídos nos manifestos de consolidação.
   - Confere: códigos únicos, nenhum absorvido, as 15 colunas.
   - Grava uma execução `tipo=consolidacao` em `execucoes/<id>/`. O manifesto lista as chaves e os
     sha256 dos novos incluídos.
   - Promove a vigente pelo mesmo caminho da aprovação. Pode ser automática, porque cada cadastro já
     foi validado, ou exigir aprovação.
6. **Próximo saneamento.** Usa `base_materiais.csv` da versão indicada por `vigente/vigente.json` como entrada, e o ciclo recomeça.

### O que já funciona só com configuração

Com o bucket criado e os arquivos em `arquivos_originais/`, o `.env` do serviço fica assim:

```
SANEAMENTO_PREFIXOS=s3://<bucket>/arquivos_originais,s3://<bucket>/arquivos_sanitizados,s3://<bucket>/agent_logs
SANEAMENTO_PDM=s3://<bucket>/arquivos_originais/pdm/v1/03_padrao_cadastro_PDM.xlsx
SANEAMENTO_SAIDA=s3://<bucket>/arquivos_sanitizados/execucoes
SANEAMENTO_AUDITORIA=s3://<bucket>/agent_logs
AWS_DEFAULT_REGION=us-east-1     # credenciais pela cadeia padrão; em produção, papel IAM
```

Assim:
- `uv run saneamento sanear --entrada s3://<bucket>/arquivos_originais/base_materiais/2026-11-08/01_base_materiais.xlsx --pdm ... --saida s3://<bucket>/arquivos_sanitizados/execucoes/teste1`
  já funciona;
- o agente grava em `execucoes/<sessao>/` e a auditoria em `agent_logs/<sessao>/`;
- `POST /api/saneamentos` com `entrada` e `pdm` em `s3://` já funciona.

O que falta: o front ainda exige envio de arquivo, e não existem `base_materiais.csv`, a vigente, a
aprovação, os novos cadastros nem a consolidação.

### Plano de implementação

Cada fase termina com `uv run pytest`, `uv run ruff check src tests`, `uv run pytest -m dados` (o
resultado esperado não pode mudar) e, no front, `npm run verificar`. Testes de S3 usam `moto` com
`mock_aws`. O moto pode não implementar `IfMatch`/`IfNoneMatch`: se não implementar, teste a lógica
de conflito trocando o cliente S3 por um falso, no padrão de `tests/test_athena.py::test_consulta_com_falha`.

**Fase 0: infraestrutura existente e carga inicial.**

O bucket já foi provisionado pelo stack CloudFormation `dogmode-dev-files`, no perfil `dogmode`,
região `us-east-1`. Descubra seu nome por `describe-stacks`; não crie outro bucket nem repita o
bootstrap. A última inspeção de 2026-11-08 confirmou o bucket vazio. A equipe de dados ainda deve
fornecer e carregar os arquivos de origem; os exemplos abaixo não afirmam que os objetos existem.

```bash
aws cloudformation describe-stacks --profile dogmode --region us-east-1 --stack-name dogmode-dev-files
# Depois de confirmar os arquivos locais e o nome retornado pelo stack:
aws s3 cp data/01_base_materiais.xlsx s3://<bucket>/arquivos_originais/base_materiais/<data-UTC>/01_base_materiais.xlsx --profile dogmode --region us-east-1
aws s3 cp data/03_padrao_cadastro_PDM.xlsx s3://<bucket>/arquivos_originais/pdm/<versao>/03_padrao_cadastro_PDM.xlsx --profile dogmode --region us-east-1
```

- S3 Block Public Access, versionamento, SSE-S3 e transporte seguro já fazem parte do bootstrap.
- Apenas a carga autorizada grava originais; os serviços não os sobrescrevem nem apagam versões.
- Retenção de documentos e versões permanece sem expiração automática. Transição/expiração exige
  decisão explícita; não aplicar os exemplos antigos de 90 dias/N dias como política aprovada.
- Pronto quando a carga real for verificada, IAM por prefixo estiver configurado e os comandos de
  leitura/saneamento passarem na conta real. O bucket existir não conclui essa fase.

**Fase 1: ler do S3, sem envio pelo front.**
- `src/api.py`:
  - `GET /api/fontes` devolve as entradas sugeridas:
    - base: a vigente, se houver, senão o objeto mais recente de `arquivos_originais/base_materiais/`;
    - PDM: a mais recente de `arquivos_originais/pdm/`;
    - mais as listas para escolha.
  - `GET /api/fontes/listar?endereco=...` sempre passa por `storage.check_allowed`.
  - Nova variável `SANEAMENTO_ENVIO_ARQUIVOS` (padrão `0`): com `0`, `POST /api/arquivos` responde
    404. O envio continua só para uso local.
  - Novas variáveis `SANEAMENTO_ORIGINAIS` e `SANEAMENTO_VIGENTE`, com os prefixos de originais e da
    vigente.
- `src/storage/s3.py`: listagem com `LastModified`, para achar o mais recente.
- Download com a saída no S3: `GET /api/saneamentos/{id}/arquivos/{nome}` responde 307 para uma URL
  pré-assinada (`generate_presigned_url`, 5 minutos), em vez de ler 17 MB na memória.
- Front (`../frontend`):
  - `src/lib/saneamento/rotas.ts`: liberar `GET fontes` e `GET fontes/listar`;
  - porta `saneamento`: acrescentar `fontes()` e `listar()`;
  - `SaneamentoBase.tsx`: trocar `EnvioArquivo` por "Entrada" e "PDM" já preenchidos com a sugestão
    (endereço em monoespaçada, origem "S3") e um botão "Trocar" que abre a lista;
  - o proxy precisa repassar o 307 sem segui-lo (`redirect: "manual"`, como já faz) e manter o
    header `Location`.
- Pronto quando: o botão saneia um arquivo de `arquivos_originais/` sem nenhum upload, e a saída
  aparece em `execucoes/<sessao>/`.

**Fase 2: `base_materiais.csv` na saída.**
- `src/pipeline/pipeline.py`:
  - gerar o CSV no `build_outputs`, com o mapeamento da tabela acima;
  - acrescentar o arquivo em `OUTPUTS` e no manifesto, e conferir no `verify`;
  - lembrar que a lista de arquivos de saída do front (`ARQUIVOS_SANEAMENTO` em `rotas.ts`) e o
    `test_sanear_s3` mudam junto.
- Teste: o CSV relido por `read_base` dá o mesmo número de materiais da `BASE_SANITIZADA`, com
  códigos únicos.
- Teste: sanear de novo o próprio CSV não consolida mais nada, porque as duplicatas já saíram.
  Esse teste prova que o ciclo fecha.

**Fase 3: aprovação e vigente.**
- `src/storage`:
  - `write(..., se_nao_existir=True)` com `IfNoneMatch="*"`;
  - `write(..., etag=...)` com `IfMatch`;
  - `head(uri)` para ler o ETag;
  - no backend local, o equivalente com `os.open(O_EXCL)` e comparação de hash.
- `src/api.py`:
  - `POST /api/saneamentos/{id}/aprovar` com `{"observacao"}`; o responsável é o `X-User-Id` confiável
    encaminhado pelo gateway, nunca um valor enviado pelo navegador. Valida, grava os arquivos da versão em prefixo imutável, acumula o mapa e publica
    `vigente.json` condicionalmente (primeira publicação: `If-None-Match: *`). Responde 409 se a vigente mudou e 422 se a verificação falhar;
  - `GET /api/vigente` devolve o conteúdo de `vigente.json`.
- CLI: `uv run saneamento aprovar <sessao> --responsavel ...`.
- Front: botão "Aprovar e tornar vigente" no `Resultado.tsx`, com `Dialog` e campo de observação, e
  um selo "Vigente vN" quando a execução for a vigente.
- Pronto quando: aprovar troca a vigente, aprovar duas vezes ao mesmo tempo deixa uma só vencedora, e
  o histórico fica em `vigente/historico/`.

**Fase 4: novos cadastros** (no cadastro-service, outro repositório; aqui fica o contrato).
- A checagem de duplicidade do cadastro passa a usar a vigente. Recarrega quando
  `vigente.json.versao` mudar.
- Depois de gravar, escreve `novos_cadastros/AAAA/MM/DD/<codigo>.json` (formato acima) com
  `If-None-Match: *`. Se o código já existir no S3, trata como erro, nunca sobrescreve.
- Permissão IAM só para `PutObject` em `arquivos_sanitizados/novos_cadastros/*` e `GetObject` em
  `arquivos_sanitizados/vigente/*`.

**Fase 5: consolidação e ciclo.**
- `src/pipeline/consolidar.py` com `consolidar(vigente, novos_prefixo, saida)`:
  - lê a vigente e os objetos ainda não incluídos, usando o conjunto de chaves/versões do manifesto;
  - confere códigos únicos e nenhum absorvido;
  - grava a execução `tipo=consolidacao` com manifesto (chaves e hashes dos novos) e log.
- CLI `uv run saneamento consolidar` e rota `POST /api/consolidacoes`, para disparar por agenda
  (EventBridge, cron) ou por botão.
- Opcional: ferramenta MCP `consolidar_novos_cadastros`, para o agente poder fazer isso por pedido.
- O próximo saneamento usa a vigente, conforme a Fase 1.
- Pronto quando: um cadastro novo aparece na vigente depois da consolidação, entra no saneamento
  seguinte e um duplicado proposital dele é consolidado.

**Fase 6 (opcional): consulta no Athena.**
- Publicar `base_materiais.csv` da versão indicada por `vigente/vigente.json` e `novos_cadastros/` como tabelas no Glue. O publicador
  `athena.register` já existe para Parquet. Criar a view
  `base_atual = vigente UNION ALL novos ainda não consolidados`.
- Assim, a base atual fica consultável em tempo real, sem esperar a consolidação.

### Permissões IAM (papel do saneamento-service)

```json
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::<bucket>",
   "Condition": {"StringLike": {"s3:prefix": ["arquivos_originais/*", "arquivos_sanitizados/*", "agent_logs/*"]}}},
  {"Effect": "Allow", "Action": "s3:GetObject", "Resource": ["arn:aws:s3:::<bucket>/arquivos_originais/*",
    "arn:aws:s3:::<bucket>/arquivos_sanitizados/execucoes/*",
    "arn:aws:s3:::<bucket>/arquivos_sanitizados/vigente/*",
    "arn:aws:s3:::<bucket>/arquivos_sanitizados/novos_cadastros/*",
    "arn:aws:s3:::<bucket>/agent_logs/*"]},
  {"Effect": "Allow", "Action": "s3:PutObject", "Resource": [
    "arn:aws:s3:::<bucket>/arquivos_sanitizados/execucoes/*",
    "arn:aws:s3:::<bucket>/arquivos_sanitizados/vigente/*",
    "arn:aws:s3:::<bucket>/agent_logs/*"]},
  {"Effect": "Deny", "Action": ["s3:DeleteObject", "s3:DeleteObjectVersion"], "Resource": "arn:aws:s3:::<bucket>/*"},
  {"Effect": "Deny", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::<bucket>/arquivos_originais/*"}
]}
```

- `vigente/*` só é gravado pela rota de aprovação e pela consolidação. Para separar isso também na
  AWS, rode esses dois num papel próprio.
- O front não tem nenhuma permissão na AWS: tudo passa pela API.

### Decisões pendentes

- O papel humano é User (cadastrista); a aprovação registra sua identidade autenticada.
- Se a consolidação de novos cadastros é automática ou também exige confirmação humana.
- Regra de `ESTOQUE_ATUAL` (e de `CENTRO`) nos materiais consolidados.
- Por quanto tempo guardar `agent_logs/`, as execuções não aprovadas e as versões antigas.
- Se a vigente também vira tabela no Athena (Fase 6) ou fica só em CSV.

### Cuidados

- **Base grande no Athena.** `athena.query` pagina `GetQueryResults` (1.000 linhas por página).
  Funciona para dezenas de milhares de linhas. Para milhões, use `UNLOAD` para Parquet no S3.
- **Tipos.** Tudo é lido como texto. Uma coluna numérica (ex.: `codigo_material bigint` no Athena)
  ainda não foi testada: cuidado com zeros à esquerda.
- **Rastreabilidade.** O manifesto registra o URI e o sha256 do conteúdo lido, mais o id de cada
  consulta do Athena. Mantenha isso, porque é o que permite auditar de onde veio cada saneamento.
- **Segurança.**
  - Com S3 e Athena liberados, `SANEAMENTO_PREFIXOS` passa a ser o controle de acesso aos dados:
    libere só os prefixos e bancos necessários;
  - mantenha a API interna e configure o token compartilhado com o gateway; Cognito autentica User.
  - o nome de quem aprova vem da identidade autenticada, nunca de um campo livre.

### Alternativa: base e PDM no Athena

O código também lê a base de `athena://banco/tabela` e a PDM de `athena://banco[/prefixo]`, com
uma tabela por aba em minúsculas. Com `athena://materiais/pdm`, as tabelas são:
- `pdm_classes`, `pdm_atributos`;
- `pdm_grupos_mercadoria`, `pdm_unidades`, `pdm_ncm_referencia`;
- `pdm_substantivos_sobressalentes`, `pdm_substantivos_conexoes`;
- `pdm_regras_gerais`.

Todas são obrigatórias e têm as colunas em `string`. Para usar, libere `athena://materiais` em
`SANEAMENTO_PREFIXOS`. Defina também `ATHENA_OUTPUT` e dê ao papel as permissões de Athena
(`StartQueryExecution`, `GetQueryExecution`, `GetQueryResults` e `StopQueryExecution`) e de Glue
(`GetDatabase`, `GetTables` e `GetTable`).

## Shared S3 runtime integration

HTTP `GET /api/fontes` selects the approved current base, falling back to the latest original; PDM stays read-only. `SANEAMENTO_ENVIO_ARQUIVOS=0` disables uploads. The pipeline exports the 15-column UTF-8 semicolon CSV and code map with manifest hashes. Stock is preserved from the survivor, never summed without an approved rule. `POST /api/saneamentos/{id}/aprovar` requires a completed verified run, uses the authenticated identity, and promotes an immutable version with compare-and-swap against the base captured at job creation. `GET /api/vigente` exposes the pointer and ETag. `POST /api/consolidacoes` consumes immutable approved-registration objects, records their exact hashes, rejects reused/absorbed codes, and advances the pointer conditionally. Local and S3 stores support these checks. Concurrent stale approvals return409. These implementations supersede the earlier pending-state inventory; live verification is recorded in the parent integration task.
