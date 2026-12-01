from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from directory.access import (
    approved_required, can_edit_parish, can_submit_for_parish, can_view_parish,
    current_assignment, current_parishes, is_chancery,
)
from directory.models import Parish

from . import services
from .forms import PaymentProofForm
from .models import (
    LineItem,
    MandatoryCollectionSchedule,
    ParishCustomExpense,
    ParishLogEntry,
    PaymentProof,
    PortalNotification,
    QuarterlyReturn,
    ReportingPeriod,
)


def _periods_visible_to_parishes():
    """Periods a parish can work on: open and already started."""
    today = timezone.localdate()
    return [p for p in ReportingPeriod.objects.filter(is_open=True) if p.start_date <= today]


@approved_required
def my_dashboard(request):
    if is_chancery(request.user) and not getattr(request.user, "priest", None):
        return redirect("chancery_dashboard")
    parishes = list(current_parishes(request.user).select_related("deanery"))
    periods = _periods_visible_to_parishes()
    today = timezone.localdate()
    upcoming_mandatory = list(
        MandatoryCollectionSchedule.objects.filter(
            is_published=True, scheduled_date__gte=today
        ).select_related("line_item").order_by("scheduled_date")[:3]
    )
    active_period = periods[0] if periods else None
    cards = []
    for parish in parishes:
        returns = {r.period_id: r for r in parish.returns.select_related("period")}
        open_rows = [{"period": p, "ret": returns.get(p.id)} for p in periods]
        history = [r for r in returns.values() if r.is_filed or r.period_id not in {p.id for p in periods}]
        history.sort(key=lambda r: (r.period.year, r.period.quarter), reverse=True)
        recent_logs = list(
            ParishLogEntry.objects.filter(parish=parish).select_related("line_item", "custom_expense")[:5]
        )
        cards.append({
            "parish": parish,
            "assignment": current_assignment(request.user, parish),
            "open_rows": open_rows,
            "history": history,
            "recent_logs": recent_logs,
        })
    return render(
        request,
        "portal/dashboard.html",
        {
            "cards": cards,
            "today": today,
            "upcoming_mandatory": upcoming_mandatory,
            "active_period": active_period,
        },
    )


def _can_submit_now(period):
    return period.allow_early_submission or timezone.localdate() >= period.end_date


@approved_required
def return_edit(request, parish_id, period_id):
    parish = get_object_or_404(Parish, pk=parish_id)
    period = get_object_or_404(ReportingPeriod, pk=period_id)
    if not can_edit_parish(request.user, parish):
        raise PermissionDenied("You are not currently assigned to this parish.")

    existing = QuarterlyReturn.objects.filter(parish=parish, period=period).first()
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest" or request.POST.get("action") == "autosave"
    if existing and not existing.is_editable:
        if is_ajax:
            return JsonResponse({"ok": False, "error": "Return is already submitted and locked."}, status=400)
        messages.info(request, "This return has been submitted to the Chancery. Contact the Chancery if a revision is needed.")
        return redirect("return_detail", pk=existing.pk)
    if not period.is_open or period.start_date > timezone.localdate():
        if is_ajax:
            return JsonResponse({"ok": False, "error": "Reporting period is not open."}, status=400)
        messages.error(request, "This reporting period is not open for returns.")
        return redirect("my_dashboard")

    ret = services.get_or_start_return(parish, period, request.user)
    may_submit = can_submit_for_parish(request.user, parish)

    if request.method == "POST":
        action = request.POST.get("action", "save")
        try:
            services.save_entries(ret, request.POST, request.user)
        except services.ReturnLocked as exc:
            if is_ajax:
                return JsonResponse({"ok": False, "error": str(exc)}, status=400)
            messages.error(request, str(exc))
            return redirect("return_detail", pk=ret.pk)
        except ValueError as exc:
            if is_ajax:
                return JsonResponse({"ok": False, "error": str(exc)}, status=400)
            messages.error(request, f"Not saved – please correct: {exc}")
            return redirect(request.path + "#" + request.POST.get("tab", ""))

        if action == "autosave" or is_ajax:
            return JsonResponse({"ok": True, "saved_at": timezone.localtime().strftime("%H:%M:%S")})

        if action == "submit":
            if not may_submit:
                messages.error(request, "Only the Parish Priest / Administrator can submit the return. "
                                        "Your changes have been saved as a draft.")
            elif not _can_submit_now(period):
                messages.error(request, f"The return can be submitted from {period.end_date:%d %B %Y} "
                                        "(the last day of the quarter). Your draft has been saved.")
            elif request.POST.get("confirm") != "yes":
                messages.error(request, "Please tick the confirmation box to submit.")
            else:
                try:
                    services.submit_return(ret, request.user)
                except services.ReturnLocked as exc:
                    messages.error(request, str(exc))
                else:
                    messages.success(request, f"{period} return sent to Chancery for {parish}. Status is now Received by Chancery.")
                    return redirect("return_detail", pk=ret.pk)
        else:
            messages.success(request, "Draft saved.")
        return redirect(request.path + ("#" + request.POST["tab"] if request.POST.get("tab") else ""))

    ret.refresh_from_db()
    sheet = services.build_sheet(ret)
    prev = services.previous_return(ret)
    return render(request, "returns/edit.html", {
        "ret": ret, "parish": parish, "period": period, "sheet": sheet,
        "months": list(zip((1, 2, 3), period.month_names)),
        "may_submit": may_submit, "can_submit_now": _can_submit_now(period),
        "prev": prev, "unlock_reason": ret.audit.filter(action="unlocked").first(),
    })


@approved_required
def return_detail(request, pk):
    ret = get_object_or_404(QuarterlyReturn.objects.select_related("parish", "period", "parish__deanery"), pk=pk)
    if not can_view_parish(request.user, ret.parish):
        raise PermissionDenied("You do not have access to this parish's returns.")
    if ret.status == QuarterlyReturn.STATUS_DRAFT and not can_edit_parish(request.user, ret.parish):
        raise PermissionDenied("Draft returns are private to the parish until submitted.")
    sheet = services.build_sheet(ret)
    mandatory_rows = [
        r for r in sheet["income_groups"].get("Mandatory Collections", []) if r["total"] or r["notes"]
    ]
    mandatory_total = sum((r["total"] for r in mandatory_rows), services.ZERO)
    stipend_rows = [
        r for r in sheet["income_groups"].get("Mass Stipends", []) if r["total"] or r["notes"]
    ]
    stipend_total = sum((r["total"] for r in stipend_rows), services.ZERO)
    stipend_logs = list(
        ParishLogEntry.objects.filter(
            parish=ret.parish, period=ret.period, tab=ParishLogEntry.TAB_STIPENDS
        ).order_by("-entry_date", "-created_at")
    )
    stipend_mass_count = sum((l.mass_count or 0) for l in stipend_logs)
    payment_proofs = list(
        ret.payment_proofs.select_related("uploaded_by", "reviewed_by", "recorded_payment")
    )
    proof_form = PaymentProofForm(
        initial={"amount": ret.levy_outstanding if ret.levy_outstanding > 0 else None}
    )
    ctx = {
        "ret": ret, "sheet": sheet, "period": ret.period, "parish": ret.parish,
        "can_edit": ret.is_editable and can_edit_parish(request.user, ret.parish),
        "audit": ret.audit.select_related("actor")[:50],
        "payments": ret.payments.select_related("recorded_by"),
        "payment_proofs": payment_proofs,
        "proof_form": proof_form,
        "mandatory_rows": mandatory_rows,
        "mandatory_total": mandatory_total,
        "stipend_rows": stipend_rows,
        "stipend_total": stipend_total,
        "stipend_logs": stipend_logs,
        "stipend_mass_count": stipend_mass_count,
    }
    if is_chancery(request.user):
        from .forms import LevyPaymentForm, UnlockForm, WaiverForm
        ctx.update({
            "waiver_form": WaiverForm(initial={"waiver_type": ret.waiver_type,
                                               "waiver_value": ret.waiver_value or "",
                                               "reason": ret.waiver_reason}),
            "payment_form": LevyPaymentForm(),
            "unlock_form": UnlockForm(),
        })
    return render(request, "returns/detail.html", ctx)


@approved_required
@require_POST
def payment_proof_upload(request, pk):
    ret = get_object_or_404(QuarterlyReturn.objects.select_related("parish", "period"), pk=pk)
    if not can_view_parish(request.user, ret.parish):
        raise PermissionDenied("You do not have access to this parish's returns.")
    form = PaymentProofForm(request.POST, request.FILES)
    if form.is_valid():
        proof = form.save(commit=False)
        proof.ret = ret
        proof.uploaded_by = request.user
        proof.save()
        services.log(
            ret,
            request.user,
            "payment_proof_uploaded",
            f"₦{proof.amount:,.2f} ({proof.get_method_display()}) ref: {proof.reference or '—'} [{proof.filename}]",
        )
        services.notify_chancery_staff(
            f"Payment Proof Uploaded: {ret.parish} ({ret.period})",
            f"{ret.parish} uploaded a {proof.get_method_display()} receipt for ₦{proof.amount:,.2f} (ref: {proof.reference or '—'}).",
            link=f"/returns/{ret.pk}/",
            send_email=True,
        )
        messages.success(request, f"Payment proof for ₦{proof.amount:,.2f} uploaded for Chancery verification.")
    else:
        err = "; ".join(f"{k}: {', '.join(v)}" for k, v in form.errors.items())
        messages.error(request, f"Could not upload payment proof — {err}")
    return redirect("return_detail", pk=pk)


@approved_required
def payment_proof_file(request, pk, proof_id):
    proof = get_object_or_404(
        PaymentProof.objects.select_related("ret", "ret__parish"), pk=proof_id, ret_id=pk
    )
    if not can_view_parish(request.user, proof.ret.parish):
        raise PermissionDenied("You do not have access to this receipt.")
    if not proof.file:
        raise Http404("Receipt file not found.")
    try:
        fh = proof.file.open("rb")
    except FileNotFoundError:
        raise Http404("Receipt file missing from storage.")
    return FileResponse(fh, as_attachment=False, filename=proof.filename)


@approved_required
def parish_history(request, parish_id):
    parish = get_object_or_404(Parish, pk=parish_id)
    if not can_view_parish(request.user, parish):
        raise PermissionDenied
    returns = parish.returns.select_related("period").order_by("-period__year", "-period__quarter")
    if not can_edit_parish(request.user, parish):
        returns = returns.exclude(status=QuarterlyReturn.STATUS_DRAFT)
    return render(request, "returns/history.html", {"parish": parish, "returns": returns})


def _pick_period_for_parish(request, periods):
    pid = request.GET.get("period") or request.POST.get("period_id")
    if pid and str(pid).isdigit():
        p = ReportingPeriod.objects.filter(pk=int(pid)).first()
        if p:
            return p
    return periods[0] if periods else ReportingPeriod.objects.order_by("-year", "-quarter").first()


@approved_required
def parish_log(request, parish_id):
    parish = get_object_or_404(Parish, pk=parish_id)
    if not can_edit_parish(request.user, parish):
        raise PermissionDenied("You are not currently assigned to this parish.")

    periods = _periods_visible_to_parishes()
    period = _pick_period_for_parish(request, periods)
    tab = request.GET.get("tab") or request.POST.get("tab") or ParishLogEntry.TAB_COLLECTIONS
    if tab not in dict(ParishLogEntry.TAB_CHOICES):
        tab = ParishLogEntry.TAB_COLLECTIONS

    if request.method == "POST":
        if not period or not period.is_open:
            messages.error(request, "No open reporting period selected.")
            return redirect("my_dashboard")

        ret = services.get_or_start_return(parish, period, request.user)
        if not ret.is_editable:
            messages.error(request, "This quarter's return is currently locked or under Chancery review.")
            return redirect("parish_log", parish_id=parish.pk)

        try:
            amount = services.to_decimal(request.POST.get("amount"))
            if amount <= 0:
                raise ValueError("Amount must be greater than zero.")
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect(f"{request.path}?tab={tab}&period={period.pk}")

        import datetime
        raw_date = request.POST.get("entry_date") or ""
        try:
            entry_date = datetime.date.fromisoformat(raw_date)
        except ValueError:
            entry_date = timezone.localdate()

        note = (request.POST.get("note") or "").strip()[:255]
        location = request.POST.get("location") or ParishLogEntry.LOC_CENTRAL
        if location not in dict(ParishLogEntry.LOC_CHOICES):
            location = ParishLogEntry.LOC_CENTRAL

        line_item = None
        custom_expense = None
        mass_count = None

        if tab == ParishLogEntry.TAB_COLLECTIONS:
            cat_key = request.POST.get("collection_key", "")
            line_item = services.resolve_collection_line(cat_key, location)
        elif tab == ParishLogEntry.TAB_EXPENSES:
            exp_val = request.POST.get("expense_target", "")
            location = ""
            if exp_val.startswith("custom:"):
                ce_id = exp_val.split(":", 1)[1]
                custom_expense = ParishCustomExpense.objects.filter(
                    pk=ce_id, parish=parish, active=True
                ).select_related("mapped_line").first()
                if custom_expense:
                    line_item = custom_expense.mapped_line
            elif exp_val.startswith("line:"):
                li_id = exp_val.split(":", 1)[1]
                line_item = LineItem.objects.filter(pk=li_id, kind=LineItem.KIND_EXPENSE, active=True).first()
        elif tab == ParishLogEntry.TAB_MANDATORY:
            li_id = request.POST.get("mandatory_line_id")
            if li_id and str(li_id).isdigit():
                line_item = LineItem.objects.filter(pk=int(li_id), kind=LineItem.KIND_INCOME, active=True).first()
        elif tab == ParishLogEntry.TAB_STIPENDS:
            location = ParishLogEntry.LOC_CENTRAL
            line_item = LineItem.objects.filter(code="I14").first()
            mc_raw = request.POST.get("mass_count") or ""
            if mc_raw.isdigit() and int(mc_raw) > 0:
                mass_count = int(mc_raw)

        if not line_item:
            messages.error(request, "Please select a valid category.")
            return redirect(f"{request.path}?tab={tab}&period={period.pk}")

        new_entry = ParishLogEntry.objects.create(
            parish=parish,
            period=period,
            tab=tab,
            entry_date=entry_date,
            line_item=line_item,
            custom_expense=custom_expense,
            location=location,
            amount=amount,
            mass_count=mass_count,
            note=note,
            logged_by=request.user,
        )
        key, change = services.log_delta(new_entry)
        services.sync_logs_to_return(parish, period, request.user, deltas={key: change})
        messages.success(request, f"Logged ₦{amount:,.2f} into {period}.")
        return redirect(f"{request.path}?tab={tab}&period={period.pk}")

    today = timezone.localdate()
    mandatory_schedules = list(
        MandatoryCollectionSchedule.objects.filter(year=period.year if period else today.year)
        .select_related("line_item")
    )
    scheduled_ids = {s.line_item_id for s in mandatory_schedules}
    extra_mandatory = list(
        LineItem.objects.filter(kind=LineItem.KIND_INCOME, group="Mandatory Collections", active=True)
        .exclude(pk__in=scheduled_ids)
    )
    recent_logs = list(
        ParishLogEntry.objects.filter(parish=parish, period=period)
        .select_related("line_item", "custom_expense")[:25]
    ) if period else []

    ret = QuarterlyReturn.objects.filter(parish=parish, period=period).first() if period else None
    return render(
        request,
        "portal/log.html",
        {
            "parish": parish,
            "period": period,
            "periods": periods,
            "tab": tab,
            "today": today,
            "ret": ret,
            "collection_categories": services.LOGICAL_COLLECTION_CATEGORIES,
            "expense_lines": LineItem.objects.filter(kind=LineItem.KIND_EXPENSE, active=True),
            "custom_expenses": ParishCustomExpense.objects.filter(parish=parish, active=True).select_related("mapped_line"),
            "mandatory_schedules": mandatory_schedules,
            "extra_mandatory": extra_mandatory,
            "recent_logs": recent_logs,
            "preset_line": request.GET.get("line", ""),
        },
    )


@approved_required
@require_POST
def parish_log_delete(request, parish_id, entry_id):
    parish = get_object_or_404(Parish, pk=parish_id)
    if not can_edit_parish(request.user, parish):
        raise PermissionDenied
    entry = get_object_or_404(ParishLogEntry, pk=entry_id, parish=parish)
    ret = QuarterlyReturn.objects.filter(parish=parish, period=entry.period).first()
    if ret and not ret.is_editable:
        messages.error(request, "Cannot delete logs once the return has been submitted to Chancery.")
        return redirect("parish_log", parish_id=parish.pk)

    key, change = services.log_delta(entry, sign=-1)
    period = entry.period
    tab = entry.tab
    entry.delete()
    services.sync_logs_to_return(parish, period, request.user, deltas={key: change})
    messages.info(request, "Log entry removed and quarterly totals updated.")
    return redirect(f"/portal/parish/{parish.pk}/log/?tab={tab}&period={period.pk}")


@approved_required
@require_POST
def parish_custom_expense_create(request, parish_id):
    parish = get_object_or_404(Parish, pk=parish_id)
    if not can_edit_parish(request.user, parish):
        raise PermissionDenied
    name = (request.POST.get("name") or "").strip()[:150]
    line_id = request.POST.get("mapped_line_id")
    mapped = LineItem.objects.filter(pk=line_id, kind=LineItem.KIND_EXPENSE, active=True).first()
    if not name or not mapped:
        messages.error(request, "Provide an expense name and select a default sheet category.")
    else:
        obj, created = ParishCustomExpense.objects.get_or_create(
            parish=parish, name__iexact=name,
            defaults={"name": name, "mapped_line": mapped},
        )
        if not created:
            obj.mapped_line = mapped
            obj.active = True
            obj.save(update_fields=["mapped_line", "active"])
        messages.success(request, f"Saved custom expense '{obj.name}' mapped to {mapped.label}.")
    period_q = f"&period={request.POST['period_id']}" if request.POST.get("period_id") else ""
    return redirect(f"/portal/parish/{parish.pk}/log/?tab=expenses{period_q}")


@approved_required
def parish_reports(request, parish_id):
    parish = get_object_or_404(Parish, pk=parish_id)
    if not can_view_parish(request.user, parish):
        raise PermissionDenied
    periods = list(ReportingPeriod.objects.order_by("-year", "-quarter"))
    period = _pick_period_for_parish(request, periods)
    rollups = services.build_log_rollups(parish, period) if period else None
    ret = QuarterlyReturn.objects.filter(parish=parish, period=period).first() if period else None
    return render(
        request,
        "portal/reports.html",
        {
            "parish": parish,
            "period": period,
            "periods": periods,
            "rollups": rollups,
            "ret": ret,
        },
    )


@approved_required
@require_POST
def notifications_mark_read(request):
    PortalNotification.objects.filter(user=request.user, is_read=False).update(is_read=True)
    nxt = request.POST.get("next") or request.META.get("HTTP_REFERER") or "/portal/"
    return redirect(nxt)


@login_required
def live_status_poll(request):
    """Lightweight poll endpoint returning unread notification count & active return status."""
    unread_qs = PortalNotification.objects.filter(user=request.user, is_read=False)
    latest_obj = unread_qs.first()
    latest = None
    if latest_obj:
        latest = {
            "id": latest_obj.pk,
            "title": latest_obj.title,
            "body": latest_obj.body[:140],
            "kind": latest_obj.kind,
            "link": latest_obj.link,
        }
    return_status = None
    return_status_display = None
    rid = request.GET.get("return_id")
    if rid and rid.isdigit():
        ret = QuarterlyReturn.objects.select_related("parish").filter(pk=int(rid)).first()
        if ret and can_view_parish(request.user, ret.parish):
            return_status = ret.status
            return_status_display = ret.get_status_display()
    return JsonResponse({
        "unread_count": unread_qs.count(),
        "latest": latest,
        "return_status": return_status,
        "return_status_display": return_status_display,
    })
