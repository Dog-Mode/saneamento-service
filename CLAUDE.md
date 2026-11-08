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
   - A fonte da verdade dos novos cadastros continua sendo o backend de cadastro (cadastro-service).
     O S3 recebe a cópia que alimenta o saneamento.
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
   - O segundo saneamento em diante lê `vigente/base_materiais.csv` (já com os novos consolidados), e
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
   - Um saneamento por vez: `SANEAMENTO_MAX_EXECUCOES=1`, que já é o padrão.
10. **Segurança do bucket.**
    - Acesso público bloqueado, versionamento ligado, criptografia padrão.
    - Permissões por pasta. Nenhum serviço apaga objetos, e só a carga manual grava em
      `arquivos_originais/`.

### Layout do bucket

```
s3://<bucket>/        privado, versionado, criptografado (ex.: dogmode-materiais-<conta>, sa-east-1)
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
│   │   ├── base_materiais.csv                   entrada do próximo saneamento e da checagem do cadastro
│   │   ├── base_materiais.xlsx                  cópia para leitura humana
│   │   ├── mapa_codigos.csv                     código antigo -> código vigente, acumulado
│   │   └── vigente.json                         ponteiro: execução de origem, aprovação, hashes, versão
│   └── novos_cadastros/AAAA/MM/DD/<codigo>.json  um objeto por cadastro aprovado (append-only)
└── agent_logs/<sessao>/eventos.jsonl, sessao.json        auditoria do agente
```

- Nomes em ASCII, sem espaços nem acentos. Datas em UTC (`AAAA-MM-DD`). `<sessao>` é o id da sessão
  do agente (ex.: `20261108T042132Z-a1f332`), que também é o `id` da API.
- O S3 não tem pastas de verdade: os prefixos passam a existir quando o primeiro objeto é gravado.
  Para elas aparecerem no console desde o início, crie objetos vazios terminados em `/`.
- Versões antigas da vigente ficam pelo versionamento do bucket e por
  `vigente/historico/<versao>/vigente.json`.

`vigente.json`:

```json
{
  "versao": 3,
  "execucao": "s3://<bucket>/arquivos_sanitizados/execucoes/20261108T042132Z-a1f332",
  "tipo": "saneamento",
  "aprovado_por": "usuario@empresa",
  "aprovado_em": "2026-11-08T05:00:00+00:00",
  "observacao": "revisado pela equipe de cadastro",
  "materiais": 21129,
  "novos_cadastros_ate": "2026-11-08T04:21:32+00:00",
  "arquivos": {"base_materiais.csv": "<sha256>", "mapa_codigos.csv": "<sha256>"}
}
```

`tipo` vale `saneamento` ou `consolidacao`. `novos_cadastros_ate` diz até que horário os novos
cadastros já estão dentro da vigente.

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
   - O front mostra a entrada padrão: `vigente/base_materiais.csv` se existir; senão, a base mais
     recente de `arquivos_originais/base_materiais/`. Mostra também a PDM mais recente. O usuário pode
     trocar a escolha numa lista.
   - Ao apertar, a API inicia o agente com `entrada` e `pdm` em `s3://`.
   - O resultado vai para `execucoes/<sessao>/` e a auditoria para `agent_logs/<sessao>/`.
3. **Aprovação.**
   - Na tela de resultado, o responsável aperta "Aprovar e tornar vigente" e confirma num diálogo.
   - A API confere a execução (`pipeline.verify`), copia `base_materiais.csv` e `.xlsx` para
     `vigente/`, acumula o `mapa_codigos.csv` e grava `vigente.json` com `If-Match` no ETag anterior.
     Se a vigente mudou no meio, a aprovação falha com 409 e pede para recarregar.
4. **Novo cadastro.**
   - O cadastro-service valida o preenchimento (PDM, atributos, NCM) e faz a checagem de duplicidade
     contra a vigente (`vigente/base_materiais.csv` e `vigente.json`).
   - Depois de gravar no banco dele, grava `novos_cadastros/AAAA/MM/DD/<codigo>.json` com
     `If-None-Match: *`. Se houver outbox (`/v1/eventos`), o worker do outbox é o lugar natural para
     isso, porque não perde gravação se o S3 cair.
   - O código novo não pode existir na vigente nem no `mapa_codigos.csv`.
5. **Consolidação** (agendada, por exemplo diária, ou por um botão "Consolidar novos cadastros").
   - Lê a vigente e os `novos_cadastros/` gravados depois de `vigente.json.novos_cadastros_ate`.
   - Confere: códigos únicos, nenhum absorvido, as 15 colunas.
   - Grava uma execução `tipo=consolidacao` em `execucoes/<id>/`. O manifesto lista as chaves e os
     sha256 dos novos incluídos.
   - Promove a vigente pelo mesmo caminho da aprovação. Pode ser automática, porque cada cadastro já
     foi validado, ou exigir aprovação.
6. **Próximo saneamento.** Usa `vigente/base_materiais.csv` como entrada, e o ciclo recomeça.

### O que já funciona só com configuração

Com o bucket criado e os arquivos em `arquivos_originais/`, o `.env` do serviço fica assim:

```
SANEAMENTO_PREFIXOS=s3://<bucket>/arquivos_originais,s3://<bucket>/arquivos_sanitizados,s3://<bucket>/agent_logs
SANEAMENTO_PDM=s3://<bucket>/arquivos_originais/pdm/v1/03_padrao_cadastro_PDM.xlsx
SANEAMENTO_SAIDA=s3://<bucket>/arquivos_sanitizados/execucoes
SANEAMENTO_AUDITORIA=s3://<bucket>/agent_logs
AWS_DEFAULT_REGION=sa-east-1     # credenciais pela cadeia padrão; em produção, papel IAM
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

**Fase 0: infraestrutura** (de preferência em IaC no repositório de infra; abaixo, o equivalente em
AWS CLI):

```bash
B=dogmode-materiais-<conta>; R=sa-east-1
aws s3api create-bucket --bucket $B --region $R --create-bucket-configuration LocationConstraint=$R
aws s3api put-public-access-block --bucket $B --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-versioning --bucket $B --versioning-configuration Status=Enabled
aws s3api put-bucket-encryption --bucket $B --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"AES256"}}]}'
for p in arquivos_originais/ arquivos_sanitizados/ agent_logs/; do aws s3api put-object --bucket $B --key $p; done
aws s3 cp data/01_base_materiais.xlsx s3://$B/arquivos_originais/base_materiais/2026-11-08/01_base_materiais.xlsx
aws s3 cp data/03_padrao_cadastro_PDM.xlsx s3://$B/arquivos_originais/pdm/v1/03_padrao_cadastro_PDM.xlsx
```

- Regras de ciclo de vida, para a equipe definir:
  - `agent_logs/` e `execucoes/` não aprovadas vão para uma classe mais barata depois de 90 dias;
  - versões não correntes expiram depois de N dias, exceto em `vigente/`.
- Pronto quando: os comandos de "O que já funciona só com configuração" rodam contra a conta real e
  o `verificar` dá válido.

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
  - `POST /api/saneamentos/{id}/aprovar` com `{"responsavel", "observacao"}` (o responsável virá da
    identidade do gateway quando houver login). Valida, copia para `vigente/`, acumula o mapa e grava
    `vigente.json` com `If-Match`. Responde 409 se a vigente mudou e 422 se a verificação falhar;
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
  - lê a vigente e os novos depois de `novos_cadastros_ate`;
  - confere códigos únicos e nenhum absorvido;
  - grava a execução `tipo=consolidacao` com manifesto (chaves e hashes dos novos) e log.
- CLI `uv run saneamento consolidar` e rota `POST /api/consolidacoes`, para disparar por agenda
  (EventBridge, cron) ou por botão.
- Opcional: ferramenta MCP `consolidar_novos_cadastros`, para o agente poder fazer isso por pedido.
- O próximo saneamento usa a vigente, conforme a Fase 1.
- Pronto quando: um cadastro novo aparece na vigente depois da consolidação, entra no saneamento
  seguinte e um duplicado proposital dele é consolidado.

**Fase 6 (opcional): consulta no Athena.**
- Publicar `vigente/base_materiais.csv` e `novos_cadastros/` como tabelas no Glue. O publicador
  `athena.register` já existe para Parquet. Criar a view
  `base_atual = vigente UNION ALL novos ainda não consolidados`.
- Assim, a base atual fica consultável em tempo real, sem esperar a consolidação.

### Permissões IAM (papel do saneamento-service)

```json
{"Version": "2012-10-17", "Statement": [
  {"Effect": "Allow", "Action": "s3:ListBucket", "Resource": "arn:aws:s3:::<bucket>",
   "Condition": {"StringLike": {"s3:prefix": ["arquivos_originais/*", "arquivos_sanitizados/*", "agent_logs/*"]}}},
  {"Effect": "Allow", "Action": "s3:GetObject", "Resource": "arn:aws:s3:::<bucket>/*"},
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

- Quem aprova um saneamento e se a consolidação de novos cadastros é automática.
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
