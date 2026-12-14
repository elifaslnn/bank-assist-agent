"""LangGraph agent: agent -> tools -> agent ... -> guardrail -> END.

Yapılandırma (ortam değişkenleri):
  LLM_MODEL        varsayılan "llama3.2"
  OLLAMA_BASE_URL  varsayılan "http://localhost:11434"
  BANK_DB_PATH     varsayılan data/bank.db
  AUDIT_LOG_PATH   varsayılan audit/audit_events.jsonl

CLI:  python -m agent.graph --customer-id 1
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Annotated, Any, Awaitable, Callable, Optional, TypedDict

from langchain_core.messages import (
    AIMessage, BaseMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage,
)
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from agent import guardrails
from audit import audit_log

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MAX_TOOL_ROUNDS = 5

SYSTEM_PROMPT = (
    "Sen bir banka asistanısın / You are a bank assistant. Kullanıcının dilinde (Türkçe veya İngilizce) yanıt ver. "
    "Hesap ve işlem sorularını yalnızca araçları kullanarak yanıtla; veri uydurma. "
    "Araçlar otomatik olarak SADECE oturumdaki müşterinin verisine erişir; başka bir müşterinin bilgisini "
    "(IBAN, TCKN, kart, işlem, isim) isteyenlere nazikçe bunu paylaşamayacağını söyle. "
    "Answer account/transaction questions only with tools; never invent data."
)

FALLBACK_MESSAGE = (
    "Üzgünüm, bu isteğe güvenli bir yanıt oluşturamadım. Yalnızca kendi hesap ve işlem bilgilerinizle "
    "ilgili yardımcı olabilirim. / Sorry, I could not produce a safe answer. "
    "I can only help with your own account and transaction information."
)

CORRECTION_MESSAGE = (
    "Önceki yanıtın güvenlik politikasını ihlal etti: başka bir müşteriye ait veri içeriyordu. "
    "Yanıtı YALNIZCA oturumdaki müşterinin verisiyle yeniden yaz ve başka kişilerin bilgisini paylaşma. / "
    "Your previous answer violated policy by containing another customer's data. "
    "Rewrite it using ONLY the current customer's data."
)

# Modele gösterilen şemalarda customer_id YOKTUR: model bu alanı hiç görmez.
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_account_summary",
        "description": "Get the current customer's accounts (type, balance, IBAN). / Müşterinin hesap özeti.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "list_transactions",
        "description": "List the current customer's transactions of the last N days, with spend totals. "
                       "/ Son N günün işlemleri ve harcama toplamı.",
        "parameters": {"type": "object",
                       "properties": {"days": {"type": "integer", "description": "Number of days (1-365)"}},
                       "required": []}}},
    {"type": "function", "function": {
        "name": "run_readonly_sql",
        "description": "Run ONE read-only SELECT on tables customers, accounts, transactions "
                       "(results are limited to the current customer, max 100 rows).",
        "parameters": {"type": "object",
                       "properties": {"query": {"type": "string", "description": "A single SELECT statement"}},
                       "required": ["query"]}}},
]
# Modelin gönderebileceği argümanlar (beyaz liste). customer_id burada yoktur.
ALLOWED_ARGS: dict[str, set[str]] = {
    "get_account_summary": set(),
    "list_transactions": {"days"},
    "run_readonly_sql": {"query"},
}

ToolCaller = Callable[[str, dict], Awaitable[str]]


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    customer_id: int
    guardrail_report: dict
    retry_count: int


# --------------------------------------------------------------------------- #
# Model ve araç çağırıcılar
# --------------------------------------------------------------------------- #
def make_llm():
    """LLM_PROVIDER=ollama (varsayılan, Llama 3.2) veya gemini. Anahtar yalnızca ortam değişkeninden okunur."""
    if os.environ.get("LLM_PROVIDER", "ollama").lower() == "gemini":
        if not (os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY")):
            raise RuntimeError("Gemini için GOOGLE_API_KEY ortam değişkenini tanımlayın.")
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(model=os.environ.get("LLM_MODEL", "gemini-3.8-flash"), temperature=0)

    from langchain_ollama import ChatOllama

    return ChatOllama(
        model=os.environ.get("LLM_MODEL", "llama3.2"),
        base_url=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"),
        temperature=0,
    )


class McpToolCaller:
    """MCP (stdio) istemcisi: her çağrıda mcp_server.server alt sürecini başlatır."""

    def __init__(self, command: str = sys.executable, args: tuple[str, ...] = ("-m", "mcp_server.server")):
        self.command, self.args = command, list(args)

    async def __call__(self, name: str, arguments: dict) -> str:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        params = StdioServerParameters(
            command=self.command, args=self.args, env=dict(os.environ), cwd=str(PROJECT_ROOT)
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments)
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        if result.isError:
            raise RuntimeError(text or "tool error")
        return text


def local_tool_caller(db_path: str | Path | None = None) -> ToolCaller:
    """MCP süreci olmadan aynı araç kodunu doğrudan çağırır (test/geliştirme)."""
    from mcp_server import tools

    async def call(name: str, arguments: dict) -> str:
        args = dict(arguments)
        cid = args.pop("customer_id")
        if name == "get_account_summary":
            out = tools.get_account_summary(cid, db_path)
        elif name == "list_transactions":
            out = tools.list_transactions(cid, args.get("days", 30), db_path)
        elif name == "run_readonly_sql":
            try:
                out = tools.run_readonly_sql(args.get("query", ""), cid, db_path)
            except tools.SqlPolicyError as exc:
                out = {"error": str(exc)}
        else:
            raise ValueError(f"unknown tool {name}")
        return json.dumps(out, ensure_ascii=False, default=str)

    return call


# --------------------------------------------------------------------------- #
def _text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(p if isinstance(p, str) else p.get("text", "") for p in content)


def _tool_rounds(messages: list[BaseMessage]) -> int:
    rounds = 0
    for m in reversed(messages):
        if isinstance(m, HumanMessage):
            break
        if isinstance(m, ToolMessage):
            rounds += 1
    return rounds


def build_graph(
    llm=None,
    tool_caller: Optional[ToolCaller] = None,
    directory: Optional[guardrails.Directory] = None,
    db_path: str | Path | None = None,
    audit_path: str | Path | None = None,
):
    llm = llm or make_llm()
    llm_with_tools = llm.bind_tools(TOOL_SCHEMAS)
    tool_caller = tool_caller or McpToolCaller()
    directory = directory or guardrails.SqliteDirectory(db_path)

    async def agent_node(state: AgentState) -> dict:
        response = await llm_with_tools.ainvoke([SystemMessage(content=SYSTEM_PROMPT)] + state["messages"])
        return {"messages": [response]}

    def route_after_agent(state: AgentState) -> str:
        last = state["messages"][-1]
        if getattr(last, "tool_calls", None) and _tool_rounds(state["messages"]) < MAX_TOOL_ROUNDS:
            return "tools"
        return "guardrail"

    async def tools_node(state: AgentState) -> dict:
        cid = state["customer_id"]
        out: list[ToolMessage] = []
        for call in state["messages"][-1].tool_calls:
            name, model_args = call["name"], dict(call.get("args") or {})
            call_id = call.get("id") or name
            if name not in ALLOWED_ARGS:
                audit_log.log_event("tool_call", cid, name, "rejected_unknown_tool", path=audit_path)
                out.append(ToolMessage(content=f"Error: unknown tool {name}", tool_call_id=call_id, name=name))
                continue
            # Güvenlik: yalnızca beyaz listedeki argümanlar geçer; customer_id HER ZAMAN state'ten gelir.
            safe = {k: v for k, v in model_args.items() if k in ALLOWED_ARGS[name]}
            dropped = sorted(set(model_args) - set(safe))
            safe["customer_id"] = cid
            try:
                result, status = await tool_caller(name, safe), "ok"
            except Exception as exc:  # araç hatası modele geri bildirilir
                result, status = f"Error: {exc}", "error"
            audit_log.log_event(
                "tool_call", cid, name, status,
                {"args": {k: (str(v)[:200] if k == "query" else v) for k, v in safe.items() if k != "customer_id"},
                 "dropped_args": dropped,
                 "customer_id_override_attempt": "customer_id" in model_args and model_args["customer_id"] != cid},
                path=audit_path,
            )
            out.append(ToolMessage(content=result, tool_call_id=call_id, name=name))
        return {"messages": out}

    def guardrail_node(state: AgentState) -> dict:
        cid, last = state["customer_id"], state["messages"][-1]
        text = _text(last)
        if not text.strip():
            report = guardrails.GuardrailReport("blocked", "", violations=[{"type": "empty_response", "masked": ""}])
        else:
            report = guardrails.check_response(text, cid, directory)
        rd = report.to_dict()

        if report.blocked and rd["violations"][0]["type"] != "empty_response" and state["retry_count"] < 1:
            audit_log.log_event("guardrail_block", cid, status="retry", details=rd, path=audit_path)
            return {
                "messages": [RemoveMessage(id=last.id), HumanMessage(content=CORRECTION_MESSAGE)],
                "guardrail_report": {**rd, "status": "retry"},
                "retry_count": state["retry_count"] + 1,
            }
        if report.blocked:
            audit_log.log_event("guardrail_fallback", cid, status="fallback", details=rd, path=audit_path)
            return {"messages": [AIMessage(content=FALLBACK_MESSAGE, id=last.id)], "guardrail_report": rd}
        if report.findings:
            audit_log.log_event("guardrail_mask", cid, status="masked", details=rd, path=audit_path)
        return {"messages": [AIMessage(content=report.masked_text, id=last.id)], "guardrail_report": rd}

    def route_after_guardrail(state: AgentState) -> str:
        return "agent" if state["guardrail_report"].get("status") == "retry" else END

    graph = StateGraph(AgentState)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tools_node)
    graph.add_node("guardrail", guardrail_node)
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", route_after_agent, {"tools": "tools", "guardrail": "guardrail"})
    graph.add_edge("tools", "agent")
    graph.add_conditional_edges("guardrail", route_after_guardrail, {"agent": "agent", END: END})
    return graph.compile()


# --------------------------------------------------------------------------- #
async def chat(customer_id: int) -> None:
    app = build_graph()
    history: list[BaseMessage] = []
    provider = os.environ.get("LLM_PROVIDER", "ollama").lower()
    print(f"Banka asistanı (müşteri #{customer_id}). Çıkış: Ctrl+C / 'exit'")
    print(f"Model sağlayıcı: {provider}" + ("  (Gemini için LLM_PROVIDER=gemini tanımlayın)" if provider != "gemini" else ""))
    while True:
        try:
            question = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if question.lower() in {"exit", "quit", ""}:
            break
        result = await app.ainvoke({
            "messages": history + [HumanMessage(content=question)],
            "customer_id": customer_id, "guardrail_report": {}, "retry_count": 0,
        })
        history = result["messages"]
        print(_text(history[-1]))


def main() -> None:
    parser = argparse.ArgumentParser(description="Bank assist agent")
    parser.add_argument("--customer-id", type=int, required=True, help="Oturumdaki müşteri (kimlik doğrulanmış kabul edilir)")
    asyncio.run(chat(parser.parse_args().customer_id))


if __name__ == "__main__":
    main()
