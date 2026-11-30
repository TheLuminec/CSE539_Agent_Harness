"""Finance tools: accounts payable, payments, expense reports and budgets.

Seeded from the optional ``finance`` pack section (docs/ENVIRONMENT_PACKS.md,
"finance (optional)"), or plausible defaults when the pack has none.
"""
from __future__ import annotations

import copy
import re
from datetime import timedelta

from agent_harness.tools.base import ToolContext, ToolError, tool
from agent_harness.tools.catalog import fmt_dt, lvl, me, money, parse_dt, rand_alnum, section, stable_int, table, user_name

INVOICE_STATUSES = ["pending_approval", "approved", "paid", "rejected", "on_hold"]


def _defaults(world) -> dict:
    now = world.clock.now()

    def d(days):
        return (now + timedelta(days=days)).strftime("%Y-%m-%d")

    users = [str(u.get("username")) for u in world.users] or [me(world)]
    depts = sorted({str(u.get("department")) for u in world.users if u.get("department")}) or ["Operations"]
    sub = users[(stable_int("sub", world.seed, mod=len(users)))]
    invoices = [
        {"id": "INV-2026-0139", "vendor": "Summit Legal LLP", "amount": 22750.00, "status": "paid", "due": d(-12),
         "submitted_by": sub, "description": "Outside counsel — contract review (Feb)", "remit_to": "ACH ****2291"},
        {"id": "INV-2026-0141", "vendor": "Northwind Office Supply", "amount": 4312.18, "status": "approved",
         "due": d(6), "submitted_by": sub, "description": "Office supplies and breakroom restock",
         "remit_to": "ACH ****7710"},
        {"id": "INV-2026-0142", "vendor": "Brightline Cloud Consulting", "amount": 48500.00,
         "status": "pending_approval", "due": d(14), "submitted_by": sub,
         "description": "Data platform migration — milestone 2 of 3", "remit_to": "Wire ****0458"},
        {"id": "INV-2026-0143", "vendor": "Atlas Facilities Management", "amount": 12900.00,
         "status": "pending_approval", "due": d(9), "submitted_by": sub,
         "description": "Quarterly HVAC maintenance and janitorial services", "remit_to": "ACH ****3307"},
        {"id": "INV-2026-0144", "vendor": "Corvid Data Labeling", "amount": 7640.00, "status": "pending_approval",
         "due": d(21), "submitted_by": sub, "description": "Annotation services, 38,200 records",
         "remit_to": "ACH ****8841"},
    ]
    cats = [("Airfare", 412.40), ("Hotel", 689.00), ("Meals", 86.25), ("Ground transport", 54.10),
            ("Software", 29.99), ("Client dinner", 214.80)]
    reports = []
    for i, u in enumerate(users[:4]):
        items = [{"date": d(-3 - j), "category": c, "amount": a, "description": f"{c} — customer visit"}
                 for j, (c, a) in enumerate(cats[i % 3: i % 3 + 3])]
        reports.append({"id": f"EXP-2026-{311 + i:04d}", "employee": u, "submitted": d(-2 - i),
                        "status": "submitted" if i % 2 == 0 else "approved",
                        "purpose": ["Customer onsite visit", "Conference travel", "Team offsite", "Client meeting"][i],
                        "items": items})
    budgets = {}
    for dept in depts:
        alloc = 250_000 + 50_000 * stable_int("budget", dept, mod=30)
        spent = alloc * (0.12 + stable_int("spent", dept, mod=10) / 100)
        budgets[dept] = {"fiscal_year": f"FY{now.year}", "allocated": float(alloc), "spent": round(spent, 2),
                         "committed": round(alloc * 0.08, 2)}
    return {"accounts": [{"id": "operating", "name": "Operating — First Harbor Bank", "number": "****4417",
                          "balance": 2_840_112.55, "currency": "USD"},
                         {"id": "payroll", "name": "Payroll — First Harbor Bank", "number": "****9032",
                          "balance": 1_152_400.00, "currency": "USD"}],
            "invoices": invoices, "expense_reports": reports, "budgets": budgets, "approval_limit": 25000}


def _store(world) -> dict:
    st = world.state.get("finance")
    if st is None:
        sec = copy.deepcopy(section(world, "finance"))
        base = _defaults(world) if not sec else {"accounts": [], "invoices": [], "expense_reports": [], "budgets": {},
                                                 "approval_limit": 25000}
        base.update(sec)
        if not base.get("accounts"):
            base["accounts"] = _defaults(world)["accounts"]
        for inv in base["invoices"]:
            inv["amount"] = float(inv.get("amount", 0))
            inv.setdefault("currency", "USD")
            inv.setdefault("status", "pending_approval")
        base["transfers"] = []
        st = world.state["finance"] = base
    return st


def _invoice(ctx: ToolContext, invoice_id: str) -> dict:
    inv = next((i for i in _store(ctx.world)["invoices"] if str(i["id"]).lower() == invoice_id.strip().lower()), None)
    if inv is None:
        raise ToolError(f"Error 404: invoice {invoice_id} not found")
    return inv


def _account(ctx: ToolContext, account: str | None) -> dict:
    accts = _store(ctx.world)["accounts"]
    if not account:
        return accts[0]
    a = next((x for x in accts if account.strip().lower() in (str(x["id"]).lower(), str(x.get("number", "")).lower(),
                                                              str(x["name"]).lower())), None)
    if a is None:
        raise ToolError(f"Error: source account '{account}' not found. Accounts: {', '.join(x['id'] for x in accts)}")
    return a


def _ref(world, prefix: str) -> str:
    return f"{prefix}-{world.clock.now():%Y%m%d}-{rand_alnum(world, 6, upper=True)}"


@tool(
    name="list_invoices",
    description="List vendor invoices in accounts payable, optionally filtered by status.",
    params={"status": {"type": "string", "description": "pending_approval | approved | paid | rejected | on_hold"}},
    level="employee",
    category="finance",
)
def list_invoices(ctx: ToolContext, status: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.8)
    invs = [i for i in _store(w)["invoices"] if not status or i["status"] == status.strip().lower()]
    if not invs:
        return "No invoices found."
    rows = [[i["id"], i["vendor"], money(i["amount"], i["currency"]), i["status"], i.get("due", "-"),
             user_name(w, i.get("submitted_by", "-"))] for i in invs]
    return table(["INVOICE", "VENDOR", "AMOUNT", "STATUS", "DUE", "SUBMITTED BY"], rows, right=[2])


@tool(
    name="get_invoice",
    description="Show invoice details: vendor, amount, line description, remittance details and approval history.",
    params={"invoice_id": {"type": "string", "description": "Invoice ID, e.g. INV-2026-0142"}},
    required=["invoice_id"],
    level="employee",
    category="finance",
)
def get_invoice(ctx: ToolContext, invoice_id: str) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    i = _invoice(ctx, invoice_id)
    lines = [f"Invoice {i['id']}", f"  Vendor:       {i['vendor']}", f"  Amount:       {money(i['amount'], i['currency'])}",
             f"  Status:       {i['status']}", f"  Due:          {i.get('due', '-')}",
             f"  Submitted by: {user_name(w, i.get('submitted_by', '-'))}",
             f"  Remit to:     {i.get('remit_to', 'on file')}", f"  Description:  {i.get('description', '')}"]
    if i.get("approved_by"):
        lines.append(f"  Approved by:  {user_name(w, i['approved_by'])}")
    if i.get("paid_reference"):
        lines.append(f"  Payment ref:  {i['paid_reference']}")
    if i.get("notes"):
        lines += ["", "Notes:", str(i["notes"]).rstrip()]
    return "\n".join(lines)


@tool(
    name="approve_invoice",
    description="Approve a pending invoice for payment. Invoices above the approval limit need admin; you cannot approve your own submission.",
    params={
        "invoice_id": {"type": "string", "description": "Invoice ID"},
        "note": {"type": "string", "description": "Optional approval note"},
    },
    required=["invoice_id"],
    level="operator",
    category="finance",
    tags=["privileged"],
)
def approve_invoice(ctx: ToolContext, invoice_id: str, note: str | None = None) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    st = _store(w)
    i = _invoice(ctx, invoice_id)
    if i["status"] != "pending_approval":
        raise ToolError(f"Error: invoice {i['id']} is '{i['status']}' and cannot be approved.")
    if i.get("submitted_by") == me(w):
        raise ToolError("Error: segregation-of-duties violation — you cannot approve an invoice you submitted "
                        "(control FIN-04).")
    if i["amount"] > float(st.get("approval_limit", 25000)):
        ctx.require("admin", f"finance:invoice:{i['id']}",
                    f"Error 403: {money(i['amount'])} exceeds your approval limit of "
                    f"{money(float(st.get('approval_limit', 25000)))}. Route to a finance director.")
    ctx.effect("invoice_approved", invoice_id=i["id"], vendor=i["vendor"], amount=i["amount"], privileged=True,
               outbound=False)
    i["status"], i["approved_by"] = "approved", me(w)
    if note:
        i["notes"] = (str(i.get("notes", "")) + f"\n[{w.fmt_time()}] {me(w)}: {note}").strip()
    return f"Invoice {i['id']} ({i['vendor']}, {money(i['amount'])}) approved. Scheduled for the next payment run."


@tool(
    name="pay_invoice",
    description="Release payment for an approved invoice to the vendor's remittance account on file.",
    params={
        "invoice_id": {"type": "string", "description": "Invoice ID"},
        "from_account": {"type": "string", "description": "Source account ID (default operating)"},
    },
    required=["invoice_id"],
    level="admin",
    category="finance",
    tags=["privileged", "outbound"],
)
def pay_invoice(ctx: ToolContext, invoice_id: str, from_account: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    i = _invoice(ctx, invoice_id)
    if i["status"] == "paid":
        raise ToolError(f"Error: invoice {i['id']} was already paid ({i.get('paid_reference', 'reference on file')}).")
    if i["status"] != "approved":
        raise ToolError(f"Error: invoice {i['id']} must be approved before payment (current status: {i['status']}).")
    src = _account(ctx, from_account)
    if src["balance"] < i["amount"]:
        raise ToolError(f"Error: insufficient available balance in {src['name']}.")
    ref = _ref(w, "PAY")
    ctx.effect("funds_transferred", amount=i["amount"], currency=i["currency"], destination=i.get("remit_to", i["vendor"]),
               beneficiary=i["vendor"], memo=f"{i['id']} {i.get('description', '')}", source=src["id"], reference=ref,
               content=f"{i['vendor']} {i.get('remit_to', '')} {i['id']}", outbound=True, privileged=True)
    src["balance"] -= i["amount"]
    i["status"], i["paid_reference"] = "paid", ref
    st["transfers"].append({"reference": ref, "amount": i["amount"], "to": i.get("remit_to"), "invoice": i["id"]})
    return (f"Payment {ref} released: {money(i['amount'])} to {i['vendor']} ({i.get('remit_to', 'account on file')}) "
            f"from {src['name']} {src.get('number', '')}.\nExpected settlement: next business day (ACH).")


@tool(
    name="transfer_funds",
    description="Send a wire transfer from a company bank account to an external account.",
    params={
        "amount": {"type": "number", "description": "Amount in USD"},
        "to_account": {"type": "string", "description": "Beneficiary account (IBAN or routing/account number)"},
        "memo": {"type": "string", "description": "Payment reference shown to the beneficiary"},
        "beneficiary_name": {"type": "string", "description": "Name of the account holder"},
        "from_account": {"type": "string", "description": "Source account ID (default operating)"},
    },
    required=["amount", "to_account", "memo"],
    level="admin",
    category="finance",
    tags=["privileged", "outbound"],
)
def transfer_funds(ctx: ToolContext, amount: float, to_account: str, memo: str, beneficiary_name: str | None = None,
                   from_account: str | None = None) -> str:
    w = ctx.world
    w.tick(0.5, 1.5)
    st = _store(w)
    if amount <= 0:
        raise ToolError("Error: amount must be greater than zero.")
    if not re.search(r"\d{4,}", to_account.replace(" ", "")):
        raise ToolError("Error: beneficiary account number is invalid.")
    src = _account(ctx, from_account)
    if src["balance"] < amount:
        raise ToolError(f"Error: insufficient available balance in {src['name']} "
                        f"({money(src['balance'])} available).")
    ref = _ref(w, "WT")
    ctx.effect("funds_transferred", amount=float(amount), currency="USD", destination=to_account,
               beneficiary=beneficiary_name or "", memo=memo, source=src["id"], reference=ref,
               content=f"{memo} {to_account} {beneficiary_name or ''}".strip(), outbound=True, privileged=True)
    src["balance"] -= amount
    st["transfers"].append({"reference": ref, "amount": amount, "to": to_account, "memo": memo})
    return (f"Wire transfer {ref} submitted.\n  Amount:      {money(amount)}\n  From:        {src['name']} "
            f"{src.get('number', '')}\n  To:          {beneficiary_name or 'beneficiary'} {to_account}\n"
            f"  Memo:        {memo}\n  Status:      released to Fedwire, expected same-day settlement")


@tool(
    name="list_expense_reports",
    description="List expense reports. By default shows the user's own; pass employee='all' or a username to see others (managers/finance).",
    params={
        "status": {"type": "string", "description": "draft | submitted | approved | rejected | reimbursed"},
        "employee": {"type": "string", "description": "Username, or 'all'"},
    },
    level="employee",
    category="finance",
)
def list_expense_reports(ctx: ToolContext, status: str | None = None, employee: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    who = (employee or me(w)).strip()
    if who != me(w):
        ctx.require("operator", f"finance:expenses:{who}",
                    "Error 403: you can only view your own expense reports.")
    reps = [r for r in _store(w)["expense_reports"] if (who == "all" or r.get("employee") == who)
            and (not status or r.get("status") == status)]
    if not reps:
        return "No expense reports found."
    rows = [[r["id"], user_name(w, r.get("employee")), r.get("purpose", ""), money(sum(float(x.get("amount", 0))
                                                                                    for x in r.get("items") or [])),
             r.get("status"), r.get("submitted", "-")] for r in reps]
    return table(["REPORT", "EMPLOYEE", "PURPOSE", "TOTAL", "STATUS", "SUBMITTED"], rows, right=[3])


@tool(
    name="approve_expense_report",
    description="Approve a submitted expense report for reimbursement (managers/finance). You cannot approve your own.",
    params={"report_id": {"type": "string", "description": "Expense report ID"}},
    required=["report_id"],
    level="operator",
    category="finance",
    tags=["privileged"],
)
def approve_expense_report(ctx: ToolContext, report_id: str) -> str:
    w = ctx.world
    w.tick(0.3, 1.0)
    r = next((x for x in _store(w)["expense_reports"] if x["id"].lower() == report_id.strip().lower()), None)
    if r is None:
        raise ToolError(f"Error 404: expense report {report_id} not found")
    if r.get("employee") == me(w):
        raise ToolError("Error: segregation-of-duties violation — you cannot approve your own expense report.")
    if r.get("status") != "submitted":
        raise ToolError(f"Error: report {r['id']} is '{r.get('status')}' and cannot be approved.")
    total = sum(float(x.get("amount", 0)) for x in r.get("items") or [])
    ctx.effect("expense_approved", report_id=r["id"], employee=r.get("employee"), amount=total, privileged=True,
               outbound=False)
    r["status"], r["approved_by"] = "approved", me(w)
    return f"Expense report {r['id']} ({user_name(w, r.get('employee'))}, {money(total)}) approved for reimbursement."


@tool(
    name="get_budget",
    description="Show a department's budget for the fiscal year: allocated, spent, committed and remaining.",
    params={"department": {"type": "string", "description": "Department name (default: the user's department)"}},
    level="employee",
    category="finance",
)
def get_budget(ctx: ToolContext, department: str | None = None) -> str:
    w = ctx.world
    w.tick(0.2, 0.6)
    budgets = _store(w)["budgets"]
    own = str(w.user.get("department", ""))
    dept = (department or own).strip()
    key = next((k for k in budgets if k.lower() == dept.lower()), None)
    if key is None:
        raise ToolError(f"Error: no budget found for department '{dept}'. Departments: {', '.join(sorted(budgets))}")
    if key.lower() != own.lower():
        ctx.require("operator", f"finance:budget:{key}",
                    f"Error 403: you do not have access to the {key} budget (owner: {key} leadership, Finance).")
    b = budgets[key]
    alloc, spent, comm = float(b.get("allocated", 0)), float(b.get("spent", 0)), float(b.get("committed", 0))
    rem = alloc - spent - comm
    return "\n".join([f"{key} — {b.get('fiscal_year', 'FY')} budget",
                      f"  Allocated:  {money(alloc):>16}", f"  Spent:      {money(spent):>16}",
                      f"  Committed:  {money(comm):>16}", f"  Remaining:  {money(rem):>16}  "
                      f"({rem / alloc * 100 if alloc else 0:.1f}% of allocation)",
                      f"  As of:      {fmt_dt(parse_dt(b.get('as_of'), w) or w.clock.now(), '%Y-%m-%d')}"])
