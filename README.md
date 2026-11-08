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
pedido em texto ──► agente (Claude ou OpenAI) ──► servidor MCP ──► saneamento ──► arquivos de saída
                         │                                                   │
                         └──── auditoria: cada passo com horário ────────────┴──► local ou S3
```

1. **Agente** ([src/agent/](src/agent/)): recebe um pedido como "saneie a base que está na pasta
   data". O modelo escolhe os arquivos e chama as ferramentas do servidor MCP. Não lê nem altera
   registros.
2. **Servidor MCP** ([src/server.py](src/server.py)) expõe quatro ferramentas:
   `sanear_arquivo`, `verificar_saneamento`, `listar_arquivos` e `listar_tabelas_athena`.
3. **Saneamento** ([src/pipeline/](src/pipeline/)): roda sem LLM, com as regras da PDM.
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
| `CLAUDE_MODEL` / `OPENAI_MODEL` | modelo; padrão `claude-opus-5-5` / `gpt-5-mini` |
| `SANEAMENTO_PREFIXOS` | pastas e prefixos que o agente pode usar, separados por vírgula (padrão: pasta atual) |
| `SANEAMENTO_PDM` | PDM padrão, quando o pedido não indicar uma |
| `SANEAMENTO_SAIDA` | pasta base de saída; cada sessão grava numa subpasta nova |
| `SANEAMENTO_AUDITORIA` | onde gravar a auditoria do agente (padrão `runs/auditoria`) |
| `SANEAMENTO_BANCO_ATHENA` | banco do Athena onde publicar o resultado (opcional) |
| `AWS_*`, `AWS_ENDPOINT_URL` | credenciais e região pela cadeia padrão da AWS; endpoint para MinIO ou LocalStack |
| `ATHENA_WORKGROUP`, `ATHENA_OUTPUT`, `ATHENA_TIMEOUT` | workgroup (padrão `primary`), local dos resultados e espera máxima das consultas (padrão 600 s) |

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
uv run pytest              # 182 testes, com base e PDM sintéticas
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
