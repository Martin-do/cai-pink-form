import datetime
import difflib

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from returns.models import AuditLog

from .access import chancery_required, is_chancery, linked_priest
from .forms import (
    ApproveSignupForm, EndAssignmentForm, ParishForm, PriestForm, SignupForm, TransferForm,
)
from .models import AccountProfile, Assignment, Deanery, Parish, Priest


def _safe_next(request, fallback):
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return fallback


# ---------------------------------------------------------------- public
@login_required
def home(request):
    if is_chancery(request.user):
        return redirect("chancery_dashboard")
    if linked_priest(request.user) is None:
        return redirect("pending")
    return redirect("my_dashboard")


def signup(request):
    if request.user.is_authenticated:
        return redirect("home")
    form = SignupForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user, backend="directory.backends.EmailOrUsernameBackend")
        messages.success(request, "Your account has been created and is awaiting Chancery approval.")
        return redirect("pending")
    return render(request, "registration/signup.html", {"form": form})


@login_required
def pending(request):
    if is_chancery(request.user) or linked_priest(request.user):
        return redirect("home")
    profile = getattr(request.user, "profile", None)
    return render(request, "registration/pending.html", {"profile": profile})


# ---------------------------------------------------------------- chancery: sign-ups
_SIGNUP_MATCH_THRESHOLD = 0.78


def _split_title_and_name(raw_name):
    raw = (raw_name or "").strip()
    lower = raw.lower()
    for prefix, canonical in (
        ("very rev.", "Very Rev."),
        ("rev.", "Rev."),
        ("msgr.", "Msgr."),
        ("msgr ", "Msgr."),
        ("fr.", "Fr."),
        ("fr ", "Fr."),
    ):
        if lower.startswith(prefix):
            return canonical, raw[len(prefix):].strip()
    return "", raw


def _suggest_priests(name, claimed_parish=None, limit=5, priests=None):
    if priests is None:
        priests = list(
            _with_active_assignments(
                Priest.objects.filter(active=True, user__isnull=True), ["parish"]
            )
        )
    _, clean = _split_title_and_name(name)
    clean_l = clean.lower()

    def score(p):
        ratio = difflib.SequenceMatcher(None, clean_l, p.full_name.lower()).ratio()
        if claimed_parish:
            active = getattr(p, "active_assignments", None)
            if active is None:
                active = p.current_assignments()
            if any(a.parish_id == claimed_parish.pk for a in active):
                ratio += 0.10
        return min(ratio, 1.0)

    ranked = sorted(((p, score(p)) for p in priests), key=lambda item: item[1], reverse=True)
    return ranked[:limit]


@chancery_required
def signup_list(request):
    status = request.GET.get("status", AccountProfile.STATUS_PENDING)
    profiles = (
        AccountProfile.objects.filter(status=status)
        .select_related("user", "user__priest", "claimed_parish")
        .order_by("-created_at")
    )
    unlinked_qs = _with_active_assignments(
        Priest.objects.filter(active=True, user__isnull=True), ["parish"]
    ) if status in (AccountProfile.STATUS_PENDING, AccountProfile.STATUS_APPROVED) else Priest.objects.none()
    unlinked_pool = list(unlinked_qs) if status == AccountProfile.STATUS_PENDING else []
    rows = []
    for p in profiles:
        suggestions = []
        best_match = None
        if status == AccountProfile.STATUS_PENDING:
            ranked = _suggest_priests(p.name_as_listed, claimed_parish=p.claimed_parish, priests=unlinked_pool)
            suggestions = [priest for priest, _ in ranked]
            if ranked and ranked[0][1] >= _SIGNUP_MATCH_THRESHOLD:
                best_match = ranked[0][0]
        form = ApproveSignupForm(
            prefix=f"p{p.pk}",
            initial={"priest": best_match.pk} if best_match else None,
        )
        form.fields["priest"].queryset = unlinked_qs
        linked = getattr(p.user, "priest", None)
        linked_parishes = ", ".join(str(a.parish) for a in linked.current_assignments().select_related("parish")) if linked else ""
        rows.append({
            "profile": p,
            "suggestions": suggestions,
            "has_exact_match": best_match is not None,
            "form": form,
            "linked": linked,
            "linked_parishes": linked_parishes,
        })
    return render(request, "chancery/signups.html", {"rows": rows, "status": status,
                                                      "statuses": AccountProfile.STATUS_CHOICES})


@chancery_required
@require_POST
@transaction.atomic
def signup_decide(request, pk):
    profile = get_object_or_404(AccountProfile, pk=pk)
    action = request.POST.get("action")
    if action == "approve":
        form = ApproveSignupForm(request.POST, prefix=f"p{pk}")
        if not form.is_valid():
            messages.error(request, "Select a priest record to link (it must not already have an account).")
            return redirect("signup_list")
        priest = form.cleaned_data["priest"]
        priest.user = profile.user
        priest.email = priest.email or profile.user.email
        priest.phone = priest.phone or profile.phone
        priest.save()
        profile.user.is_active = True
        profile.user.save(update_fields=["is_active"])
        profile.status = AccountProfile.STATUS_APPROVED
        profile.review_note = form.cleaned_data["note"]
        AuditLog.objects.create(actor=request.user, action="account_approved",
                                detail=f"{profile.user.email} linked to {priest}")
        messages.success(request, f"{profile.user.email} approved and linked to {priest}.")
    elif action == "approve_new":
        if getattr(profile.user, "priest", None):
            messages.error(request, f"{profile.user.email} is already linked to a priest record.")
            return redirect("signup_list")
        title, full_name = _split_title_and_name(profile.name_as_listed)
        priest = Priest.objects.create(
            title=title,
            full_name=(full_name or profile.name_as_listed)[:150],
            email=profile.user.email,
            phone=profile.phone,
            user=profile.user,
            active=True,
        )
        if profile.claimed_parish:
            Assignment.objects.create(
                priest=priest,
                parish=profile.claimed_parish,
                role=Assignment.ROLE_PARISH_PRIEST,
                start_date=timezone.localdate(),
            )
        profile.user.is_active = True
        profile.user.save(update_fields=["is_active"])
        profile.status = AccountProfile.STATUS_APPROVED
        profile.review_note = (request.POST.get(f"p{pk}-note") or "")[:255]
        AuditLog.objects.create(
            actor=request.user,
            action="account_approved",
            detail=f"{profile.user.email} created and linked as {priest}"
                   + (f" ({profile.claimed_parish})" if profile.claimed_parish else ""),
        )
        messages.success(request, f"Created {priest} and approved {profile.user.email}.")
    elif action == "unlink":
        priest = getattr(profile.user, "priest", None)
        if priest:
            priest.user = None
            priest.save(update_fields=["user"])
            AuditLog.objects.create(
                actor=request.user,
                action="account_unlinked",
                detail=f"{profile.user.email} unlinked from {priest} via Sign-ups",
            )
        profile.status = AccountProfile.STATUS_PENDING
        profile.review_note = ""
        profile.reviewed_by = None
        profile.reviewed_at = None
        profile.save()
        messages.info(request, f"{profile.user.email} was unlinked and returned to Pending approval.")
        return redirect("signup_list")
    elif action == "reject":
        profile.status = AccountProfile.STATUS_REJECTED
        profile.review_note = request.POST.get("note", "")[:255]
        profile.user.is_active = False
        profile.user.save(update_fields=["is_active"])
        AuditLog.objects.create(actor=request.user, action="account_rejected",
                                detail=f"{profile.user.email}: {profile.review_note}")
        messages.info(request, f"{profile.user.email} rejected.")
    else:
        return redirect("signup_list")
    profile.reviewed_by = request.user
    profile.reviewed_at = timezone.now()
    profile.save()
    if request.POST.get("return_status") == "approved":
        from django.urls import reverse
        return redirect(f"{reverse('signup_list')}?status=approved")
    return redirect("signup_list")


# ---------------------------------------------------------------- chancery: priests
def _with_active_assignments(qs, related):
    return qs.prefetch_related(
        Prefetch("assignments", queryset=Assignment.objects.filter(Assignment.active_q())
                 .select_related(*related), to_attr="active_assignments"))


@chancery_required
def priest_list(request):
    q = request.GET.get("q", "").strip()
    priests = _with_active_assignments(Priest.objects.select_related("user"), ["parish"])
    if q:
        priests = priests.filter(Q(full_name__icontains=q) | Q(congregation__icontains=q)
                                 | Q(assignments__parish__name__icontains=q)).distinct()
    flt = request.GET.get("f", "")
    if flt == "linked":
        priests = priests.filter(user__isnull=False)
    elif flt == "unlinked":
        priests = priests.filter(user__isnull=True)
    priests = list(priests)
    if flt == "unassigned":
        priests = [p for p in priests if not p.active_assignments]
    return render(request, "chancery/priests.html", {"priests": priests, "q": q, "f": flt})


@chancery_required
def priest_detail(request, pk):
    priest = get_object_or_404(Priest, pk=pk)
    form = PriestForm(request.POST or None, instance=priest)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Priest details updated.")
        return redirect("priest_detail", pk=pk)
    return render(request, "chancery/priest_detail.html", {
        "priest": priest, "form": form,
        "assignments": priest.assignments.select_related("parish").order_by("-start_date"),
        "end_form": EndAssignmentForm(),
    })


@chancery_required
def priest_create(request):
    form = PriestForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        p = form.save()
        messages.success(request, f"{p} added.")
        return redirect("priest_detail", pk=p.pk)
    return render(request, "chancery/simple_form.html", {"form": form, "title": "Add priest"})


@chancery_required
@require_POST
@transaction.atomic
def priest_unlink(request, pk):
    priest = get_object_or_404(Priest, pk=pk)
    if priest.user:
        user = priest.user
        AuditLog.objects.create(actor=request.user, action="account_unlinked",
                                detail=f"{user.email} unlinked from {priest}")
        priest.user = None
        priest.save(update_fields=["user"])
        profile = getattr(user, "profile", None)
        if profile and profile.status == AccountProfile.STATUS_APPROVED:
            profile.status = AccountProfile.STATUS_PENDING
            profile.review_note = ""
            profile.reviewed_by = None
            profile.reviewed_at = None
            profile.save(update_fields=["status", "review_note", "reviewed_by", "reviewed_at"])
        messages.info(
            request,
            "Portal account unlinked. That login no longer has parish access and has been returned to Pending approval.",
        )
    return redirect("priest_detail", pk=pk)


@chancery_required
def transfer(request):
    form = TransferForm(request.POST or None, initial={
        "priest": request.GET.get("priest"), "parish": request.GET.get("parish")})
    if request.method == "POST" and form.is_valid():
        cd = form.cleaned_data
        start = cd["start_date"]
        day_before = start - datetime.timedelta(days=1)
        ended = []
        with transaction.atomic():
            to_end = []
            if cd["end_current"]:
                to_end += list(cd["priest"].assignments.filter(Assignment.active_q(start)))
            if cd["end_incumbent"] and cd["role"] in Assignment.HEAD_ROLES:
                to_end += list(cd["parish"].assignments.filter(
                    Assignment.active_q(start), role__in=Assignment.HEAD_ROLES).exclude(priest=cd["priest"]))
            for a in to_end:
                a.end_date = max(day_before, a.start_date)
                a.save(update_fields=["end_date"])
                ended.append(str(a))
            new = Assignment.objects.create(priest=cd["priest"], parish=cd["parish"], role=cd["role"],
                                            start_date=start, note=cd["note"])
            AuditLog.objects.create(actor=request.user, action="transfer",
                                    detail=f"New: {new} from {start}. Ended: {'; '.join(ended) or 'none'}")
        messages.success(request, f"{cd['priest']} assigned to {cd['parish']} from {start:%d %b %Y}.")
        return redirect("priest_detail", pk=cd["priest"].pk)
    return render(request, "chancery/simple_form.html", {
        "form": form, "title": "Assign / transfer a priest",
        "help": "Access to a parish's returns follows the assignment: the old parish disappears from "
                "the priest's portal when the old assignment ends, and the new parish appears "
                "from the start date. Past returns stay with the parish.",
    })


@chancery_required
@require_POST
def assignment_end(request, pk):
    a = get_object_or_404(Assignment, pk=pk)
    form = EndAssignmentForm(request.POST)
    if form.is_valid():
        end = form.cleaned_data["end_date"]
        if end < a.start_date:
            messages.error(request, "End date cannot be before the start date.")
        else:
            a.end_date = end
            a.save(update_fields=["end_date"])
            AuditLog.objects.create(actor=request.user, action="assignment_ended",
                                    detail=f"{a} ended {a.end_date}")
            messages.success(request, "Assignment ended.")
    return _safe_next(request, redirect("priest_detail", pk=a.priest_id))


# ---------------------------------------------------------------- chancery: parishes
@chancery_required
def parish_list(request):
    q = request.GET.get("q", "").strip()
    parishes = _with_active_assignments(Parish.objects.select_related("deanery"),
                                        ["priest", "priest__user"])
    if q:
        parishes = parishes.filter(name__icontains=q)
    deanery = request.GET.get("deanery", "")
    if deanery:
        parishes = parishes.filter(deanery_id=deanery)
    return render(request, "chancery/parishes.html", {
        "parishes": parishes, "q": q, "deaneries": Deanery.objects.all(), "deanery": deanery})


@chancery_required
def parish_detail(request, pk):
    parish = get_object_or_404(Parish, pk=pk)
    form = ParishForm(request.POST or None, instance=parish)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Parish updated.")
        return redirect("parish_detail", pk=pk)
    return render(request, "chancery/parish_detail.html", {
        "parish": parish, "form": form,
        "assignments": parish.assignments.select_related("priest").order_by("-start_date"),
        "returns": parish.returns.exclude(status="draft").select_related("period").order_by("-period__year", "-period__quarter"),
        "end_form": EndAssignmentForm(),
    })


@chancery_required
def parish_create(request):
    form = ParishForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        p = form.save()
        messages.success(request, f"{p} added.")
        return redirect("parish_detail", pk=p.pk)
    return render(request, "chancery/simple_form.html", {"form": form, "title": "Add parish"})
