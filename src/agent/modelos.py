"""Provedores de modelo do agente: OpenAI (Chat Completions) e Claude (Messages API da Anthropic).

Cada provedor guarda a conversa no formato da sua API e oferece a mesma interface:
- `responder()` chama o modelo e devolve o texto e as chamadas de ferramenta pedidas;
- `devolver(resultados)` entrega os resultados das ferramentas para a proxima resposta.
O agente (guardrails e auditoria) nao conhece o formato de nenhuma API.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

PADRAO = {"openai": "gpt-5-mini", "claude": "claude-sonnet-5-5"}
VARIAVEL_MODELO = {"openai": "OPENAI_MODEL", "claude": "CLAUDE_MODEL"}
# chaves de API nunca sao repassadas ao servidor MCP
CHAVES = ("OPENAI_API_KEY", "CLAUDE_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
JUSTIFICATIVA = {"type": "string",
                 "description": "Uma frase: por que esta chamada e necessaria agora. "
                                "Vai para o log de auditoria."}


@dataclass
class Chamada:
    id: str
    nome: str
    argumentos: str  # JSON, como o modelo enviou


@dataclass
class Resposta:
    texto: str
    chamadas: list[Chamada] = field(default_factory=list)
    motivo_fim: str | None = None
    tokens_entrada: int = 0
    tokens_saida: int = 0
    cortada: bool = False  # parou no limite de tokens: as chamadas podem estar incompletas


def nome_modelo(provedor: str, modelo: str | None = None) -> str:
    if provedor not in PADRAO:
        raise ValueError(f"Provedor desconhecido: {provedor!r}; use openai ou claude")
    return modelo or os.environ.get(VARIAVEL_MODELO[provedor]) or PADRAO[provedor]


def schema_com_justificativa(tool) -> dict:
    """Schema de entrada da ferramenta MCP com `justificativa` obrigatoria."""
    schema = json.loads(json.dumps(tool.inputSchema or {}))
    schema["type"] = "object"
    schema.setdefault("properties", {})["justificativa"] = JUSTIFICATIVA
    schema["required"] = [*schema.get("required", []), "justificativa"]
    return schema


class OpenAIModelo:
    """Chat Completions da OpenAI; chave em OPENAI_API_KEY."""

    def __init__(self, sistema: str, pedido: str, tools, modelo: str, cliente=None):
        if cliente is None:
            from openai import OpenAI

            cliente = OpenAI()
        self.cliente, self.modelo = cliente, modelo
        self.mensagens: list[dict] = [{"role": "system", "content": sistema},
                                      {"role": "user", "content": pedido}]
        self.ferramentas = [{"type": "function", "function": {
            "name": t.name, "description": (t.description or "").strip(),
            "parameters": schema_com_justificativa(t)}} for t in tools]

    def responder(self) -> Resposta:
        resp = self.cliente.chat.completions.create(model=self.modelo, messages=self.mensagens,
                                                    tools=self.ferramentas)
        escolha = resp.choices[0]
        msg = escolha.message
        chamadas = [Chamada(c.id, c.function.name, c.function.arguments)
                    for c in (msg.tool_calls or [])]
        if chamadas:
            self.mensagens.append({"role": "assistant", "content": msg.content, "tool_calls": [
                {"id": c.id, "type": "function",
                 "function": {"name": c.nome, "arguments": c.argumentos}} for c in chamadas]})
        uso = getattr(resp, "usage", None)
        return Resposta(texto=msg.content or getattr(msg, "refusal", None) or "",
                        chamadas=chamadas, motivo_fim=escolha.finish_reason,
                        tokens_entrada=(uso.prompt_tokens or 0) if uso else 0,
                        tokens_saida=(uso.completion_tokens or 0) if uso else 0,
                        cortada=escolha.finish_reason == "length")

    def devolver(self, resultados: list[tuple[Chamada, str, bool]]) -> None:
        for chamada, texto, _erro in resultados:
            self.mensagens.append({"role": "tool", "tool_call_id": chamada.id, "content": texto})


class ClaudeModelo:
    """Messages API da Anthropic; chave em CLAUDE_API_KEY (ou ANTHROPIC_API_KEY, padrao do SDK)."""

    MAX_TOKENS = 16000

    def __init__(self, sistema: str, pedido: str, tools, modelo: str, cliente=None):
        if cliente is None:
            import anthropic

            cliente = anthropic.Anthropic(api_key=os.environ.get("CLAUDE_API_KEY") or None)
        self.cliente, self.modelo, self.sistema = cliente, modelo, sistema
        self.mensagens: list[dict] = [{"role": "user", "content": pedido}]
        self.ferramentas = [{"name": t.name, "description": (t.description or "").strip(),
                             "input_schema": schema_com_justificativa(t)} for t in tools]

    def responder(self) -> Resposta:
        resp = self.cliente.messages.create(
            model=self.modelo, max_tokens=self.MAX_TOKENS, system=self.sistema,
            messages=self.mensagens, tools=self.ferramentas,
            cache_control={"type": "ephemeral"})  # prompt e ferramentas reaproveitados na sessao
        # a resposta volta inteira para a conversa, inclusive os blocos de raciocinio
        self.mensagens.append({"role": "assistant", "content": resp.content})
        chamadas = [Chamada(b.id, b.name, json.dumps(b.input, ensure_ascii=False))
                    for b in resp.content if b.type == "tool_use"]
        texto = "\n".join(b.text for b in resp.content if b.type == "text")
        if resp.stop_reason == "refusal" and not texto:
            texto = "O modelo recusou o pedido."
        u = resp.usage
        entrada = ((u.input_tokens or 0) + (getattr(u, "cache_read_input_tokens", 0) or 0)
                   + (getattr(u, "cache_creation_input_tokens", 0) or 0))
        return Resposta(texto=texto, chamadas=chamadas, motivo_fim=resp.stop_reason,
                        tokens_entrada=entrada, tokens_saida=u.output_tokens or 0,
                        cortada=resp.stop_reason == "max_tokens")

    def devolver(self, resultados: list[tuple[Chamada, str, bool]]) -> None:
        self.mensagens.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": chamada.id, "content": texto,
             "is_error": erro} for chamada, texto, erro in resultados]})


PROVEDORES = {"openai": OpenAIModelo, "claude": ClaudeModelo}


def criar(provedor: str, sistema: str, pedido: str, tools, modelo: str, cliente=None):
    return PROVEDORES[provedor](sistema, pedido, tools, modelo, cliente)
