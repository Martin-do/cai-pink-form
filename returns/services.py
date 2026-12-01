"""Business logic: calculations, carry-forward, and the return lifecycle."""
from collections import OrderedDict
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from directory.models import Assignment

from .models import (
    AuditLog,
    ExpenseEntry,
    IncomeEntry,
    LevyPayment,
    LineItem,
    ParishLogEntry,
    PortalNotification,
    QuarterlyReturn,
    ReportingPeriod,
)

ZERO = Decimal("0.00")
CENT = Decimal("0.01")

# Income lines that belong to exactly one location column on the sheet (C.C. Central, Tithes: Outstation, ...)
_CENTRAL_ONLY = {"I02", "I04", "I06", "I08", "I10", "I11"}
_OUTSTATION_ONLY = {"I03", "I05", "I07", "I09", "I12"}
_OTHER_ONLY = {"I13"}


def line_location_scope(code):
    """'central' / 'outstation' / 'other' for single-location lines, else 'all'."""
    if code in _CENTRAL_ONLY:
        return "central"
    if code in _OUTSTATION_ONLY:
        return "outstation"
    if code in _OTHER_ONLY:
        return "other"
    return "all"


class ReturnLocked(Exception):
    pass


def to_decimal(value):
    if value in (None, ""):
        return ZERO
    try:
        d = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"'{value}' is not a valid amount")
    if d < 0:
        raise ValueError("Amounts cannot be negative")
    return d.quantize(Decimal("0.01"))


def log(ret, actor, action, detail=""):
    AuditLog.objects.create(ret=ret, actor=actor, action=action, detail=detail)


# --------------------------------------------------------------------------
# Calculations
# --------------------------------------------------------------------------
def build_sheet(ret):
    """Full pink-sheet breakdown for display/export.

    Returns dict with grouped income/expense rows, monthly totals and summary.
    """
    income_lines = list(LineItem.objects.filter(kind=LineItem.KIND_INCOME, active=True))
    expense_lines = list(LineItem.objects.filter(kind=LineItem.KIND_EXPENSE, active=True))
    inc = {(e.line_id, e.month): e for e in ret.income_entries.all()}
    exp = {(e.line_id, e.month): e for e in ret.expense_entries.all()}

    # Include inactive lines that still carry data (historic returns stay complete)
    used_inactive = LineItem.objects.filter(active=False, pk__in=[k[0] for k in list(inc) + list(exp)])
    for li in used_inactive:
        (income_lines if li.kind == LineItem.KIND_INCOME else expense_lines).append(li)

    income_groups = OrderedDict()
    month_income = [ZERO, ZERO, ZERO]
    col_totals = {"central": ZERO, "outstation": ZERO, "other": ZERO}
    levyable = ZERO
    for li in income_lines:
        months = []
        q = {"central": ZERO, "outstation": ZERO, "other": ZERO}
        notes = []
        for m in (1, 2, 3):
            e = inc.get((li.id, m))
            c = e.central if e else ZERO
            o = e.outstation if e else ZERO
            x = e.other if e else ZERO
            months.append({"central": c, "outstation": o, "other": x, "total": c + o + x,
                           "note": e.note if e else ""})
            q["central"] += c
            q["outstation"] += o
            q["other"] += x
            month_income[m - 1] += c + o + x
            if e and e.note:
                notes.append(e.note)
        total = q["central"] + q["outstation"] + q["other"]
        for k in col_totals:
            col_totals[k] += q[k]
        if li.is_levyable:
            levyable += total
        location_scope = line_location_scope(li.code)
        income_groups.setdefault(li.group, []).append(
            {"line": li, "months": months, "quarter": q, "total": total, "notes": notes, "location_scope": location_scope}
        )

    expense_groups = OrderedDict()
    month_expense = [ZERO, ZERO, ZERO]
    for li in expense_lines:
        months = []
        notes = []
        for m in (1, 2, 3):
            e = exp.get((li.id, m))
            a = e.amount if e else ZERO
            months.append({"amount": a, "note": e.note if e else ""})
            month_expense[m - 1] += a
            if e and e.note:
                notes.append(e.note)
        expense_groups.setdefault(li.group, []).append(
            {"line": li, "months": months, "total": sum(x["amount"] for x in months), "notes": notes}
        )

    total_income = sum(month_income)
    total_expenditure = sum(month_expense)
    rate = ret.period.levy_rate
    summary = {
        "opening_balance": ret.opening_balance,
        "total_income": total_income,
        "funds_available": ret.opening_balance + total_income,
        "total_expenditure": total_expenditure,
        "closing_balance": ret.opening_balance + total_income - total_expenditure,
        "surplus": total_income - total_expenditure,
        "levyable_income": levyable,
        "levy_rate": rate,
        "levy_due": (levyable * rate).quantize(CENT, rounding=ROUND_HALF_UP),
        "income_columns": col_totals,
    }
    return {
        "income_groups": income_groups,
        "expense_groups": expense_groups,
        "month_income": month_income,
        "month_expense": month_expense,
        "month_net": [i - e for i, e in zip(month_income, month_expense)],
        "summary": summary,
    }


def refresh_totals(ret, sheet=None):
    s = (sheet or build_sheet(ret))["summary"]
    ret.total_income = s["total_income"]
    ret.total_expenditure = s["total_expenditure"]
    ret.closing_balance = s["closing_balance"]
    ret.levyable_income = s["levyable_income"]
    ret.levy_rate = s["levy_rate"]
    ret.levy_due = s["levy_due"]
    ret.save(update_fields=[
        "total_income", "total_expenditure", "closing_balance",
        "levyable_income", "levy_rate", "levy_due", "updated_at",
    ])


# --------------------------------------------------------------------------
# Carry-forward
# --------------------------------------------------------------------------
def previous_return(ret):
    prev_period = ret.period.previous()
    if not prev_period:
        return None
    return QuarterlyReturn.objects.filter(parish=ret.parish, period=prev_period).first()


def apply_carry_forward(ret):
    """Opening balance = previous quarter's closing balance, if that was filed."""
    prev = previous_return(ret)
    if prev and prev.is_filed:
        ret.opening_balance = prev.closing_balance
        ret.opening_balance_carried = True
    else:
        ret.opening_balance_carried = False
    return ret


def get_or_start_return(parish, period, user):
    ret, created = QuarterlyReturn.objects.get_or_create(
        parish=parish, period=period, defaults={"created_by": user}
    )
    if created:
        apply_carry_forward(ret)
        ret.save()
        log(ret, user, "created", "Draft return started")
    elif ret.is_editable:
        before = (ret.opening_balance, ret.opening_balance_carried)
        apply_carry_forward(ret)
        if (ret.opening_balance, ret.opening_balance_carried) != before:
            ret.save(update_fields=["opening_balance", "opening_balance_carried", "updated_at"])
    return ret


# --------------------------------------------------------------------------
# Saving entries
# --------------------------------------------------------------------------
@transaction.atomic
def save_entries(ret, data, user):
    """Save a draft from POST-like data. Raises ReturnLocked / ValueError.

    Field names:
      inc-<line>-<m>-c / -o / -x / -n   (central, outstation, other, note)
      exp-<line>-<m>-a / -n             (amount, note)
      opening_balance, prepared_by, remarks
    """
    ret = QuarterlyReturn.objects.select_for_update().get(pk=ret.pk)
    if not ret.is_editable:
        raise ReturnLocked("This return has been submitted and can no longer be edited.")

    errors = []
    lines = {li.id: li for li in LineItem.objects.filter(active=True)}

    def amount(name):
        try:
            return to_decimal(data.get(name))
        except ValueError as exc:
            errors.append(f"{name}: {exc}")
            return ZERO

    if not ret.opening_balance_carried and "opening_balance" in data:
        raw = (data.get("opening_balance") or "0").replace(",", "").strip()
        try:
            ret.opening_balance = Decimal(raw or "0").quantize(Decimal("0.01"))
        except InvalidOperation:
            errors.append("Opening balance is not a valid amount")
    ret.prepared_by = (data.get("prepared_by") or "")[:150]
    ret.remarks = data.get("remarks") or ""

    inc_existing = {(e.line_id, e.month): e for e in ret.income_entries.all()}
    exp_existing = {(e.line_id, e.month): e for e in ret.expense_entries.all()}
    for line_id, li in lines.items():
        for m in (1, 2, 3):
            if li.kind == LineItem.KIND_INCOME:
                p = f"inc-{line_id}-{m}"
                if f"{p}-c" not in data and f"{p}-o" not in data and f"{p}-x" not in data:
                    continue
                c, o, x = amount(f"{p}-c"), amount(f"{p}-o"), amount(f"{p}-x")
                note = (data.get(f"{p}-n") or "")[:255]
                e = inc_existing.get((line_id, m))
                if c == o == x == ZERO and not note:
                    if e:
                        e.delete()
                    continue
                e = e or IncomeEntry(ret=ret, line=li, month=m)
                e.central, e.outstation, e.other, e.note = c, o, x, note
                e.save()
            else:
                p = f"exp-{line_id}-{m}"
                if f"{p}-a" not in data:
                    continue
                a = amount(f"{p}-a")
                note = (data.get(f"{p}-n") or "")[:255]
                e = exp_existing.get((line_id, m))
                if a == ZERO and not note:
                    if e:
                        e.delete()
                    continue
                e = e or ExpenseEntry(ret=ret, line=li, month=m)
                e.amount, e.note = a, note
                e.save()

    if errors:
        transaction.set_rollback(True)
        raise ValueError("; ".join(errors[:10]))

    ret.save()
    refresh_totals(ret)
    return ret


# --------------------------------------------------------------------------
# Lifecycle
# --------------------------------------------------------------------------
@transaction.atomic
def submit_return(ret, user):
    ret = QuarterlyReturn.objects.select_for_update().get(pk=ret.pk)
    if not ret.is_editable:
        raise ReturnLocked("This return has already been submitted.")
    if not ret.period.is_open:
        raise ReturnLocked("This reporting period is closed. Contact the Chancery.")
    was_unlocked = ret.status == QuarterlyReturn.STATUS_UNLOCKED
    refresh_totals(ret)
    ret.status = QuarterlyReturn.STATUS_SUBMITTED
    ret.submitted_by = user
    ret.submitted_at = timezone.now()
    ret.save()
    log(ret, user, "resubmitted" if was_unlocked else "submitted",
        f"Income ₦{ret.total_income:,.2f}; Expenditure ₦{ret.total_expenditure:,.2f}; "
        f"Levy due ₦{ret.levy_due:,.2f}")
    notify_parish_priests(
        ret.parish,
        f"{ret.period} Return Received by Chancery",
        f"Your {ret.period.label} return has been received by the Chancery Finance Office and is awaiting review.",
        kind=PortalNotification.KIND_STATUS,
        link=f"/returns/{ret.pk}/",
        send_email=True,
    )
    notify_chancery_staff(
        f"New Submission: {ret.parish} ({ret.period})",
        f"{ret.parish} submitted its {ret.period.label} return (Income ₦{ret.total_income:,.2f}; Net Levy ₦{ret.net_levy:,.2f}).",
        link=f"/returns/{ret.pk}/",
        send_email=True,
    )
    _refresh_next_quarter(ret, user)
    return ret


def _refresh_next_quarter(ret, user):
    """If the following quarter's draft exists, update its carried balance."""
    p = ret.period
    y, q = (p.year, p.quarter + 1) if p.quarter < 4 else (p.year + 1, 1)
    nxt = QuarterlyReturn.objects.filter(parish=ret.parish, period__year=y, period__quarter=q).first()
    if nxt and nxt.is_editable:
        apply_carry_forward(nxt)
        nxt.save()
        refresh_totals(nxt)


@transaction.atomic
def unlock_return(ret, user, reason):
    if not reason.strip():
        raise ValueError("A reason is required to unlock a return.")
    ret = QuarterlyReturn.objects.select_for_update().get(pk=ret.pk)
    if not ret.is_filed:
        raise ValueError("Only submitted or accepted returns can be unlocked.")
    ret.status = QuarterlyReturn.STATUS_UNLOCKED
    ret.accepted_by = None
    ret.accepted_at = None
    ret.save()
    log(ret, user, "unlocked", reason.strip())
    notify_parish_priests(
        ret.parish,
        f"{ret.period} Return Returned for Revision",
        f"Chancery returned {ret.period.label} for correction: {reason.strip()}",
        kind=PortalNotification.KIND_STATUS,
        link=f"/parishes/{ret.parish_id}/returns/{ret.period_id}/edit/",
        send_email=True,
    )
    return ret


@transaction.atomic
def accept_return(ret, user, note=""):
    ret = QuarterlyReturn.objects.select_for_update().get(pk=ret.pk)
    if ret.status != QuarterlyReturn.STATUS_SUBMITTED:
        raise ValueError("Only submitted returns can be accepted.")
    ret.status = QuarterlyReturn.STATUS_ACCEPTED
    ret.accepted_by = user
    ret.accepted_at = timezone.now()
    ret.save()
    log(ret, user, "accepted", note)
    notify_parish_priests(
        ret.parish,
        f"{ret.period} Return Approved & Locked",
        f"Chancery has approved and finalized your {ret.period.label} return.",
        kind=PortalNotification.KIND_STATUS,
        link=f"/returns/{ret.pk}/",
        send_email=True,
    )
    return ret


@transaction.atomic
def set_waiver(ret, user, waiver_type, value, reason):
    valid = dict(QuarterlyReturn.WAIVER_CHOICES)
    if waiver_type not in valid:
        raise ValueError("Unknown waiver type")
    if waiver_type != QuarterlyReturn.WAIVER_NONE and not reason.strip():
        raise ValueError("Please give a reason for the waiver.")
    value = to_decimal(value) if waiver_type in (
        QuarterlyReturn.WAIVER_AMOUNT, QuarterlyReturn.WAIVER_PERCENT) else ZERO
    if waiver_type == QuarterlyReturn.WAIVER_PERCENT and value > 100:
        raise ValueError("Percentage cannot exceed 100")
    ret.waiver_type = waiver_type
    ret.waiver_value = value
    ret.waiver_reason = reason.strip()
    ret.waived_by = user if waiver_type != QuarterlyReturn.WAIVER_NONE else None
    ret.waived_at = timezone.now() if waiver_type != QuarterlyReturn.WAIVER_NONE else None
    ret.save()
    log(ret, user, "waiver",
        f"{valid[waiver_type]} (value {value}) → waived ₦{ret.waiver_amount:,.2f}. {reason}".strip())
    return ret


@transaction.atomic
def record_payment(ret, user, amount, date_paid, method="transfer", reference="", note=""):
    """Record a verified Cathedraticum payment, log audit entry, and notify the parish."""
    payment = LevyPayment.objects.create(
        ret=ret,
        amount=amount,
        date_paid=date_paid,
        method=method,
        reference=(reference or "")[:100],
        note=(note or "")[:255],
        recorded_by=user,
    )
    log(
        ret,
        user,
        "payment_recorded",
        f"₦{payment.amount:,.2f} ({payment.get_method_display()}) ref: {payment.reference or '—'}",
    )
    notify_parish_priests(
        ret.parish,
        f"Payment Recorded: {ret.period}",
        f"Chancery recorded a Cathedraticum payment of ₦{payment.amount:,.2f} ({payment.get_method_display()}) for {ret.period.label}. Balance outstanding: ₦{ret.levy_outstanding:,.2f}.",
        kind=PortalNotification.KIND_STATUS,
        link=f"/returns/{ret.pk}/",
        send_email=True,
    )
    return payment


def period_for_today():
    """Return the open period whose quarter most recently ended (or current)."""
    return ReportingPeriod.objects.filter(is_open=True).order_by("-year", "-quarter").first()


# --------------------------------------------------------------------------
# Mobile Quick Logger: Clean Location-Free Categories & Auto-Collation
# --------------------------------------------------------------------------
LOGICAL_COLLECTION_CATEGORIES = [
    ("cc", "Church Collection (C.C.)", {"central": "I02", "outstation": "I03", "other": "I02"}),
    ("yc", "Youth Collection (Y.C.)", {"central": "I04", "outstation": "I05", "other": "I04"}),
    ("thanksgiving", "Thanksgiving", {"central": "I06", "outstation": "I07", "other": "I06"}),
    ("tithes", "Tithes", {"central": "I08", "outstation": "I09", "other": "I08"}),
    ("harvest_adults", "Harvest: Adults", {"central": "I10", "outstation": "I12", "other": "I10"}),
    ("harvest_children", "Harvest: Children", {"central": "I11", "outstation": "I11", "other": "I11"}),
    ("harvest_inst", "Harvest: Institutions", {"central": "I13", "outstation": "I13", "other": "I13"}),
    ("stole_baptism", "Stole Fees: Baptisms", {"central": "I15", "outstation": "I15", "other": "I15"}),
    ("stole_confirm", "Stole Fees: Confirmations", {"central": "I16", "outstation": "I16", "other": "I16"}),
    ("stole_fhc", "Stole Fees: First Holy Communion", {"central": "I17", "outstation": "I17", "other": "I17"}),
    ("stole_marriage", "Stole Fees: Marriages", {"central": "I18", "outstation": "I18", "other": "I18"}),
    ("stole_funeral", "Stole Fees: Funerals", {"central": "I19", "outstation": "I19", "other": "I19"}),
    ("renewal", "Renewal of Forms", {"central": "I20", "outstation": "I20", "other": "I20"}),
    ("proj_bookshop", "Parish Projects: Bookshop", {"central": "I27", "outstation": "I27", "other": "I27"}),
    ("proj_ind", "Parish Projects: Independent", {"central": "I28", "outstation": "I28", "other": "I28"}),
    ("proj_bulletin", "Parish Projects: Bulletin", {"central": "I29", "outstation": "I29", "other": "I29"}),
    ("proj_farm", "Parish Projects: Poultry / Farm", {"central": "I30", "outstation": "I30", "other": "I30"}),
    ("proj_hall", "Parish Projects: Hall", {"central": "I31", "outstation": "I31", "other": "I31"}),
    ("proj_school", "Parish Projects: School", {"central": "I32", "outstation": "I32", "other": "I32"}),
    ("proj_other", "Parish Projects: Other", {"central": "I33", "outstation": "I33", "other": "I33"}),
    ("donations", "Donations", {"central": "I34", "outstation": "I34", "other": "I34"}),
    ("other_inc", "Other Income", {"central": "I35", "outstation": "I35", "other": "I35"}),
    ("org_cwo", "Organisations: C.W.O.", {"central": "I36", "outstation": "I36", "other": "I36"}),
    ("org_pc", "Organisations: Parish Council", {"central": "I37", "outstation": "I37", "other": "I37"}),
    ("org_youth", "Organisations: Youth", {"central": "I38", "outstation": "I38", "other": "I38"}),
    ("org_other", "Organisations: Other", {"central": "I39", "outstation": "I39", "other": "I39"}),
    ("transit", "Transit / Other Receipts", {"central": "I40", "outstation": "I40", "other": "I40"}),
]
_COLLECTION_MAP = {key: codes for key, _, codes in LOGICAL_COLLECTION_CATEGORIES}


def resolve_collection_line(category_key, location):
    """Map a location-free logical category + location to the exact Pink Sheet LineItem."""
    codes = _COLLECTION_MAP.get(category_key)
    if not codes:
        return None
    code = codes.get(location) or codes.get("central")
    return LineItem.objects.filter(code=code).first()


def quarter_month_for_date(period, entry_date):
    """Map a calendar date into month slot 1, 2, or 3 of the given ReportingPeriod."""
    months = period.month_numbers
    if entry_date.year == period.year and entry_date.month in months:
        return months.index(entry_date.month) + 1
    if (entry_date.year, entry_date.month) < (period.year, months[0]):
        return 1
    return 3


def log_column(line_item, location):
    """Which sheet column a logged amount belongs to (single-location lines ignore the form's location)."""
    if line_item.kind != LineItem.KIND_INCOME:
        return "amount"
    scope = line_location_scope(line_item.code)
    if scope != "all":
        return scope
    if location == ParishLogEntry.LOC_OUTSTATION:
        return "outstation"
    if location == ParishLogEntry.LOC_OTHER:
        return "other"
    return "central"


def log_delta(entry, sign=1):
    """(cell_key, {column: signed_amount}) describing how one log entry changes its sheet cell."""
    qm = quarter_month_for_date(entry.period, entry.entry_date)
    return (entry.line_item_id, qm), {log_column(entry.line_item, entry.location): sign * entry.amount}


@transaction.atomic
def sync_logs_to_return(parish, period, user, affected_keys=None, deltas=None):
    """Push Quick Log entries into the draft return.

    deltas: {(line_id, month): {column: signed_amount}} for the log entry just added/removed. Only those cells
    are recomputed, and any manual correction the priest made on the quarterly sheet (sheet value minus the
    previous log total) is preserved. Without deltas every logged cell is rebuilt from the logs.
    """
    ret = get_or_start_return(parish, period, user)
    if not ret.is_editable:
        return ret

    logs = list(
        ParishLogEntry.objects.filter(parish=parish, period=period)
        .select_related("line_item", "custom_expense")
    )
    grouped = {}
    for entry in logs:
        qm = quarter_month_for_date(period, entry.entry_date)
        grouped.setdefault((entry.line_item_id, qm), []).append(entry)

    if deltas is not None:
        keys_to_sync = set(deltas.keys())
    else:
        keys_to_sync = set(grouped.keys())
        if affected_keys:
            keys_to_sync.update(affected_keys)
    deltas = deltas or {}

    lines = LineItem.objects.in_bulk([k[0] for k in keys_to_sync])
    for key in keys_to_sync:
        line_id, qm = key
        li = lines.get(line_id)
        if not li:
            continue
        bucket = grouped.get(key, [])
        delta = deltas.get(key, {})
        is_income = li.kind == LineItem.KIND_INCOME
        cols = {"central": ZERO, "outstation": ZERO, "other": ZERO} if is_income else {"amount": ZERO}
        masses = 0
        notes = []
        for e in bucket:
            cols[log_column(li, e.location)] += e.amount
            if is_income and e.mass_count:
                masses += e.mass_count
            if is_income:
                if e.note:
                    notes.append(e.note)
            elif e.custom_expense or e.note:
                prefix = f"{e.custom_expense.name}: " if e.custom_expense else ""
                notes.append(f"{prefix}{e.note}".strip(": "))

        model = IncomeEntry if is_income else ExpenseEntry
        obj = model.objects.filter(ret=ret, line=li, month=qm).first()
        if delta:
            for col in cols:
                previous_logs = cols[col] - delta.get(col, ZERO)
                current = getattr(obj, col) if obj else ZERO
                cols[col] = max(ZERO, cols[col] + (current - previous_logs))   # keep manual correction

        note_parts = ([f"{masses} Masses"] if masses else []) + notes
        note = "; ".join(note_parts)[:255] if bucket else (obj.note if obj else "")
        if all(v == ZERO for v in cols.values()) and not note:
            if obj:
                obj.delete()
            continue
        obj = obj or model(ret=ret, line=li, month=qm)
        for col, value in cols.items():
            setattr(obj, col, value)
        obj.note = note
        obj.save()

    refresh_totals(ret)
    return ret


def build_log_rollups(parish, period):
    """Weekly, monthly, and quarterly auto-collated summaries from ParishLogEntry."""
    import datetime as dt

    logs = list(
        ParishLogEntry.objects.filter(parish=parish, period=period)
        .select_related("line_item", "custom_expense")
        .order_by("-entry_date", "-created_at")
    )
    weekly = OrderedDict()
    monthly = OrderedDict((m, {"name": name, "income": ZERO, "expense": ZERO, "count": 0})
                          for m, name in zip((1, 2, 3), period.month_names))
    quarterly = OrderedDict()
    levyable_income = ZERO

    for e in logs:
        is_exp = e.line_item.kind == LineItem.KIND_EXPENSE
        if not is_exp and e.line_item.is_levyable:
            levyable_income += e.amount
        # Week bucket starting Sunday (or Monday-Sunday)
        days_since_sun = (e.entry_date.weekday() + 1) % 7
        week_start = e.entry_date - dt.timedelta(days=days_since_sun)
        wk = weekly.setdefault(week_start, {"start": week_start, "income": ZERO, "expense": ZERO, "count": 0})
        wk["count"] += 1
        if is_exp:
            wk["expense"] += e.amount
        else:
            wk["income"] += e.amount

        qm = quarter_month_for_date(period, e.entry_date)
        monthly[qm]["count"] += 1
        if is_exp:
            monthly[qm]["expense"] += e.amount
        else:
            monthly[qm]["income"] += e.amount

        qrow = quarterly.setdefault(
            e.line_item_id,
            {"line": e.line_item, "tab": e.get_tab_display(), "total": ZERO, "count": 0},
        )
        qrow["total"] += e.amount
        qrow["count"] += 1

    expected_levy = (levyable_income * period.levy_rate).quantize(CENT, rounding=ROUND_HALF_UP)

    return {
        "logs": logs,
        "weekly": list(weekly.values()),
        "monthly": list(monthly.values()),
        "quarterly": list(quarterly.values()),
        "total_income": sum((m["income"] for m in monthly.values()), ZERO),
        "total_expense": sum((m["expense"] for m in monthly.values()), ZERO),
        "levyable_income": levyable_income,
        "expected_levy": expected_levy,
    }


def render_personalized(text, parish, priest=None, period=None, ret=None):
    """Safely substitute dynamic placeholders without raising on stray braces."""
    if not text:
        return ""
    replacements = {
        "{priest_name}": str(priest) if priest else "Rev. Father",
        "{parish_name}": str(parish),
        "{deanery}": str(parish.deanery) if getattr(parish, "deanery", None) else "",
        "{period}": period.label if period else "",
        "{due_date}": period.due_date.strftime("%d %B %Y") if period else "",
        "{levy_outstanding}": f"₦{ret.levy_outstanding:,.2f}" if ret else "₦0.00",
    }
    out = text
    for token, val in replacements.items():
        out = out.replace(token, val)
    return out


def notify_parish_priests(
    parish,
    title,
    body,
    kind=PortalNotification.KIND_ANNOUNCEMENT,
    link="",
    send_email=True,
    personalize=False,
    period=None,
    ret=None,
):
    """Create in-portal notifications for active assigned priests and optionally email them."""
    assignments = list(parish.assignments.filter(Assignment.active_q()).select_related("priest__user"))
    head_priest = next((a.priest for a in assignments if a.can_submit), assignments[0].priest if assignments else None)
    emails_generic = set()
    created = 0
    seen_users = set()

    for a in assignments:
        u = a.priest.user
        p_title = render_personalized(title, parish, a.priest, period, ret) if personalize else title
        p_body = render_personalized(body, parish, a.priest, period, ret) if personalize else body
        if u and u.is_active and u.id not in seen_users:
            seen_users.add(u.id)
            PortalNotification.objects.create(
                user=u, parish=parish, kind=kind, title=p_title[:180], body=p_body, link=link[:255]
            )
            created += 1
            recipient = u.email or a.priest.email
            if send_email and recipient:
                if personalize:
                    send_mail(
                        subject=f"[{settings.DIOCESE_NAME}] {p_title}",
                        message=f"{p_body}\n\nOpen portal: {settings.SITE_URL}{link}",
                        from_email=None,
                        recipient_list=[recipient],
                        fail_silently=True,
                    )
                else:
                    emails_generic.add(recipient)
        elif a.priest.email:
            if personalize and send_email:
                send_mail(
                    subject=f"[{settings.DIOCESE_NAME}] {p_title}",
                    message=f"{p_body}\n\nOpen portal: {settings.SITE_URL}{link}",
                    from_email=None,
                    recipient_list=[a.priest.email],
                    fail_silently=True,
                )
            else:
                emails_generic.add(a.priest.email)

    if parish.email:
        if personalize and send_email and parish.email not in {a.priest.email for a in assignments}:
            p_title = render_personalized(title, parish, head_priest, period, ret)
            p_body = render_personalized(body, parish, head_priest, period, ret)
            send_mail(
                subject=f"[{settings.DIOCESE_NAME}] {p_title}",
                message=f"{p_body}\n\nOpen portal: {settings.SITE_URL}{link}",
                from_email=None,
                recipient_list=[parish.email],
                fail_silently=True,
            )
        elif not personalize:
            emails_generic.add(parish.email)

    if send_email and emails_generic and not personalize:
        send_mail(
            subject=f"[{settings.DIOCESE_NAME}] {title}",
            message=f"{body}\n\nOpen portal: {settings.SITE_URL}{link}",
            from_email=None,
            recipient_list=sorted(emails_generic),
            fail_silently=True,
        )
    return created


def notify_chancery_staff(title, body, link="", send_email=True):
    """Send in-portal notification & email to active Chancery staff users."""
    from django.contrib.auth import get_user_model

    UserModel = get_user_model()
    staff = list(UserModel.objects.filter(is_staff=True, is_active=True))
    emails = []
    for u in staff:
        PortalNotification.objects.create(
            user=u, kind=PortalNotification.KIND_STATUS, title=title[:180], body=body, link=link[:255]
        )
        if u.email:
            emails.append(u.email)
    if send_email and emails:
        send_mail(
            subject=f"[{settings.DIOCESE_NAME}] {title}",
            message=f"{body}\n\nOpen portal: {settings.SITE_URL}{link}",
            from_email=None,
            recipient_list=sorted(set(emails)),
            fail_silently=True,
        )
    return len(staff)
