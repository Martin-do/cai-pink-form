from django.contrib import admin

from .models import (
    Announcement,
    AuditLog,
    ExpenseEntry,
    IncomeEntry,
    LevyPayment,
    LineItem,
    MandatoryCollectionSchedule,
    ParishCustomExpense,
    ParishLogEntry,
    PaymentProof,
    PortalNotification,
    QuarterlyReturn,
    ReminderLog,
    ReportingPeriod,
)


@admin.register(LineItem)
class LineItemAdmin(admin.ModelAdmin):
    list_display = ("code", "kind", "group", "label", "order", "is_levyable", "needs_detail", "active")
    list_filter = ("kind", "is_levyable", "active", "group")
    search_fields = ("code", "label", "group")
    list_editable = ("is_levyable", "active")


@admin.register(ReportingPeriod)
class ReportingPeriodAdmin(admin.ModelAdmin):
    list_display = ("year", "quarter", "due_date", "levy_rate", "is_open")
    list_filter = ("year", "is_open")


class IncomeInline(admin.TabularInline):
    model = IncomeEntry
    extra = 0


class ExpenseInline(admin.TabularInline):
    model = ExpenseEntry
    extra = 0


@admin.register(QuarterlyReturn)
class QuarterlyReturnAdmin(admin.ModelAdmin):
    list_display = (
        "parish", "period", "status", "total_income", "total_expenditure",
        "closing_balance", "levy_due", "waiver_type", "submitted_at",
    )
    list_filter = ("period", "status", "waiver_type", "parish__deanery")
    search_fields = ("parish__name",)
    readonly_fields = ("submitted_at", "submitted_by", "accepted_at", "accepted_by")
    inlines = [IncomeInline, ExpenseInline]


@admin.register(LevyPayment)
class LevyPaymentAdmin(admin.ModelAdmin):
    list_display = ("ret", "amount", "date_paid", "method", "reference", "recorded_by")
    list_filter = ("method", "date_paid")


@admin.register(PaymentProof)
class PaymentProofAdmin(admin.ModelAdmin):
    list_display = ("ret", "amount", "date_paid", "method", "status", "uploaded_by", "reviewed_by")
    list_filter = ("status", "method", "date_paid")


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "action", "ret", "actor", "detail")
    list_filter = ("action",)
    readonly_fields = ("ret", "actor", "action", "detail", "created_at")


@admin.register(ReminderLog)
class ReminderLogAdmin(admin.ModelAdmin):
    list_display = ("sent_on", "period", "parish", "kind")
    list_filter = ("period", "kind", "sent_on")


@admin.register(MandatoryCollectionSchedule)
class MandatoryCollectionScheduleAdmin(admin.ModelAdmin):
    list_display = ("year", "line_item", "scheduled_date", "reminder_days_before", "is_published")
    list_filter = ("year", "is_published")


@admin.register(ParishCustomExpense)
class ParishCustomExpenseAdmin(admin.ModelAdmin):
    list_display = ("name", "parish", "mapped_line", "active")
    list_filter = ("active", "mapped_line")
    search_fields = ("name", "parish__name")


@admin.register(ParishLogEntry)
class ParishLogEntryAdmin(admin.ModelAdmin):
    list_display = ("entry_date", "parish", "tab", "line_item", "location", "amount", "logged_by")
    list_filter = ("tab", "period", "location")
    search_fields = ("parish__name", "note")


@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display = ("title", "audience", "deanery", "send_email", "sent_count", "created_at")
    list_filter = ("audience", "send_email")


@admin.register(PortalNotification)
class PortalNotificationAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "kind", "is_read", "created_at")
    list_filter = ("kind", "is_read")
