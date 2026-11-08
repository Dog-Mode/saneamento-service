# saneamento-service

Saneia a base de cadastro de materiais segundo a **PDM**. O serviço encontra cadastros do mesmo
material, colapsa cada grupo num único registro com a descrição padrão e gera o mapa de códigos e
a fila de revisão humana. Cada decisão fica registrada com horário e hash.

Na base de `data/`, foram **23.554 → 21.129 materiais**, com 1.803 grupos de duplicatas
colapsados e 59.874 pares enviados para revisão. O resultado está em `base_sanitizada.xlsx`.

## Como decide

Similaridade de texto só encontra pares candidatos. Quem decide é a **regra 10 da PDM**: dois
cadastros são o mesmo material só com a mesma classe e todos os atributos obrigatórios iguais.
Falta de informação manda o par para revisão, nunca para união. O LLM não decide nada; ele só
escolhe os arquivos, dispara o saneamento e relata o resultado.

## Rodar

Requer [uv](https://docs.astral.sh/uv/) e o `ML-service` em `../ML-service`.

```bash
uv sync

# sem LLM
uv run saneamento sanear --entrada data/01_base_materiais.xlsx \
    --pdm data/03_padrao_cadastro_PDM.xlsx --saida runs/saida/hoje

# com o agente: Claude (CLAUDE_API_KEY) ou OpenAI (OPENAI_API_KEY), chaves no .env
uv run saneamento agente --provedor claude "Saneie a base de materiais que está na pasta data"
```

Entrada e saída aceitam caminho local, `s3://bucket/chave` ou `athena://banco/tabela`.
Configuração no `.env`:

| Variável | Uso |
|---|---|
| `CLAUDE_API_KEY` / `OPENAI_API_KEY` | chave do provedor do agente |
| `SANEAMENTO_PROVEDOR` | `claude` ou `openai` (padrão `openai`; ou `--provedor`) |
| `CLAUDE_MODEL` / `OPENAI_MODEL` | modelo; padrão `claude-opus-5-5` / `gpt-5-mini` |
| `SANEAMENTO_PREFIXOS` | pastas e prefixos que o agente pode usar, ex.: `data,runs` |
| `SANEAMENTO_PDM` | PDM padrão |
| `SANEAMENTO_SAIDA` | pasta base de saída; cada sessão grava numa subpasta nova |
| `SANEAMENTO_AUDITORIA` | onde gravar a auditoria do agente (padrão `runs/auditoria`) |

Outros comandos: `verificar --saida <pasta>`, `verificar-sessao <pasta>`, `listar <pasta>` e
`mcp` (servidor MCP para clientes como Claude Desktop ou Cursor).

## Saída

| Arquivo | Conteúdo |
|---|---|
| `base_sanitizada.xlsx` | `RESUMO`, `BASE_SANITIZADA`, `MAPA_CODIGOS` (código antigo → código sugerido) e `REVISAO` |
| `antes_depois.jsonl.gz` | por material: cadastros originais, registro final e decisões que justificam a união |
| `log_decisoes.jsonl.gz` | cada par decidido, com horário, motivo e hash encadeado |
| `manifest.json` | hashes de entrada, PDM e arquivos; `verificar` confere tudo |

A auditoria do agente fica em `<auditoria>/<sessão>/eventos.jsonl`: cada passo, com horário,
justificativa, resultado e o antes e depois de cada saneamento.

## Estrutura

```
src/agent/      agente (cliente MCP + guardrails), prompt e modelos.py (Claude e OpenAI)
src/pipeline/   saneamento: ml-service + regra 10 da PDM + guardrails
src/storage/    local.py, s3.py e athena.py com a mesma interface
src/server.py   servidor MCP          src/client.py   linha de comando
tests/          uv run pytest  |  -m dados (base real)  |  -m claude / -m openai (agente real)
```

## Limites

- O resultado é uma proposta: toda consolidação precisa de aprovação humana, e nada é escrito
  no ERP.
- A busca de candidatos acha 96,8% dos pares conhecidos; duplicatas sem evidência suficiente
  ficam na revisão.
- O agente foi validado com o Claude real na base de `data/`. Com a OpenAI, ainda não rodou com
  um modelo real, porque a conta está sem créditos.

Detalhes dos testes e das execuções estão em [VALIDACAO.md](VALIDACAO.md).
