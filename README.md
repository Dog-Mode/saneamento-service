# saneamento-service

Agente com LLM e servidor MCP que saneiam a base de cadastro de materiais segundo a **PDM**
(padrão descritivo de materiais).

O agente lê a base e a PDM, que podem estar em disco local, no S3 ou no Athena. Ele encontra os
cadastros do mesmo material e colapsa cada grupo num registro com a descrição padrão. A saída é
uma base sanitizada, com o mapa de códigos e a fila de revisão humana. Cada execução grava, no
disco ou no S3, o log de cada decisão e a auditoria do agente, com horário e hash encadeado.

Na base de exemplo, foram **23.554 → 21.129 materiais**, com 1.803 grupos de duplicatas
colapsados e 59.874 pares enviados para revisão humana, em cerca de 2 minutos.

## Como funciona

```
front (botão Sanitizar) ──► API HTTP ──► agente (Claude ou OpenAI) ──► servidor MCP ──► saneamento
   linha de comando ─────────────────────┘     │                                       │
                                               └── auditoria: cada passo com horário ──┴──► local ou S3
```

1. **API HTTP** ([src/api.py](src/api.py)): o front envia as planilhas e aperta "Sanitizar". A
   API dispara o agente em segundo plano e devolve um id para acompanhar e baixar o resultado.
2. **Agente** ([src/agent/](src/agent/)): recebe um pedido como "saneie a base que está na pasta
   data". O modelo escolhe os arquivos e chama as ferramentas do servidor MCP. Não lê nem altera
   registros.
3. **Servidor MCP** ([src/server.py](src/server.py)) expõe quatro ferramentas:
   `sanear_arquivo`, `verificar_saneamento`, `listar_arquivos` e `listar_tabelas_athena`.
4. **Saneamento** ([src/pipeline/](src/pipeline/)): roda sem LLM, com as regras da PDM.
   - normaliza o texto: abreviações, polegadas, PSI→BAR e erros de digitação;
   - identifica a classe da PDM e extrai os atributos;
   - gera pares candidatos;
   - decide cada par pela **regra 10 da PDM**: dois cadastros são o mesmo item só se têm a mesma
     classe e os mesmos atributos obrigatórios; nas classes de referência, o mesmo fabricante e a
     mesma referência.

O LLM não decide o que é duplicata. Falta de informação manda o par para revisão, nunca para
união.

### Guardrails

**No saneamento:**
- só une pares que a regra diz MESMO e cuja classe foi confirmada por regra, não só pelo modelo
  de reserva;
- ligação completa: A=B e B=C não basta para unir A e C sem conferir A=C;
- limite de 100 cadastros por grupo;
- nunca sobrescreve uma pasta com resultado anterior;
- a base original nunca é alterada.

**No agente:**
- a auditoria é gravada antes de qualquer ação;
- toda chamada exige uma justificativa;
- ferramenta inexistente é recusada;
- todo saneamento é conferido com `verificar_saneamento`;
- limite de 12 passos e de 3 erros seguidos;
- só usa endereços liberados em `SANEAMENTO_PREFIXOS`;
- as chaves de API não chegam ao servidor MCP.

## Instalação

Requer [uv](https://docs.astral.sh/uv/) e Python 3.11.

```bash
uv sync
```

As planilhas não são versionadas: `data/` está no `.gitignore`. Para rodar com a base de exemplo,
copie para `data/` os arquivos `01_base_materiais.xlsx` e `03_padrao_cadastro_PDM.xlsx`.

## Configuração

Crie um `.env` na raiz do projeto. Variáveis já definidas no ambiente têm prioridade.

```bash
CLAUDE_API_KEY=...
SANEAMENTO_PROVEDOR=claude
SANEAMENTO_PREFIXOS=data,runs
SANEAMENTO_PDM=data/03_padrao_cadastro_PDM.xlsx
SANEAMENTO_SAIDA=runs/saida
```

| Variável | Uso |
|---|---|
| `CLAUDE_API_KEY` / `OPENAI_API_KEY` | chave do provedor do agente |
| `SANEAMENTO_PROVEDOR` | `claude` ou `openai` (padrão `openai`) |
| `CLAUDE_MODEL` / `OPENAI_MODEL` | modelo; padrão `claude-sonnet-5-5` / `gpt-5-mini` |
| `SANEAMENTO_PREFIXOS` | pastas e prefixos que o agente pode usar, separados por vírgula (padrão: pasta atual) |
| `SANEAMENTO_PDM` | PDM padrão, quando o pedido não indicar uma |
| `SANEAMENTO_SAIDA` | pasta base de saída; cada sessão grava numa subpasta nova |
| `SANEAMENTO_AUDITORIA` | onde gravar a auditoria do agente (padrão `runs/auditoria`) |
| `SANEAMENTO_BANCO_ATHENA` | banco do Athena onde publicar o resultado (opcional) |
| `AWS_*`, `AWS_ENDPOINT_URL` | credenciais e região pela cadeia padrão da AWS; endpoint para MinIO ou LocalStack |
| `ATHENA_WORKGROUP`, `ATHENA_OUTPUT`, `ATHENA_TIMEOUT` | workgroup (padrão `primary`), local dos resultados e espera máxima das consultas (padrão 600 s) |
| `SANEAMENTO_CORS` | origens do front liberadas na API, separadas por vírgula (padrão `*`; ex.: `http://localhost:5173`) |
| `SANEAMENTO_UPLOADS` | onde a API guarda as planilhas enviadas (padrão `runs/uploads`); precisa estar em `SANEAMENTO_PREFIXOS` |
| `SANEAMENTO_MAX_EXECUCOES` | saneamentos simultâneos na API; os outros esperam na fila (padrão 1) |
| `SANEAMENTO_API_HOST`, `SANEAMENTO_API_PORTA` | endereço da API (padrão `127.0.0.1:8000`) |

Pela API, se `SANEAMENTO_SAIDA` não estiver definida, a saída vai para `runs/saida`.

## Uso

```bash
# agente: o modelo escolhe os arquivos e saneia
uv run saneamento agente "Saneie a base de materiais que está na pasta data"
uv run saneamento agente --provedor claude "Saneie s3://materiais/entrada/base.xlsx"

# saneamento direto, sem LLM
uv run saneamento sanear --entrada data/01_base_materiais.xlsx \
    --pdm data/03_padrao_cadastro_PDM.xlsx --saida runs/saida/manual

# conferir um resultado e a auditoria de uma sessão do agente
uv run saneamento verificar --saida runs/saida/<sessao>
uv run saneamento verificar-sessao runs/auditoria/<sessao>

# listar arquivos ou tabelas e iniciar o servidor MCP (stdio)
uv run saneamento listar s3://materiais/entrada
uv run saneamento mcp

# API HTTP para o front (http://127.0.0.1:8000, documentação em /docs)
uv run saneamento api
```

## Integração com o front

O front fala com a API HTTP. Suba a API a partir da raiz do projeto, porque os caminhos
relativos (`data`, `runs`) valem a partir dali:

```bash
uv run saneamento api --host 0.0.0.0 --porta 8000
```

A documentação interativa, com todos os campos, fica em `http://<host>:8000/docs`.

O saneamento da base completa leva alguns minutos. Por isso, o botão não espera o fim: a API
responde na hora com um `id`, e o front consulta a situação até terminar.

| Rota | Uso |
|---|---|
| `POST /api/arquivos` | envia uma planilha (`multipart`, campo `arquivo`); devolve o `caminho` no servidor |
| `POST /api/saneamentos` | **botão Sanitizar**: inicia o saneamento e devolve o `id` (resposta 202) |
| `GET /api/saneamentos/{id}` | situação (`na_fila`, `executando`, `concluido`, `interrompido`, `erro`), resposta do agente, antes e depois, links dos arquivos |
| `GET /api/saneamentos/{id}/eventos` | passos do agente até agora, com horário, para mostrar o progresso |
| `GET /api/saneamentos/{id}/arquivos/{nome}` | baixa `base_sanitizada.xlsx`, `log_decisoes.jsonl.gz`, `antes_depois.jsonl.gz` ou `manifest.json` |
| `GET /api/saneamentos` | saneamentos iniciados desde que a API subiu |
| `GET /api/saude` | situação da API e se há chave de API para o provedor padrão |

Corpo de `POST /api/saneamentos`. Informe `entrada` (e `pdm`, se não houver `SANEAMENTO_PDM`)
ou um `pedido` em texto:

```json
{"entrada": "runs/uploads/abc/base.xlsx", "pdm": "runs/uploads/def/pdm.xlsx", "provedor": "claude"}
```

- `entrada` e `pdm` aceitam os mesmos endereços da tabela abaixo.
- `"modo": "direto"` saneia sem LLM, útil quando não há chave de API.
- O `id` é o mesmo da sessão do agente. Depois de reiniciar a API, `GET /api/saneamentos/{id}`
  ainda funciona, porque lê a auditoria gravada.

Exemplo do botão em JavaScript:

```js
const API = "http://localhost:8000";

async function enviar(arquivo) {
  const form = new FormData();
  form.append("arquivo", arquivo);
  const r = await fetch(`${API}/api/arquivos`, { method: "POST", body: form });
  return (await r.json()).caminho;
}

async function sanitizar(arquivoBase, arquivoPdm, aoMudar) {
  const entrada = await enviar(arquivoBase);
  const pdm = await enviar(arquivoPdm);
  let r = await fetch(`${API}/api/saneamentos`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ entrada, pdm }),
  });
  let s = await r.json();
  while (["na_fila", "executando"].includes(s.status)) {
    await new Promise((ok) => setTimeout(ok, 3000));
    s = await (await fetch(`${API}/api/saneamentos/${s.id}`)).json();
    aoMudar?.(s);
  }
  return s; // s.resposta, s.saneamentos[0].antes/depois, s.arquivos[i].url (somar a API)
}
```

### Endereços aceitos

| Dado | Local | S3 | Athena |
|---|---|---|---|
| Base | `.xlsx` ou `.csv` | `s3://bucket/chave` | `athena://banco/tabela` |
| PDM | `.xlsx` | `s3://bucket/chave` | `athena://banco` ou `athena://banco/prefixo` |
| Saída e auditoria | pasta | `s3://bucket/prefixo` | não se aplica |

No Athena, a PDM fica numa tabela por aba, com o nome da aba em minúsculas. Com prefixo, o nome
leva o prefixo na frente: `athena://materiais/pdm` lê `pdm_classes`, `pdm_atributos`,
`pdm_grupos_mercadoria`, `pdm_unidades`, `pdm_ncm_referencia`,
`pdm_substantivos_sobressalentes`, `pdm_substantivos_conexoes` e `pdm_regras_gerais`.

### Usar o MCP em outro cliente

Para usar o servidor MCP no Claude Desktop, no Cursor ou em outro cliente, aponte para
`saneamento-mcp`. O servidor não lê o `.env`, então passe os endereços liberados no próprio
cliente:

```json
{
  "mcpServers": {
    "saneamento": {
      "command": "uv",
      "args": ["--directory", "/caminho/para/saneamento-service", "run", "saneamento-mcp"],
      "env": {"SANEAMENTO_PREFIXOS": "/caminho/para/saneamento-service/data,/caminho/para/saida"}
    }
  }
}
```

## Saída

Cada saneamento grava, na pasta de saída:

| Arquivo | Conteúdo |
|---|---|
| `base_sanitizada.xlsx` | abas `RESUMO`, `BASE_SANITIZADA` (descrição padrão da PDM), `MAPA_CODIGOS` (código antigo → código sugerido) e `REVISAO` (pares para revisão humana) |
| `log_decisoes.jsonl.gz` | cada par decidido: horário, decisão, motivo, estado do processamento e hash encadeado |
| `antes_depois.jsonl.gz` | por material: cadastros originais, registro final e as decisões que justificam a união |
| `manifest.json` | origem e hash da base e da PDM, versões das etapas, resumo e hash de cada arquivo |

O código sugerido segue esta prioridade: alvo do vínculo "USAR COD" do ERP, cadastro ATIVO, mais
completo, maior estoque e menor código.

A auditoria do agente fica em `<auditoria>/<sessão>/`:
- `eventos.jsonl`: cada passo, com horário, justificativa, resultado e hash encadeado;
- `sessao.json`: resumo da sessão, com o antes e o depois de cada saneamento.

`verificar` e `verificar-sessao` recalculam os hashes e acusam qualquer alteração.

## Estrutura

```
src/client.py           linha de comando (saneamento ...)
src/api.py              API HTTP para o front
src/server.py           servidor MCP
src/agent/              agente: guardrails e auditoria (agente.py), Claude e OpenAI (modelos.py), prompt
src/pipeline/           saneamento
  pipeline.py           leitura, decisão com guardrails, saída e verificação
  pdm.py                leitura estruturada da PDM
  normalize.py          texto, medidas, referência do fabricante, unidade e NCM
  classify.py           classe da PDM por regras; modelo TF-IDF de reserva para o que sobra
  extract.py            atributos de cada classe, com aplicabilidade (QUANDO_SE_APLICA)
  quality.py            situação de cada atributo e completude do cadastro
  candidates.py         pares candidatos: referência, texto idêntico, TF-IDF e atributos
  reference.py          regra 10 da PDM aplicada a um par
src/storage/            local.py, s3.py e athena.py com a mesma interface
tests/                  testes (S3, Athena e Glue simulados com moto)
```

## Testes

```bash
uv run pytest              # 187 testes, com base e PDM sintéticas (inclui a API)
uv run pytest -m dados     # base real de data/ (cerca de 2 minutos)
uv run pytest -m claude    # agente com o Claude real (usa CLAUDE_API_KEY; tem custo)
uv run pytest -m openai    # agente com a OpenAI real (usa OPENAI_API_KEY; tem custo)
```

## Limites

- O resultado é uma proposta: toda consolidação precisa de aprovação humana, e nada é escrito no
  ERP.
- Duplicatas sem informação suficiente ficam na aba `REVISAO`.
- S3, Athena e Glue só foram testados com o moto (simulado). Credenciais, região, workgroup e
  permissões precisam ser conferidos no ambiente real.

Detalhes dos testes e das execuções estão em [VALIDACAO.md](VALIDACAO.md).

## Integracao autenticada pelo gateway

A API e interna. Configure `INTERNAL_SERVICE_TOKEN` com o mesmo segredo do gateway. Toda rota,
exceto `GET /health`, exige esse token, `X-User-Id` e `X-User-Role: cadastrista`. Sem token configurado,
as rotas internas respondem 503; credenciais invalidas recebem 401/403. CORS fica vazio por padrao.
O gateway verifica o access token Cognito e substitui os headers de identidade. O navegador fala
com o proxy do frontend, configurado por GATEWAY_URL, nunca envia o segredo interno.
As rotas abaixo de `/api` ficam disponiveis no gateway sob `/saneamento/api`.

`docker build -t dogmode-saneamento .` cria o runtime Python 3.11 com dependencias travadas e usuario
10001. O Compose do pai preserva uploads, saidas e auditoria no volume saneamento-data. O modo direto
nao exige chave LLM. As operacoes de saneamento usam o espaco compartilhado dos usuarios User;
este servico nao implementa isolamento entre empresas. A integracao AWS/S3 e o login estao pendentes.


## Recuperacao de execucoes HTTP

A API grava registros versionados em `SANEAMENTO_AUDITORIA/_http/<sessao>.json`, pelo mesmo adapter
local/S3 da auditoria. A reserva inicial e exclusiva e precisa ser persistida antes do202.
Heartbeat a cada30s; outro processo pode consultar uma execucao ativa sem interrompe-la durante
rolling deploy. Sem heartbeat por120s, a consulta informa `interrompido`. O encerramento normal
persiste a interrupcao. Execucoes nao sao retomadas ou reenviadas ao LLM automaticamente.

Status final, historico e links de resultado de ambos os modos sobrevivem ao restart. Uma falha
de persistencia retorna503, sem fingir ausencia ou conclusao; erros de job sao genericos nas
respostas HTTP. A auditoria original do agente permanece privada e conserva seus registros.
Arquivos de execucoes interrompidas podem ser propostas parciais; nao sao publicados como base
mestra. O trabalho de CPU em thread pode continuar durante o desligamento ate o processo terminar.

Nao ha fila distribuida ou replay automatico. O limite de execucoes e por processo; duas tasks
durante rollout podem processar propostas distintas. A listagem retorna o historico completo do
workspace compartilhado; paginacao sera necessaria quando o historico crescer.

Verificacao local:210 testes sem credenciais passaram, incluindo reserva local/S3, corrupcao,
lease ativo/expirado, shutdown, recuperacao dos dois modos, falhas de persistencia e autenticacao.
Reserva condicional, recuperacao e criptografia tambem foram verificadas no S3 real; somente
o registro sintetico e suas versoes foram removidos. Isso nao valida a futura task role ECS.
