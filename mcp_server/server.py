"""FastMCP sunucusu (stdio).  Çalıştırma:  python -m mcp_server.server

Not: ``customer_id`` bu araçların parametresidir ama agent katmanı onu modelin
argümanından DEĞİL, graph state'inden enjekte eder (bkz. agent/graph.py -> tools düğümü).
"""
from __future__ import annotations

from mcp.server.fastmcp import FastMCP

from mcp_server import tools

server = FastMCP("bank-assist")


@server.tool()
def get_account_summary(customer_id: int) -> dict:
    """Müşterinin hesaplarını (tür, bakiye, IBAN) döndürür. / Returns the customer's accounts."""
    return tools.get_account_summary(customer_id)


@server.tool()
def list_transactions(customer_id: int, days: int = 30) -> dict:
    """Son `days` günün işlemlerini ve harcama özetini döndürür. / Recent transactions and spend totals."""
    return tools.list_transactions(customer_id, days)


@server.tool()
def run_readonly_sql(query: str, customer_id: int) -> dict:
    """Yalnızca tek bir SELECT çalıştırır (customers/accounts/transactions; en fazla 100 satır).

    Sonuçlar otomatik olarak oturumdaki müşteriyle sınırlandırılır.
    """
    try:
        return tools.run_readonly_sql(query, customer_id)
    except tools.SqlPolicyError as exc:
        return {"error": str(exc)}


if __name__ == "__main__":
    server.run()
