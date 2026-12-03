"""Servidor MCP para Tricount: consulta y creación de movimientos."""

from __future__ import annotations

import functools
import importlib.metadata
import json
import os
import sys
from datetime import date, datetime, time, timezone
from decimal import Decimal

import httpx
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from tricount_client import Entry, Tricount, TricountClient, fmt, split_amount

TYPE_LABELS = {"NORMAL": "gasto", "INCOME": "ingreso", "BALANCE": "reembolso"}
CATEGORIES = {"TRAVEL", "ENTERTAINMENT", "GROCERIES", "HEALTHCARE", "INSURANCE", "RENT_AND_UTILITIES",
              "FOOD_AND_DRINK", "SHOPPING", "TRANSPORT", "OTHER", "UNCATEGORIZED"}
CONFIRM_NOTE = ("PREVIEW: nothing was saved. Show this summary to the user. If, and only if, the "
                "user agrees, call the tool again with confirm=true.")
ACTING_AS_DOC = ("acting_as: the tricount member that is the user, confirmed after "
                 "connect_tricount.")

# Guía de uso. Se entrega a cualquier cliente MCP (Claude, ChatGPT, etc.) al conectarse; las reglas
# críticas además se validan en código (acting_as obligatorio y confirm=true para escribir).
INSTRUCTIONS = """\
Server to read and change tricounts (shared expenses). Do this flow:

1. Tricount: if the user does not give a tricount link (https://tricount.com/tXXXX), ask for it.
   Do not invent a key and do not use a key from an earlier conversation.
2. Connect: call connect_tricount with that link. Show the members and ASK the user which member
   is the user. Do not use the account name, the email or an earlier conversation to decide.
   Wait for the answer. Similar names exist, and a wrong member puts expenses on another person.
3. Identity: use that member as acting_as in each write. "I", "me" and "my" = acting_as.
   If the user changes the tricount, do steps 2 and 3 again.
4. Write (create_expense, create_income, create_reimbursement, delete_entry): first call the tool
   without confirm. Show the preview (amount, payer, split, date). If the user agrees, call the
   tool again with confirm=true. One confirmation applies to one movement only.
5. Ambiguous name: if a name does not match, or it matches more than one member, ask the user.
   Do not guess.
6. Delete: find the movement with list_expenses. Ask the user which movement to delete. Then
   delete it.

Notes: amounts use the tricount currency (CLP has no decimals). In the balances, a positive value
means that the member must receive money, and a negative value means that the member must pay.
"""

try:
    VERSION = importlib.metadata.version("tricount-mcp")
except importlib.metadata.PackageNotFoundError:  # ejecutado desde el código fuente sin instalar
    VERSION = "dev"

server = MCPServer("tricount", version=VERSION, instructions=INSTRUCTIONS)
_register = server.tool


def _tool():
    """Como server.tool(), pero los errores esperados (datos inválidos, respuestas de la API de
    Tricount) llegan al modelo con su mensaje; si no, el SDK solo muestra "Error executing tool"."""

    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except (ValueError, RuntimeError, httpx.HTTPError) as exc:
                raise ToolError(str(exc)) from exc

        return _register()(wrapper)

    return decorator
client = TricountClient()


def _audit(action: str, t: Tricount, acting_as: str, **details) -> None:
    """Registro interno de escrituras. Va a stderr como JSON: Cloud Run lo lleva a Cloud Logging."""
    record = {
        "severity": "NOTICE",
        "message": f"{acting_as} {action} en '{t.title}'",
        "audit": {"action": action, "acting_as": acting_as, "tricount": t.title, "tricount_key": t.key,
                  "time": datetime.now(timezone.utc).isoformat(), **details},
    }
    print(json.dumps(record, ensure_ascii=False, default=str), file=sys.stderr, flush=True)


def _resolve(tricount: str | None) -> str:
    tricount = tricount or os.environ.get("TRICOUNT_DEFAULT")
    if not tricount:
        raise ValueError("The link or key of the tricount is missing.")
    return tricount


def _match(name: str, members: list[str]) -> str:
    """Busca un miembro sin distinguir mayúsculas; acepta prefijos únicos."""
    low = name.strip().lower()
    exact = [m for m in members if m.lower() == low]
    if exact:
        return exact[0]
    partial = [m for m in members if m.lower().startswith(low) or low in m.lower()]
    if len(partial) == 1:
        return partial[0]
    raise ValueError(f"Member '{name}' not found or ambiguous. Members: {', '.join(members)}")


def _entry_dict(e: Entry) -> dict:
    # Internamente un ingreso queda con signo negativo (es lo contrario de un gasto);
    # al mostrarlo se presenta en positivo, como en la app.
    sign = -1 if e.type == "INCOME" else 1
    return {
        "id": e.id,
        "fecha": e.date.date().isoformat(),
        "descripcion": e.description,
        "tipo": TYPE_LABELS.get(e.type, e.type),
        "categoria": e.category,
        "pagado_por": e.paid_by,
        "monto": str(sign * e.amount),
        "moneda": e.currency,
        "reparto": {a.member: str(sign * a.amount) for a in e.allocations},
    }


@_tool()
def connect_tricount(tricount: str) -> dict:
    """First step with a tricount: check the link and return the title and the members.
    Then ask the user which member is the user. Use that name as acting_as in the write tools.

    Args:
        tricount: link (https://tricount.com/tXXXX) or key of the tricount.
    """
    t = client.get_tricount(tricount, fresh=True)
    return {
        "titulo": t.title,
        "key": t.key,
        "moneda": t.currency,
        "miembros": t.members,
        "cantidad_movimientos": len(t.entries),
        "siguiente_paso": ("Show the members and ask the user which member is the user. Do not guess. "
                           "Wait for the answer before you create or delete movements."),
    }


@_tool()
def get_tricount_summary(tricount: str | None = None) -> dict:
    """Summary of a tricount: title, currency, members, total expense, the balance of each
    member and the suggested transfers to clear the debts.

    Args:
        tricount: link (https://tricount.com/tXXXX) or key of the tricount.
    """
    t = client.get_tricount(_resolve(tricount))
    expenses = [e for e in t.entries if e.type == "NORMAL"]
    incomes = [e for e in t.entries if e.type == "INCOME"]
    total = sum((e.amount_registry for e in expenses), Decimal(0))
    total_in = -sum((e.amount_registry for e in incomes), Decimal(0))
    return {
        "titulo": t.title,
        "descripcion": t.description,
        "moneda": t.currency,
        "miembros": t.members,
        "cantidad_gastos": len(expenses),
        "cantidad_ingresos": len(incomes),
        "cantidad_reembolsos": sum(1 for e in t.entries if e.type == "BALANCE"),
        "gasto_total": str(total),
        "ingreso_total": str(total_in),
        "primer_movimiento": t.entries[0].date.date().isoformat() if t.entries else None,
        "ultimo_movimiento": t.entries[-1].date.date().isoformat() if t.entries else None,
        "balances": {m: str(v) for m, v in t.balances().items()},
        "como_saldar": t.settlement(),
    }


@_tool()
def list_expenses(
    tricount: str | None = None,
    paid_by: str | None = None,
    involving: str | None = None,
    search: str | None = None,
    date_from: date | None = None,
    date_to: date | None = None,
    include_reimbursements: bool = True,
    limit: int = 100,
) -> dict:
    """List the movements of a tricount, newest first. The filters are optional.

    Args:
        tricount: link or key of the tricount.
        paid_by: only the movements that this member paid.
        involving: only the movements that include this member in the split.
        search: text to find in the description or the category.
        date_from: first date (YYYY-MM-DD), included.
        date_to: last date (YYYY-MM-DD), included.
        include_reimbursements: include the reimbursements between members.
        limit: maximum number of results.
    """
    t = client.get_tricount(_resolve(tricount))
    entries = list(reversed(t.entries))
    if paid_by:
        who = _match(paid_by, t.members)
        entries = [e for e in entries if e.paid_by == who]
    if involving:
        who = _match(involving, t.members)
        entries = [e for e in entries if any(a.member == who for a in e.allocations)]
    if search:
        s = search.lower()
        entries = [e for e in entries if s in e.description.lower() or s in e.category.lower()]
    if date_from:
        entries = [e for e in entries if e.date.date() >= date_from]
    if date_to:
        entries = [e for e in entries if e.date.date() <= date_to]
    if not include_reimbursements:
        entries = [e for e in entries if e.type != "BALANCE"]
    total = sum((e.amount_registry for e in entries if e.type == "NORMAL"), Decimal(0))
    total_in = -sum((e.amount_registry for e in entries if e.type == "INCOME"), Decimal(0))
    return {
        "titulo": t.title,
        "moneda": t.currency,
        "coincidencias": len(entries),
        "total_gastos_filtrados": str(total),
        "total_ingresos_filtrados": str(total_in),
        "movimientos": [_entry_dict(e) for e in entries[:limit]],
    }


@_tool()
def get_member_detail(member: str, tricount: str | None = None) -> dict:
    """Detail of one member: amount paid, the share of that member, income received, balance,
    who must pay whom, and the expenses by category.

    Args:
        member: name of the member (a part of the name is sufficient).
        tricount: link or key of the tricount.
    """
    t = client.get_tricount(_resolve(tricount))
    who = _match(member, t.members)
    expenses = [e for e in t.entries if e.type == "NORMAL"]
    incomes = [e for e in t.entries if e.type == "INCOME"]
    paid = sum((e.amount_registry for e in expenses if e.paid_by == who), Decimal(0))
    received = -sum((e.amount_registry for e in incomes if e.paid_by == who), Decimal(0))

    def my_part(entries: list[Entry]) -> tuple[Decimal, dict[str, Decimal]]:
        total, by_cat = Decimal(0), {}
        for e in entries:
            ratio = e.amount_registry / e.amount if e.amount else Decimal(1)
            for a in e.allocations:
                if a.member == who:
                    part = a.amount * ratio
                    total += part
                    by_cat[e.category] = by_cat.get(e.category, Decimal(0)) + part
        return total, by_cat

    share, by_category = my_part(expenses)
    income_share = -my_part(incomes)[0]
    reimb_sent = sum((e.amount_registry for e in t.entries if e.type == "BALANCE" and e.paid_by == who), Decimal(0))
    q = Decimal("0.01")
    return {
        "miembro": who,
        "moneda": t.currency,
        "total_pagado": str(paid.quantize(q)),
        "total_que_le_corresponde": str(share.quantize(q)),
        "ingresos_recibidos": str(received.quantize(q)),
        "ingresos_que_le_corresponden": str(income_share.quantize(q)),
        "reembolsos_enviados": str(reimb_sent.quantize(q)),
        "balance": str(t.balances()[who]),
        "transferencias_pendientes": [s for s in t.settlement() if who in (s["from"], s["to"])],
        "gasto_por_categoria": {k: str(v.quantize(q)) for k, v in sorted(by_category.items(), key=lambda x: -x[1])},
    }


def _entry_date(d: date | None) -> str:
    when = datetime.now() if d is None or d == date.today() else datetime.combine(d, time(12, 0))
    return when.strftime("%Y-%m-%d %H:%M:%S.%f")


def _category_fields(category: str | None) -> dict:
    if not category:
        return {}
    if category.upper() in CATEGORIES:
        return {"category": category.upper()}
    return {"category": "OTHER", "category_custom": category}


def _allocation(uuid_: str, value: Decimal, currency: str, ratio: Decimal | None = None) -> dict:
    alloc = {"membership_uuid": uuid_, "amount": {"value": fmt(value, currency), "currency": currency}}
    if ratio is not None:
        alloc |= {"type": "RATIO", "share_ratio": int(ratio) if ratio == int(ratio) else float(ratio)}
    else:
        alloc["type"] = "AMOUNT"
    return alloc


def _with_acting_as_doc(fn):
    """Las docstrings llevan {acting_as} como marcador para no repetir el texto en cada herramienta."""
    fn.__doc__ = fn.__doc__.replace("{acting_as}", ACTING_AS_DOC)
    return fn


def _save_or_preview(t: Tricount, payload: dict, preview: dict, confirm: bool, acting_as: str, action: str) -> dict:
    if not confirm:
        return {"guardado": False, "nota": CONFIRM_NOTE, "solicitado_por": acting_as, **preview}
    entry_id = client.create_entry(t, payload)
    _audit(action, t, acting_as, entry_id=entry_id, **preview)
    return {"guardado": True, "id": entry_id, "solicitado_por": acting_as, **preview}


@_tool()
@_with_acting_as_doc
def create_expense(
    acting_as: str,
    description: str,
    amount: float,
    paid_by: str,
    tricount: str | None = None,
    split_among: list[str] | None = None,
    exact_amounts: dict[str, float] | None = None,
    ratios: dict[str, float] | None = None,
    category: str | None = None,
    expense_date: date | None = None,
    confirm: bool = False,
) -> dict:
    """Create an expense in a tricount. Without confirm=true, the tool returns only a preview.

    Set the split with ONE of these options. With no option, the tool splits the amount in equal
    parts between all members:
      - split_among: member list, in equal parts.
      - exact_amounts: exact amount for each member; the sum must be equal to `amount`.
      - ratios: ratio of each member (for example {"Ana": 2, "Juan": 1}).

    Args:
        {acting_as}
        description: what the user bought.
        amount: total amount (positive), in the tricount currency.
        paid_by: member that paid ("I" = acting_as).
        tricount: link or key of the tricount.
        category: FOOD_AND_DRINK, GROCERIES, TRANSPORT, TRAVEL, ENTERTAINMENT, SHOPPING,
            RENT_AND_UTILITIES, HEALTHCARE, INSURANCE, OTHER; or free text (custom category).
        expense_date: date of the expense (YYYY-MM-DD); default today.
        confirm: true to save the movement.
    """
    if sum(x is not None for x in (split_among, exact_amounts, ratios)) > 1:
        raise ValueError("Use only one of split_among, exact_amounts or ratios.")
    t = client.get_tricount(_resolve(tricount), fresh=confirm)
    me = _match(acting_as, t.members)
    cur = t.currency
    total = Decimal(str(amount))
    if total <= 0:
        raise ValueError("The amount must be positive.")
    payer = _match(paid_by, t.members)

    ratio_by_member: dict[str, Decimal] = {}
    if exact_amounts:
        shares = {_match(n, t.members): Decimal(str(v)) for n, v in exact_amounts.items()}
        if sum(shares.values()) != total:
            raise ValueError(f"The exact amounts add up to {sum(shares.values())}, not {total}.")
    else:
        if ratios:
            ratio_by_member = {_match(n, t.members): Decimal(str(v)) for n, v in ratios.items()}
        else:
            names = [_match(n, t.members) for n in split_among] if split_among else list(t.members)
            ratio_by_member = {n: Decimal(1) for n in dict.fromkeys(names)}
        names = list(ratio_by_member)
        shares = dict(zip(names, split_amount(total, [ratio_by_member[n] for n in names], cur)))

    payload = {
        "description": description,
        "amount": {"value": fmt(-total, cur), "currency": cur},
        "membership_uuid_owner": t.member_uuids[payer],
        "allocations": [
            _allocation(t.member_uuids[n], -v, cur, ratio_by_member.get(n) if ratios else None)
            for n, v in shares.items()
        ],
        "type_transaction": "NORMAL",
        "date": _entry_date(expense_date),
        **_category_fields(category),
    }
    preview = {
        "tricount": t.title,
        "descripcion": description,
        "monto": fmt(total, cur),
        "moneda": cur,
        "pagado_por": payer,
        "reparto": {n: fmt(v, cur) for n, v in shares.items()},
        "fecha": payload["date"][:10],
        "categoria": category or "UNCATEGORIZED",
    }
    return _save_or_preview(t, payload, preview, confirm, me, "create_expense")


@_tool()
@_with_acting_as_doc
def create_income(
    acting_as: str,
    description: str,
    amount: float,
    received_by: str,
    tricount: str | None = None,
    split_among: list[str] | None = None,
    category: str | None = None,
    income_date: date | None = None,
    confirm: bool = False,
) -> dict:
    """Create an income (money received, for example a benefit) in a tricount. Without confirm=true,
    the tool returns only a preview.

    Args:
        {acting_as}
        description: source of the income.
        amount: total amount received (positive), in the tricount currency.
        received_by: member that received the money ("I" = acting_as).
        tricount: link or key of the tricount.
        split_among: members that the income belongs to, in equal parts; default all members.
        category: same as in create_expense.
        income_date: date of the income (YYYY-MM-DD); default today.
        confirm: true to save the movement.
    """
    t = client.get_tricount(_resolve(tricount), fresh=confirm)
    me = _match(acting_as, t.members)
    cur = t.currency
    total = Decimal(str(amount))
    if total <= 0:
        raise ValueError("The amount must be positive.")
    receiver = _match(received_by, t.members)
    names = [_match(n, t.members) for n in split_among] if split_among else list(t.members)
    names = list(dict.fromkeys(names))
    shares = dict(zip(names, split_amount(total, [Decimal(1)] * len(names), cur)))
    # Los gastos se guardan con montos negativos; los ingresos, con montos positivos
    # (es lo que devuelve la API para los ingresos creados con la app oficial).
    payload = {
        "description": description,
        "amount": {"value": fmt(total, cur), "currency": cur},
        "membership_uuid_owner": t.member_uuids[receiver],
        "allocations": [_allocation(t.member_uuids[n], v, cur) for n, v in shares.items()],
        "type_transaction": "INCOME",
        "date": _entry_date(income_date),
        **_category_fields(category),
    }
    preview = {
        "tricount": t.title,
        "descripcion": description,
        "monto": fmt(total, cur),
        "moneda": cur,
        "recibido_por": receiver,
        "reparto": {n: fmt(v, cur) for n, v in shares.items()},
        "fecha": payload["date"][:10],
        "categoria": category or "UNCATEGORIZED",
    }
    return _save_or_preview(t, payload, preview, confirm, me, "create_income")


@_tool()
@_with_acting_as_doc
def create_reimbursement(
    acting_as: str,
    from_member: str,
    to_member: str,
    amount: float,
    tricount: str | None = None,
    description: str = "Reembolso",
    reimbursement_date: date | None = None,
    confirm: bool = False,
) -> dict:
    """Record a reimbursement (transfer) from one member to another member. Without confirm=true,
    the tool returns only a preview.

    Args:
        {acting_as}
        from_member: member that pays the debt.
        to_member: member that receives the money.
        amount: amount transferred (positive).
        tricount: link or key of the tricount.
        description: text of the movement.
        reimbursement_date: date (YYYY-MM-DD); default today.
        confirm: true to save the movement.
    """
    t = client.get_tricount(_resolve(tricount), fresh=confirm)
    me = _match(acting_as, t.members)
    cur = t.currency
    total = Decimal(str(amount))
    if total <= 0:
        raise ValueError("The amount must be positive.")
    payer, receiver = _match(from_member, t.members), _match(to_member, t.members)
    if payer == receiver:
        raise ValueError("The member that pays and the member that receives must be different.")
    # La app oficial guarda los reembolsos con monto negativo, igual que los gastos
    # (el API.md de elrandar/tricount-api dice positivo, pero así quedan invertidos).
    payload = {
        "description": description,
        "amount": {"value": fmt(-total, cur), "currency": cur},
        "membership_uuid_owner": t.member_uuids[payer],
        "allocations": [
            _allocation(t.member_uuids[receiver], -total, cur),
            _allocation(t.member_uuids[payer], Decimal(0), cur),
        ],
        "type_transaction": "BALANCE",
        "date": _entry_date(reimbursement_date),
    }
    preview = {
        "tricount": t.title,
        "de": payer,
        "para": receiver,
        "monto": fmt(total, cur),
        "moneda": cur,
        "fecha": payload["date"][:10],
        "balance_actual": {payer: str(t.balances()[payer]), receiver: str(t.balances()[receiver])},
    }
    return _save_or_preview(t, payload, preview, confirm, me, "create_reimbursement")


@_tool()
@_with_acting_as_doc
def delete_entry(acting_as: str, entry_id: int, tricount: str | None = None, confirm: bool = False) -> dict:
    """Delete a movement (expense, income or reimbursement) with its id. Without confirm=true, the
    tool shows only the movement to delete. Get the id with list_expenses.

    Args:
        {acting_as}
        entry_id: id of the movement.
        tricount: link or key of the tricount.
        confirm: true to delete the movement.
    """
    t = client.get_tricount(_resolve(tricount), fresh=True)
    me = _match(acting_as, t.members)
    entry = next((e for e in t.entries if e.id == entry_id), None)
    if entry is None:
        raise ValueError(f"Movement {entry_id} does not exist in '{t.title}'.")
    preview = {"tricount": t.title, "movimiento": _entry_dict(entry)}
    if not confirm:
        return {"borrado": False, "nota": CONFIRM_NOTE, "solicitado_por": me, **preview}
    client.delete_entry(t, entry_id)
    _audit("delete_entry", t, me, entry_id=entry_id, movimiento=preview["movimiento"])
    return {"borrado": True, "solicitado_por": me, **preview}


def main() -> None:
    port = os.environ.get("PORT")
    if port:  # Cloud Run (o cualquier despliegue HTTP): streamable HTTP sin estado
        server.run("streamable-http", host="0.0.0.0", port=int(port), stateless_http=True, json_response=True)
    else:  # uso local: stdio
        server.run()


if __name__ == "__main__":
    main()
