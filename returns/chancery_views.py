"""Chancery-only views: compliance board, financial summary, unlock, waiver, payments, settings."""
import csv
import datetime
import io
import json
from decimal import Decimal

import openpyxl
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Prefetch, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from directory.access import chancery_required
from directory.models import AccountProfile, Assignment, Deanery, Parish

from . import services
from .forms import LevyPaymentForm, PeriodForm, UnlockForm, WaiverForm
from .models import (
    Announcement,
    IncomeEntry,
    LineItem,
    MandatoryCollectionSchedule,
    PaymentProof,
    PortalNotification,
    QuarterlyReturn,
    ReportingPeriod,
)


def _selected_period(request):
    pid = request.GET.get("period")
    if pid and pid.isdigit():
        p = ReportingPeriod.objects.filter(pk=int(pid)).first()
        if p:
            return p
    today = timezone.localdate()
    for p in ReportingPeriod.objects.filter(is_open=True).order_by("-year", "-quarter"):
        if p.start_date <= today:
            return p
    return ReportingPeriod.objects.order_by("-year", "-quarter").first()


@chancery_required
def chancery_dashboard(request):
    periods = list(ReportingPeriod.objects.order_by("-year", "-quarter"))
    period = _selected_period(request)
    deanery_id = request.GET.get("deanery", "")
    status_filter = request.GET.get("status", "")
    q = request.GET.get("q", "").strip()
    per_page_choices = [15, 25, 50]
    try:
        per_page = int(request.GET.get("per_page") or 15)
    except ValueError:
        per_page = 15
    if per_page not in per_page_choices:
        per_page = 15

    parishes = (
        Parish.objects.filter(active=True, submits_returns=True)
        .select_related("deanery")
        .prefetch_related(
            Prefetch(
                "assignments",
                queryset=Assignment.objects.filter(
                    Assignment.active_q(), role__in=Assignment.HEAD_ROLES
                ).select_related("priest"),
                to_attr="head_assignments",
            )
        )
    )
    if deanery_id:
        parishes = parishes.filter(deanery_id=deanery_id)

    returns_by_parish = {}
    if period:
        qs = (
            QuarterlyReturn.objects.filter(period=period)
            .exclude(status=QuarterlyReturn.STATUS_DRAFT)
            .prefetch_related("payments")
        )
        returns_by_parish = {r.parish_id: r for r in qs}

    rows = []
    totals = {
        "parishes": 0,
        "filed": 0,
        "draft": 0,
        "not_started": 0,
        "overdue": 0,
        "income": Decimal("0.00"),
        "expenditure": Decimal("0.00"),
        "levy_due": Decimal("0.00"),
        "waived": Decimal("0.00"),
        "net_levy": Decimal("0.00"),
        "paid": Decimal("0.00"),
        "outstanding": Decimal("0.00"),
    }

    received_awaiting = 0
    deanery_buckets = {}

    for p in parishes:
        ret = returns_by_parish.get(p.id)
        if ret is None:
            state = "overdue" if (period and period.is_overdue) else "not_started"
        else:
            state = ret.status

        totals["parishes"] += 1
        if ret and ret.is_filed:
            totals["filed"] += 1
        elif ret:
            totals["draft"] += 1
        else:
            totals["not_started"] += 1
        if period and period.is_overdue and (ret is None or not ret.is_filed):
            totals["overdue"] += 1
        if ret and ret.status == QuarterlyReturn.STATUS_SUBMITTED:
            received_awaiting += 1

        dname = p.deanery.name
        b = deanery_buckets.setdefault(dname, {"name": dname, "total": 0, "filed": 0})
        b["total"] += 1
        if ret and ret.is_filed:
            b["filed"] += 1

        if ret:
            totals["income"] += ret.total_income
            totals["expenditure"] += ret.total_expenditure
            totals["levy_due"] += ret.levy_due
            totals["waived"] += ret.waiver_amount
            totals["net_levy"] += ret.net_levy
            totals["paid"] += ret.amount_paid
            totals["outstanding"] += ret.levy_outstanding

        if status_filter == "filed" and not (ret and ret.is_filed):
            continue
        if status_filter == "pending" and (ret and ret.is_filed):
            continue
        if status_filter == "owed" and not (ret and ret.levy_outstanding > 0):
            continue

        head = p.head_assignments[0].priest if p.head_assignments else None
        if q:
            q_low = q.lower()
            hay = f"{p.name} {p.deanery.name} {head or ''}".lower()
            if q_low not in hay:
                continue
        rows.append({"parish": p, "priest": head, "ret": ret, "state": state})

    def _row_sort_key(item):
        r = item["ret"]
        par = item["parish"]
        if r and r.submitted_at:
            return (0, -r.submitted_at.timestamp(), par.name.lower())
        if r:
            ts = r.updated_at.timestamp() if r.updated_at else 0
            return (1, -ts, par.name.lower())
        return (2, par.deanery.order, par.name.lower())

    rows.sort(key=_row_sort_key)
    paginator = Paginator(rows, per_page)
    page_obj = paginator.get_page(request.GET.get("page"))

    totals["surplus"] = totals["income"] - totals["expenditure"]
    totals["compliance_pct"] = (
        round((totals["filed"] / totals["parishes"]) * 100) if totals["parishes"] else 0
    )

    # Smart "Needs Attention" queue & Deanery chart data
    today = timezone.localdate()
    pending_signups = AccountProfile.objects.filter(status=AccountProfile.STATUS_PENDING).count()
    upcoming_mc = MandatoryCollectionSchedule.objects.filter(
        scheduled_date__gte=today
    ).select_related("line_item").order_by("scheduled_date").first()

    deanery_chart = [
        {"name": b["name"], "pct": round((b["filed"] / b["total"]) * 100) if b["total"] else 0}
        for b in deanery_buckets.values()
    ]

    return render(
        request,
        "chancery/dashboard.html",
        {
            "periods": periods,
            "period": period,
            "deaneries": Deanery.objects.all(),
            "deanery_id": deanery_id,
            "status_filter": status_filter,
            "q": q,
            "per_page": per_page,
            "per_page_choices": per_page_choices,
            "page_obj": page_obj,
            "total_matching": paginator.count,
            "rows": page_obj.object_list,
            "totals": totals,
            "attention": {
                "received_awaiting": received_awaiting,
                "pending_signups": pending_signups,
                "upcoming_mc": upcoming_mc,
            },
            "deanery_chart_json": json.dumps(deanery_chart),
        },
    )


@chancery_required
def annual_summary(request):
    years = list(
        ReportingPeriod.objects.values_list("year", flat=True).distinct().order_by("-year")
    )
    year = int(request.GET.get("year") or (years[0] if years else timezone.localdate().year))
    periods = list(ReportingPeriod.objects.filter(year=year).order_by("quarter"))
    deanery_id = request.GET.get("deanery", "")

    parishes = Parish.objects.filter(active=True, submits_returns=True).select_related("deanery")
    if deanery_id:
        parishes = parishes.filter(deanery_id=deanery_id)

    returns = (
        QuarterlyReturn.objects.filter(period__year=year)
        .exclude(status=QuarterlyReturn.STATUS_DRAFT)
        .select_related("period")
        .prefetch_related("payments")
    )
    grid = {(r.parish_id, r.period.quarter): r for r in returns}

    rows = []
    grand = {
        "income": Decimal("0.00"),
        "expenditure": Decimal("0.00"),
        "surplus": Decimal("0.00"),
        "net_levy": Decimal("0.00"),
        "paid": Decimal("0.00"),
        "outstanding": Decimal("0.00"),
    }
    for p in parishes:
        q_cells = [grid.get((p.id, q)) for q in (1, 2, 3, 4)]
        filed = [r for r in q_cells if r is not None]
        inc = sum((r.total_income for r in filed), Decimal("0.00"))
        exp = sum((r.total_expenditure for r in filed), Decimal("0.00"))
        net_levy = sum((r.net_levy for r in filed), Decimal("0.00"))
        paid = sum((r.amount_paid for r in filed), Decimal("0.00"))
        out = net_levy - paid
        grand["income"] += inc
        grand["expenditure"] += exp
        grand["surplus"] += inc - exp
        grand["net_levy"] += net_levy
        grand["paid"] += paid
        grand["outstanding"] += out
        rows.append(
            {
                "parish": p,
                "quarters": q_cells,
                "income": inc,
                "expenditure": exp,
                "surplus": inc - exp,
                "net_levy": net_levy,
                "paid": paid,
                "outstanding": out,
            }
        )

    return render(
        request,
        "chancery/annual.html",
        {
            "years": years,
            "year": year,
            "periods": periods,
            "deaneries": Deanery.objects.all(),
            "deanery_id": deanery_id,
            "rows": rows,
            "grand": grand,
        },
    )


@chancery_required
@require_POST
def return_unlock(request, pk):
    ret = get_object_or_404(QuarterlyReturn, pk=pk)
    form = UnlockForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please enter a reason to unlock this return.")
        return redirect("return_detail", pk=pk)
    try:
        services.unlock_return(ret, request.user, form.cleaned_data["reason"])
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Return unlocked for {ret.parish}. The parish can now edit and resubmit.")
    return redirect("return_detail", pk=pk)


@chancery_required
@require_POST
def return_accept(request, pk):
    ret = get_object_or_404(QuarterlyReturn, pk=pk)
    try:
        services.accept_return(ret, request.user, request.POST.get("note", ""))
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Return approved and locked.")
    return redirect("return_detail", pk=pk)


@chancery_required
@require_POST
def return_waive(request, pk):
    ret = get_object_or_404(QuarterlyReturn, pk=pk)
    form = WaiverForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Invalid waiver details.")
        return redirect("return_detail", pk=pk)
    cd = form.cleaned_data
    try:
        services.set_waiver(ret, request.user, cd["waiver_type"], cd["waiver_value"] or 0, cd["reason"])
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Cathedraticum waiver updated.")
        services.notify_parish_priests(
            ret.parish,
            f"Waiver Updated: {ret.period}",
            f"Chancery updated the Cathedraticum waiver for {ret.period.label} (waived ₦{ret.waiver_amount:,.2f}; net payable ₦{ret.net_levy:,.2f}).",
            kind=PortalNotification.KIND_STATUS,
            link=f"/returns/{ret.pk}/",
            send_email=True,
        )
    return redirect("return_detail", pk=pk)


@chancery_required
@require_POST
def return_payment(request, pk):
    ret = get_object_or_404(QuarterlyReturn, pk=pk)
    form = LevyPaymentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please enter a valid payment amount and date.")
        return redirect("return_detail", pk=pk)
    cd = form.cleaned_data
    payment = services.record_payment(
        ret,
        request.user,
        amount=cd["amount"],
        date_paid=cd["date_paid"],
        method=cd["method"],
        reference=cd["reference"],
        note=cd["note"],
    )
    messages.success(request, f"Payment of ₦{payment.amount:,.2f} recorded.")
    return redirect("return_detail", pk=pk)


@chancery_required
@require_POST
def payment_proof_review(request, pk, proof_id):
    proof = get_object_or_404(
        PaymentProof.objects.select_related("ret", "ret__parish", "ret__period"),
        pk=proof_id,
        ret_id=pk,
    )
    ret = proof.ret
    action = request.POST.get("action")
    review_note = (request.POST.get("review_note") or "").strip()[:255]

    if proof.status == PaymentProof.STATUS_VERIFIED:
        messages.info(request, "This payment proof has already been verified.")
        return redirect("return_detail", pk=pk)

    if action == "verify":
        payment = services.record_payment(
            ret,
            request.user,
            amount=proof.amount,
            date_paid=proof.date_paid,
            method=proof.method,
            reference=proof.reference or f"Proof #{proof.pk}",
            note=proof.note or review_note,
        )
        proof.status = PaymentProof.STATUS_VERIFIED
        proof.reviewed_by = request.user
        proof.reviewed_at = timezone.now()
        proof.review_note = review_note
        proof.recorded_payment = payment
        proof.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note", "recorded_payment"])
        services.log(
            ret,
            request.user,
            "payment_proof_verified",
            f"Verified proof #{proof.pk} for ₦{proof.amount:,.2f} ({proof.get_method_display()}).",
        )
        messages.success(request, f"Payment proof verified and ₦{payment.amount:,.2f} recorded.")
    elif action == "reject":
        proof.status = PaymentProof.STATUS_REJECTED
        proof.reviewed_by = request.user
        proof.reviewed_at = timezone.now()
        proof.review_note = review_note
        proof.save(update_fields=["status", "reviewed_by", "reviewed_at", "review_note"])
        services.log(
            ret,
            request.user,
            "payment_proof_rejected",
            f"Rejected proof #{proof.pk} (₦{proof.amount:,.2f}). {review_note}".strip(),
        )
        reason_line = f" Note: {review_note}" if review_note else ""
        services.notify_parish_priests(
            ret.parish,
            f"Payment Proof Needs Attention: {ret.period}",
            f"Chancery could not verify the uploaded payment proof for ₦{proof.amount:,.2f} ({ret.period.label}).{reason_line}",
            kind=PortalNotification.KIND_STATUS,
            link=f"/returns/{ret.pk}/",
            send_email=True,
        )
        messages.warning(request, "Payment proof marked as rejected and the parish has been notified.")
    else:
        messages.error(request, "Unknown review action.")
    return redirect("return_detail", pk=pk)


@chancery_required
def period_list(request):
    form = PeriodForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        p = form.save()
        messages.success(request, f"Saved {p.label}.")
        return redirect("period_list")
    return render(
        request,
        "chancery/periods.html",
        {"periods": ReportingPeriod.objects.order_by("-year", "-quarter"), "form": form},
    )


@chancery_required
@require_POST
def period_toggle(request, pk):
    p = get_object_or_404(ReportingPeriod, pk=pk)
    p.is_open = not p.is_open
    p.save(update_fields=["is_open"])
    messages.success(request, f"{p.label} is now {'open' if p.is_open else 'closed'}.")
    return redirect("period_list")


@chancery_required
@require_POST
def period_toggle_early_submit(request, pk):
    p = get_object_or_404(ReportingPeriod, pk=pk)
    p.allow_early_submission = not p.allow_early_submission
    p.save(update_fields=["allow_early_submission"])
    messages.success(
        request,
        f"{p.label} early submission is now {'enabled (parishes can submit immediately)' if p.allow_early_submission else 'disabled (requires quarter end)'}.",
    )
    return redirect("period_list")


@chancery_required
def line_items(request):
    if request.method == "POST":
        levy_ids = {int(x) for x in request.POST.getlist("levyable")}
        active_ids = {int(x) for x in request.POST.getlist("active")}
        for li in LineItem.objects.all():
            changed = False
            if li.kind == LineItem.KIND_INCOME:
                new_levy = li.id in levy_ids
                if li.is_levyable != new_levy:
                    li.is_levyable = new_levy
                    changed = True
            new_active = li.id in active_ids
            if li.active != new_active:
                li.active = new_active
                changed = True
            if changed:
                li.save()
        messages.success(request, "Sheet line settings updated.")
        return redirect("line_items")
    return render(
        request,
        "chancery/line_items.html",
        {
            "income_lines": LineItem.objects.filter(kind=LineItem.KIND_INCOME),
            "expense_lines": LineItem.objects.filter(kind=LineItem.KIND_EXPENSE),
        },
    )


@chancery_required
def chancery_pink_sheet(request):
    """Direct preview of the Sheet structure inside the Chancery portal."""
    income_lines = list(LineItem.objects.filter(kind=LineItem.KIND_INCOME, active=True))
    expense_lines = list(LineItem.objects.filter(kind=LineItem.KIND_EXPENSE, active=True))
    levy_count = sum(1 for li in income_lines if li.is_levyable)
    mandatory_count = sum(1 for li in income_lines if li.group == "Mandatory Collections")
    income_groups = list(dict.fromkeys(li.group for li in income_lines if li.group))
    expense_groups = list(dict.fromkeys(li.group for li in expense_lines if li.group))
    return render(
        request,
        "chancery/pink_sheet.html",
        {
            "income_lines": income_lines,
            "expense_lines": expense_lines,
            "income_groups": income_groups,
            "expense_groups": expense_groups,
            "levy_count": levy_count,
            "mandatory_count": mandatory_count,
        },
    )


@chancery_required
def chancery_mandatory(request):
    """Dedicated Mandatory Collections calendar, import/push, and submission tracking."""
    today = timezone.localdate()
    year_param = request.GET.get("year")
    year = int(year_param) if year_param and year_param.isdigit() else today.year
    status_filter = request.GET.get("status", "all")

    mandatory_lines = list(
        LineItem.objects.filter(kind=LineItem.KIND_INCOME, group="Mandatory Collections", active=True)
    )
    schedules = list(
        MandatoryCollectionSchedule.objects.filter(year=year).select_related("line_item")
    )
    sched_by_line = {s.line_item_id: s for s in schedules}

    # Aggregate submitted amounts per mandatory line for the selected year
    submitted_by_line = dict(
        IncomeEntry.objects.filter(
            ret__period__year=year,
            ret__status__in=QuarterlyReturn.FILED_STATUSES,
            line__group="Mandatory Collections",
        )
        .values("line_id")
        .annotate(total=Sum("central") + Sum("outstation") + Sum("other"))
        .values_list("line_id", "total")
    )

    chart_data = []
    for li in mandatory_lines:
        amt = float(submitted_by_line.get(li.id) or 0)
        if amt > 0 or li.id in sched_by_line:
            chart_data.append({"name": li.label[:18], "amount": round(amt / 1_000_000, 2) if amt >= 100000 else round(amt, 2), "raw": amt})
    chart_data.sort(key=lambda x: x["raw"], reverse=True)

    # Parish submission status for filed returns in this year
    parishes = list(Parish.objects.filter(active=True, submits_returns=True).select_related("deanery"))
    filed_parish_totals = dict(
        IncomeEntry.objects.filter(
            ret__period__year=year,
            ret__status__in=QuarterlyReturn.FILED_STATUSES,
            line__group="Mandatory Collections",
        )
        .values("ret__parish_id")
        .annotate(total=Sum("central") + Sum("outstation") + Sum("other"))
        .values_list("ret__parish_id", "total")
    )

    parish_rows = []
    reported_count = 0
    total_submitted_ytd = Decimal("0.00")
    for p in parishes:
        tot = filed_parish_totals.get(p.id)
        has_submitted = tot is not None
        if has_submitted:
            reported_count += 1
            total_submitted_ytd += tot
        if status_filter == "pending" and has_submitted:
            continue
        parish_rows.append({"parish": p, "submitted_total": tot, "has_submitted": has_submitted})

    return render(
        request,
        "chancery/mandatory.html",
        {
            "year": year,
            "years": sorted({today.year - 1, today.year, today.year + 1, year}, reverse=True),
            "today": today,
            "mandatory_lines": mandatory_lines,
            "schedules": schedules,
            "chart_json": json.dumps(chart_data[:8]),
            "parish_rows": parish_rows,
            "status_filter": status_filter,
            "total_parishes": len(parishes),
            "reported_count": reported_count,
            "pending_count": len(parishes) - reported_count,
            "total_submitted_ytd": total_submitted_ytd,
        },
    )


@chancery_required
@require_POST
def mandatory_schedule_save(request):
    year = int(request.POST.get("year") or timezone.localdate().year)
    line_id = request.POST.get("line_item_id")
    custom_name = (request.POST.get("custom_name") or "").strip()[:150]
    raw_date = request.POST.get("scheduled_date") or ""
    days_before = int(request.POST.get("reminder_days_before") or 5)
    note = (request.POST.get("note") or "").strip()[:255]

    try:
        scheduled_date = datetime.date.fromisoformat(raw_date)
    except ValueError:
        messages.error(request, "Please select a valid scheduled date.")
        return redirect(f"/chancery/mandatory/?year={year}")

    if custom_name:
        code = f"MC{MandatoryCollectionSchedule.objects.count() + 100}"
        li, _ = LineItem.objects.get_or_create(
            kind=LineItem.KIND_INCOME,
            group="Mandatory Collections",
            label__iexact=custom_name,
            defaults={"code": code[:10], "label": custom_name, "order": 99, "is_levyable": False},
        )
    elif line_id and line_id.isdigit():
        li = get_object_or_404(LineItem, pk=int(line_id), kind=LineItem.KIND_INCOME)
    else:
        messages.error(request, "Select a Mandatory Collection or enter a new collection name.")
        return redirect(f"/chancery/mandatory/?year={year}")

    MandatoryCollectionSchedule.objects.update_or_create(
        year=year,
        line_item=li,
        defaults={
            "scheduled_date": scheduled_date,
            "reminder_days_before": max(0, min(days_before, 30)),
            "note": note,
        },
    )
    messages.success(request, f"Scheduled '{li.label}' for {scheduled_date:%d %b %Y}.")
    return redirect(f"/chancery/mandatory/?year={year}")


@chancery_required
def mandatory_template(request):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["collection_name", "scheduled_date", "reminder_days_before", "note"])
    w.writerow(["Epiphany", "2026-01-04", "5", "Annual Epiphany collection"])
    w.writerow(["Mission Sunday", "2026-10-18", "5", "World Mission Sunday"])
    resp = HttpResponse(buf.getvalue(), content_type="text/csv")
    resp["Content-Disposition"] = 'attachment; filename="mandatory_collections_template.csv"'
    return resp


@chancery_required
@require_POST
def mandatory_import(request):
    year = int(request.POST.get("year") or timezone.localdate().year)
    upload = request.FILES.get("calendar_file")
    if not upload:
        messages.error(request, "Please upload a CSV or Excel (.xlsx) file.")
        return redirect(f"/chancery/mandatory/?year={year}")

    rows = []
    fname = upload.name.lower()
    try:
        if fname.endswith(".xlsx"):
            wb = openpyxl.load_workbook(upload, data_only=True)
            ws = wb.active
            data = list(ws.iter_rows(values_only=True))
            if data:
                headers = [str(h or "").strip().lower() for h in data[0]]
                for r in data[1:]:
                    if any(r):
                        rows.append(dict(zip(headers, r)))
        else:
            decoded = upload.read().decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(decoded))
            for r in reader:
                rows.append({(k or "").strip().lower(): v for k, v in r.items()})
    except Exception as exc:
        messages.error(request, f"Could not read file: {exc}")
        return redirect(f"/chancery/mandatory/?year={year}")

    imported = 0
    for idx, row in enumerate(rows, start=1):
        name = str(row.get("collection_name") or row.get("name") or row.get("collection") or "").strip()
        raw_dt = row.get("scheduled_date") or row.get("date")
        if not name or not raw_dt:
            continue
        if isinstance(raw_dt, datetime.datetime):
            dt = raw_dt.date()
        elif isinstance(raw_dt, datetime.date):
            dt = raw_dt
        else:
            try:
                dt = datetime.date.fromisoformat(str(raw_dt).strip()[:10])
            except ValueError:
                continue
        days = int(row.get("reminder_days_before") or 5)
        note = str(row.get("note") or "")[:255]
        li = LineItem.objects.filter(kind=LineItem.KIND_INCOME, group="Mandatory Collections", label__iexact=name).first()
        if not li:
            li = LineItem.objects.create(
                code=f"MI{year % 100}{idx}"[:10],
                kind=LineItem.KIND_INCOME,
                group="Mandatory Collections",
                label=name[:150],
                order=200 + idx,
                is_levyable=False,
            )
        MandatoryCollectionSchedule.objects.update_or_create(
            year=year,
            line_item=li,
            defaults={"scheduled_date": dt, "reminder_days_before": days, "note": note},
        )
        imported += 1

    messages.success(request, f"Imported {imported} Mandatory Collection schedule(s) for {year}.")
    return redirect(f"/chancery/mandatory/?year={year}")


@chancery_required
@require_POST
def mandatory_push(request):
    year = int(request.POST.get("year") or timezone.localdate().year)
    qs = MandatoryCollectionSchedule.objects.filter(year=year).select_related("line_item")
    count = qs.count()
    if not count:
        messages.warning(request, f"No Mandatory Collection dates are scheduled for {year} yet.")
        return redirect(f"/chancery/mandatory/?year={year}")

    now = timezone.now()
    qs.update(is_published=True, published_at=now)
    parishes = Parish.objects.filter(active=True, submits_returns=True)
    notified = 0
    for p in parishes:
        notified += services.notify_parish_priests(
            p,
            f"{year} Mandatory Collections Calendar Published",
            f"The Chancery has published {count} dated Mandatory Collections for {year}. Open the Mandatory tab in your portal to view dates and log collections.",
            kind=PortalNotification.KIND_REMINDER,
            link=f"/portal/parish/{p.pk}/log/?tab=mandatory",
            send_email=True,
        )
    messages.success(request, f"Pushed {year} Mandatory Collections calendar ({count} dates) to parishes ({notified} priest notifications sent).")
    return redirect(f"/chancery/mandatory/?year={year}")


@chancery_required
def chancery_announcements(request):
    parishes = list(Parish.objects.filter(active=True).select_related("deanery").order_by("name"))
    active_period = services.period_for_today()
    return render(
        request,
        "chancery/announcements.html",
        {
            "announcements": Announcement.objects.select_related("deanery", "created_by")[:20],
            "deaneries": Deanery.objects.all(),
            "audiences": Announcement.AUDIENCE_CHOICES,
            "parishes": parishes,
            "active_period": active_period,
        },
    )


@chancery_required
@require_POST
def announcement_push(request):
    title = (request.POST.get("title") or "").strip()[:180]
    body = (request.POST.get("body") or "").strip()
    audience = request.POST.get("audience") or Announcement.AUDIENCE_ALL
    deanery_id = request.POST.get("deanery_id")
    parish_ids = [int(pid) for pid in request.POST.getlist("parish_ids") if str(pid).isdigit()]
    send_email = request.POST.get("send_email") == "on"

    if not title or not body:
        messages.error(request, "Please enter both a subject and message.")
        return redirect("chancery_announcements")

    deanery = Deanery.objects.filter(pk=deanery_id).first() if (audience == Announcement.AUDIENCE_DEANERY and deanery_id) else None
    parishes = Parish.objects.filter(active=True, submits_returns=True).select_related("deanery")
    period = services.period_for_today()

    if audience == Announcement.AUDIENCE_SELECTED:
        if not parish_ids:
            messages.error(request, "Please select at least one parish recipient.")
            return redirect("chancery_announcements")
        parishes = Parish.objects.filter(active=True, pk__in=parish_ids).select_related("deanery")
    elif deanery:
        parishes = parishes.filter(deanery=deanery)
    elif audience == Announcement.AUDIENCE_PENDING:
        if period:
            filed_ids = QuarterlyReturn.objects.filter(
                period=period, status__in=QuarterlyReturn.FILED_STATUSES
            ).values_list("parish_id", flat=True)
            parishes = parishes.exclude(pk__in=filed_ids)

    parishes = list(parishes)
    ret_map = {}
    if period and parishes:
        ret_map = {
            r.parish_id: r
            for r in QuarterlyReturn.objects.filter(period=period, parish__in=parishes)
            .exclude(status=QuarterlyReturn.STATUS_DRAFT)
            .prefetch_related("payments")
        }

    sent_count = 0
    for p in parishes:
        sent_count += services.notify_parish_priests(
            p,
            title,
            body,
            kind=PortalNotification.KIND_ANNOUNCEMENT,
            link="/portal/",
            send_email=send_email,
            personalize=True,
            period=period,
            ret=ret_map.get(p.id),
        )

    Announcement.objects.create(
        title=title,
        body=body,
        audience=audience,
        deanery=deanery,
        send_email=send_email,
        sent_count=sent_count,
        created_by=request.user,
    )
    messages.success(request, f"Broadcast sent ({sent_count} personalized notification{'s' if sent_count != 1 else ''}).")
    return redirect("chancery_announcements")
