# Validação executada

Data: 2026-11-08. Ambiente: Python 3.11.15 (uv), Linux, anthropic 1.17, openai 3.46, mcp 1.30,
boto3 e moto 5, scikit-learn 1.9.1, rapidfuzz 3.14.6, pandas 3.1.1.

## Versão 0.8: projeto independente

Até a versão 0.7, a normalização, a classificação, a extração, os candidatos e a regra 10 vinham
do pacote externo `ml-service` (`../ML-service`). Na 0.8, esses módulos estão em `src/pipeline/`,
sem as partes que dependiam dos arquivos do `ml-service`: snapshot, partições e conjunto de
treino. As versões das bibliotecas são as mesmas que já estavam travadas no `uv.lock`.

- `uv run pytest`: 182 testes passaram. São os 35 de ponta a ponta, 145 trazidos do `ml-service`
  para os módulos copiados e 2 novos para a PDM lida do Athena.
- `uv run pytest -m dados`: passou em 2 min 3 s, com o mesmo resultado da 0.7 (23.554 → 21.129
  materiais e 1.803 grupos), verificação válida e antes/depois coerente.
- `uv run saneamento sanear` na base real, de local para local: 1 min 55 s. O resumo é igual ao
  da 0.7: 269.190 pares decididos (3.202 MESMO, 206.114 DIFERENTE, 59.874 para revisão), 2.425
  códigos absorvidos, nenhuma união bloqueada e 26 materiais sem classe confirmada. O
  `verificar` deu resultado válido.

### API HTTP com o agente real (botão "Sanitizar")

Simulação do front contra `uv run saneamento api`, com `SANEAMENTO_PROVEDOR=claude`,
`SANEAMENTO_PREFIXOS=data,runs` e a `CLAUDE_API_KEY` do `.env`:

1. `GET /api/saude`: chave configurada; `/docs` respondeu.
2. `POST /api/arquivos` com `01_base_materiais.xlsx` e `03_padrao_cadastro_PDM.xlsx`: os dois
   foram gravados em `runs/uploads/`.
3. `POST /api/saneamentos` com a entrada e a PDM enviadas: resposta 202 na hora, com o id
   `20261108T042132Z-a1f332`. O CORS foi liberado para a origem do front.
4. `GET /api/saneamentos/{id}/eventos` mostrou cada passo do agente: `sanear_arquivo`, a
   verificação automática e um `verificar_saneamento` pedido pelo modelo. A sessão terminou em
   2 min 23 s como `concluido`, com a resposta no formato do prompt.
5. `GET /api/saneamentos/{id}/arquivos/base_sanitizada.xlsx`: 6,6 MB.
   - 21.129 linhas na `BASE_SANITIZADA`, com o código sugerido sem repetição;
   - 23.554 códigos no `MAPA_CODIGOS` (todos os originais);
   - 59.874 pares na `REVISAO`.
   `verificar-sessao` da auditoria deu válido, com 9 eventos.

`uv run pytest`: 187 testes passaram, incluindo 5 da API: os dois modos do botão, as validações, o
CORS e a leitura de uma sessão depois de reiniciar a API.

## Testes automatizados (versão 0.7)

`uv run pytest`: 35 testes passaram, com base e PDM sintéticas (6 materiais).

Com os arquivos reais de `data/` (`tests/test_dados.py`, fora da execução padrão):

| Comando | Resultado |
|---|---|
| `uv run pytest -m dados` | passou em 2 min 3 s: 23.554 → 21.129 materiais, 1.803 grupos, verificação válida e antes/depois coerente |
| `uv run pytest -m claude` | passou em 2 min 17 s com `claude-opus-5-5` e a `CLAUDE_API_KEY` do `.env` (detalhes abaixo) |
| `uv run pytest -m openai` | não concluído: a chave do `.env` foi aceita, mas a conta da OpenAI está sem créditos (`429 - You have no credits remaining`) |

### Agente com o Claude real

O pedido foi vago: "Saneie a base de materiais que está na pasta data/". O modelo usou 3 passos,
cerca de 14 mil tokens de entrada e 1,5 mil de saída:

1. Listou a pasta, com a justificativa "o pedido indica só a pasta; preciso identificar qual
   arquivo é a base de materiais a sanear".
2. Chamou `sanear_arquivo` uma única vez com `01_base_materiais.xlsx` e a PDM padrão, numa pasta
   nova da sessão. Deixou de fora `02_pedidos_cadastro.xlsx`. A verificação automática foi válida.
3. Respondeu no formato do prompt:
   - situação;
   - 23.554 → 21.129 materiais, 1.803 grupos e 2.425 códigos absorvidos;
   - 59.874 pares para revisão e 26 sem classe confirmada;
   - a pasta do resultado e a verificação válida;
   - o lembrete de aprovação humana.

A auditoria da sessão tem 9 eventos, e `verificar-sessao` foi válido.

Claude (`tests/test_agente_claude.py`, 5 testes, modelo simulado):
- fluxo completo, com a resposta do modelo, inclusive o raciocínio, devolvida inteira à conversa;
- erro de ferramenta volta como `is_error`;
- resposta cortada no limite de tokens não executa chamadas;
- SDK oficial da Anthropic com a rede trocada por respostas no formato da API;
- leitura da `CLAUDE_API_KEY`.

Armazenamento (`tests/test_storage.py`, 3 testes):
- `local.py`: gravação atômica, leitura, existência e listagem;
- a fachada escolhe local ou S3 pelo endereço;
- URI S3 inválida é recusada.

Agente (`tests/test_agente.py`, 7 testes). O modelo da OpenAI é simulado; o servidor MCP roda de
verdade, como subprocesso, e a auditoria é gravada num S3 simulado (moto).

- Fluxo completo: listar → sanear → verificação automática → resposta. Confere:
  - o prompt (regras e contexto do operador) e a justificativa obrigatória em todas as ferramentas;
  - o resultado verificado devolvido ao modelo;
  - os 9 eventos no S3, com horário, estado e hash encadeado, e o antes e depois do saneamento;
  - o `sessao.json` e o `antes_depois.jsonl.gz` ligado às decisões.
- SDK oficial da OpenAI com a rede trocada por respostas no formato da API: confere o que o agente
  envia (modelo, mensagens, ferramentas, `tool_call_id`) e que ele entende `tool_calls` reais.
- Guardrails:
  - ferramenta inexistente e chamada sem justificativa são recusadas sem executar;
  - o agente para após 3 erros seguidos e no limite de passos;
  - sem destino de auditoria gravável, o modelo nem é chamado;
  - `verificar-sessao` detecta evento alterado.

Saneamento, local e S3 (`tests/test_saneamento.py`, 13 testes):

- Arquivos: leitura, gravação atômica e listagem local; lista de prefixos permitidos (inclui `..`,
  outro bucket e prefixo parecido).
- Saneamento local:
  - par MESMO consolidado (100 + 101), bitola diferente separada e registro incompleto na revisão;
  - descrição no padrão da PDM, mapa de códigos, resumo e manifesto.
- Logs:
  - decisões com horário, estado, sequência contínua e hash;
  - antes e depois por material, ligado à decisão que uniu o grupo.
- Pasta com resultado anterior não é sobrescrita (só com `sobrescrever`).
- Entrada CSV com fórmula: nenhuma célula de fórmula na saída.
- Verificação detecta log alterado.
- Base inválida (coluna faltando, código repetido) é recusada.
- Guardrails: ligação completa e tamanho máximo do grupo.
- S3 simulado: S3 → S3 e S3 → local pela linha de comando.
- Servidor MCP por sessão de cliente, com recusa de prefixo não permitido.

Athena (`tests/test_athena.py`, 7 testes, Athena e Glue simulados):

- Leitura de tabela: o SQL gerado, o cabeçalho removido e a espera até a consulta terminar.
- Publicação: tabelas no Glue com local, colunas e tipos, e Parquet legível.
- Republicação atualiza as tabelas para a nova pasta.
- Recusas: nomes inválidos, saída local com publicação e banco inexistente.
- Consulta com falha mostra o motivo do Athena.
- Linha de comando e servidor MCP.

## Base real (23.554 materiais, PDM com 44 classes)

| Execução | Tempo | Resultado |
|---|---|---|
| Agente (modelo simulado) → MCP stdio → base no S3 simulado em rede → saída e auditoria no S3 | 1 min 17 s | concluído; 23.554 → **21.129** materiais; `verificar_saneamento` e `verificar-sessao` válidos |
| Linha de comando, local → local | 1 min 11 s | mesmo resultado; segunda gravação na mesma pasta recusada |
| MCP stdio, S3 simulado → S3 (versão 0.3) | 2 min 39 s | mesmo resultado |
| MCP stdio, tabela do Athena simulado → S3 + 3 tabelas (versão 0.4) | 2 min 33 s | mesmo resultado |

Na sessão do agente, a auditoria tem 9 eventos (12 KB) e um `sessao.json` de 2 KB. A saída tem:

| Arquivo | Tamanho |
|---|---|
| `base_sanitizada.xlsx` | 6,6 MB |
| `antes_depois.jsonl.gz` | 3,2 MB |
| `log_decisoes.jsonl.gz` | 17 MB |
| `manifest.json` | 1,5 KB |

O `antes_depois` tem 21.129 linhas, 1.803 delas de grupos consolidados, que somam os 23.554
cadastros originais.

Decisões: 269.190 pares; 3.202 MESMO, 206.114 DIFERENTE, 59.874 INSUFICIENTE (revisão);
0 uniões bloqueadas por guardrail; 26 materiais sem classe confirmada.

Reprodutibilidade: sem o horário e o hash, as 269.190 decisões são idênticas às da versão 0.4, e
os 21.129 grupos são idênticos, código a código, aos da versão anterior com agente e SQLite
(commit 2951481). Como cada decisão agora tem horário, o sha256 do log muda a cada execução.

Os tempos variam com a carga da máquina: a mesma execução local levou de 1 a 2,7 minutos.

## Não validado

- **Chamada real à OpenAI:** a chave do `.env` foi aceita, mas a conta está sem créditos. O
  mesmo teste já passou com o Claude real; com créditos, `uv run pytest -m openai` confere o
  provedor da OpenAI.
- **S3, Athena e Glue reais da AWS:** só foram testados no moto, em memória e em rede. Credenciais,
  região, workgroup e permissões precisam ser conferidos no ambiente de produção. Tipos não texto
  na tabela de entrada (ex.: `codigo_material` numérico) não foram testados.
- **Precisão das uniões:** falta medir no teste final congelado e numa auditoria humana de amostra.
