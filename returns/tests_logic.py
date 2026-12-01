"""Independent verification of calculations, 25% levy, waivers, draft saving, submission and carry-forward."""
import datetime
import re
import tempfile
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse

from directory.models import Assignment, Deanery, Parish, Priest
from returns import services
from returns.models import (
    LevyPayment, LineItem, ParishLogEntry, PaymentProof, PortalNotification, QuarterlyReturn, ReportingPeriod,
)

User = get_user_model()
D = Decimal


class LogicBase(TestCase):
    def setUp(self):
        call_command("load_pink_sheet")
        dean = Deanery.objects.create(name="Test Deanery", order=1)
        self.parish = Parish.objects.create(name="St Test", deanery=dean)
        self.user = User.objects.create_user("pp@example.com", "pp@example.com", "pass12345")
        self.admin = User.objects.create_user("ad@example.com", "ad@example.com", "pass12345", is_staff=True)
        priest = Priest.objects.create(title="Fr.", full_name="Test Priest", user=self.user)
        Assignment.objects.create(priest=priest, parish=self.parish,
                                  role=Assignment.ROLE_PARISH_PRIEST, start_date=datetime.date(2025, 1, 1))
        self.q1 = ReportingPeriod.objects.create(year=2026, quarter=1, due_date=datetime.date(2026, 4, 30),
                                                 levy_rate=D("0.25"), is_open=True)
        self.q2 = ReportingPeriod.objects.create(year=2026, quarter=2, due_date=datetime.date(2026, 7, 30),
                                                 levy_rate=D("0.25"), is_open=True)

    def line(self, code):
        return LineItem.objects.get(code=code)


class CalculationTests(LogicBase):
    def test_totals_columns_months_and_levy(self):
        cc_c, cc_o = self.line("I02"), self.line("I03")          # levyable
        thanks = self.line("I06")                                  # levyable
        donations, epiphany = self.line("I34"), self.line("IM01")  # NOT levyable
        rent, gas = self.line("E02"), self.line("E07")
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        services.save_entries(ret, {
            "opening_balance": "5,000.00",
            f"inc-{cc_c.id}-1-c": "100000", f"inc-{cc_c.id}-2-c": "50,000.50",
            f"inc-{cc_o.id}-3-o": "20000",
            f"inc-{thanks.id}-1-c": "10000", f"inc-{thanks.id}-1-o": "5000", f"inc-{thanks.id}-1-x": "1000",
            f"inc-{donations.id}-1-c": "70000",
            f"inc-{epiphany.id}-2-c": "30000",
            f"exp-{rent.id}-1-a": "40000", f"exp-{gas.id}-3-a": "2,500.25",
        }, self.user)
        ret.refresh_from_db()
        levyable = D("100000") + D("50000.50") + D("20000") + D("16000")      # 186,000.50
        income = levyable + D("70000") + D("30000")                            # 286,000.50
        expense = D("42500.25")
        self.assertEqual(ret.levyable_income, levyable)
        self.assertEqual(ret.total_income, income)
        self.assertEqual(ret.total_expenditure, expense)
        self.assertEqual(ret.closing_balance, D("5000") + income - expense)    # 248,500.25
        self.assertEqual(ret.levy_due, D("46500.13"))                          # 46,500.125 rounds half-up like Excel
        sheet = services.build_sheet(ret)
        self.assertEqual(sheet["summary"]["levy_due"], ret.levy_due)
        self.assertEqual(sheet["month_income"][0], D("100000") + D("16000") + D("70000"))
        self.assertEqual(sheet["month_income"][1], D("50000.50") + D("30000"))
        self.assertEqual(sheet["month_income"][2], D("20000"))
        self.assertEqual(sheet["summary"]["income_columns"]["other"], D("1000"))

    def test_rounding_and_exact_quarter(self):
        cc = self.line("I02")
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        services.save_entries(ret, {f"inc-{cc.id}-1-c": "100000.33"}, self.user)
        ret.refresh_from_db()
        self.assertEqual(ret.levy_due, D("25000.08"))   # 25,000.0825 -> 25,000.08

    def test_waivers_payments_and_outstanding(self):
        cc = self.line("I02")
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        services.save_entries(ret, {f"inc-{cc.id}-1-c": "200000"}, self.user)   # levy due 50,000
        ret.refresh_from_db()
        self.assertEqual(ret.levy_due, D("50000.00"))
        self.assertEqual(ret.net_levy, D("50000.00"))

        services.set_waiver(ret, self.admin, QuarterlyReturn.WAIVER_FULL, "0", "Hardship")
        self.assertEqual((ret.waiver_amount, ret.net_levy), (D("50000.00"), D("0.00")))
        services.set_waiver(ret, self.admin, QuarterlyReturn.WAIVER_AMOUNT, "999999", "Over")
        self.assertEqual(ret.waiver_amount, D("50000.00"))                     # capped at due
        services.set_waiver(ret, self.admin, QuarterlyReturn.WAIVER_AMOUNT, "10000", "Part")
        self.assertEqual(ret.net_levy, D("40000.00"))
        services.set_waiver(ret, self.admin, QuarterlyReturn.WAIVER_PERCENT, "50", "Half")
        self.assertEqual((ret.waiver_amount, ret.net_levy), (D("25000.00"), D("25000.00")))
        with self.assertRaises(ValueError):
            services.set_waiver(ret, self.admin, QuarterlyReturn.WAIVER_PERCENT, "101", "x")
        with self.assertRaises(ValueError):
            services.set_waiver(ret, self.admin, QuarterlyReturn.WAIVER_AMOUNT, "100", "")   # reason required

        LevyPayment.objects.create(ret=ret, amount=D("10000"))
        LevyPayment.objects.create(ret=ret, amount=D("5000.50"))
        ret = QuarterlyReturn.objects.get(pk=ret.pk)
        self.assertEqual(ret.amount_paid, D("15000.50"))
        self.assertEqual(ret.levy_outstanding, D("9999.50"))

    def test_invalid_amounts_rejected_and_nothing_saved(self):
        cc = self.line("I02")
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        with self.assertRaises(ValueError):
            services.save_entries(ret, {f"inc-{cc.id}-1-c": "abc"}, self.user)
        with self.assertRaises(ValueError):
            services.save_entries(ret, {f"inc-{cc.id}-1-c": "-5"}, self.user)
        self.assertEqual(ret.income_entries.count(), 0)

    def test_clearing_a_cell_removes_the_entry(self):
        cc = self.line("I02")
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        services.save_entries(ret, {f"inc-{cc.id}-1-c": "1000"}, self.user)
        services.save_entries(ret, {f"inc-{cc.id}-1-c": ""}, self.user)
        ret.refresh_from_db()
        self.assertEqual(ret.total_income, D("0.00"))
        self.assertEqual(ret.income_entries.count(), 0)


class DraftSubmitViewTests(LogicBase):
    """Exercise the real HTTP flow a priest uses."""

    def edit_url(self, period=None):
        return reverse("return_edit", args=[self.parish.pk, (period or self.q1).pk])

    def test_draft_save_roundtrip_has_no_commas_in_inputs(self):
        cc = self.line("I02")
        self.client.force_login(self.user)
        self.client.get(self.edit_url())
        r = self.client.post(self.edit_url(), {
            "tab": "income", "action": "save", "opening_balance": "0",
            f"inc-{cc.id}-1-c": "1234567.50",
        })
        self.assertEqual(r.status_code, 302)
        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        self.assertEqual(ret.status, QuarterlyReturn.STATUS_DRAFT)
        self.assertEqual(ret.total_income, D("1234567.50"))
        html = self.client.get(self.edit_url()).content.decode()
        # number inputs must hold plain decimals; a thousands separator would blank the field and wipe data on next save
        m = re.search(r'name="inc-%d-1-c"\s+value="([^"]*)"' % cc.id, html)
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "1234567.50")
        # re-saving the page as rendered must not change anything
        self.client.post(self.edit_url(), {"tab": "income", "action": "save", "opening_balance": "0",
                                          f"inc-{cc.id}-1-c": m.group(1)})
        ret.refresh_from_db()
        self.assertEqual(ret.total_income, D("1234567.50"))

    def test_submission_rules_via_view(self):
        cc = self.line("I02")
        self.client.force_login(self.user)
        body = {"tab": "summary", "action": "submit", f"inc-{cc.id}-1-c": "100000", "opening_balance": "0"}

        # 1) before quarter end -> refused, saved as draft
        with mock.patch("returns.views.timezone.localdate", return_value=datetime.date(2026, 3, 15)):
            self.client.post(self.edit_url(), {**body, "confirm": "yes"})
        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        self.assertEqual(ret.status, QuarterlyReturn.STATUS_DRAFT)
        self.assertEqual(ret.total_income, D("100000.00"))      # draft was still saved

        # 2) after quarter end but without confirm tick -> refused
        with mock.patch("returns.views.timezone.localdate", return_value=datetime.date(2026, 4, 5)):
            self.client.post(self.edit_url(), body)
        ret.refresh_from_db()
        self.assertEqual(ret.status, QuarterlyReturn.STATUS_DRAFT)

        # 3) after quarter end with confirm -> submitted & locked
        with mock.patch("returns.views.timezone.localdate", return_value=datetime.date(2026, 4, 5)):
            r = self.client.post(self.edit_url(), {**body, "confirm": "yes"})
        ret.refresh_from_db()
        self.assertEqual(ret.status, QuarterlyReturn.STATUS_SUBMITTED)
        self.assertEqual(ret.levy_due, D("25000.00"))
        self.assertIsNotNone(ret.submitted_at)

        # 4) further edits are blocked and do not change data
        self.client.post(self.edit_url(), {"tab": "income", "action": "save", f"inc-{cc.id}-1-c": "1"})
        ret.refresh_from_db()
        self.assertEqual(ret.total_income, D("100000.00"))
        # priest cannot approve; chancery can
        self.assertEqual(ret.status, QuarterlyReturn.STATUS_SUBMITTED)
        self.client.force_login(self.admin)
        self.client.post(reverse("return_accept", args=[ret.pk]))
        ret.refresh_from_db()
        self.assertEqual(ret.status, QuarterlyReturn.STATUS_ACCEPTED)

    def test_non_head_assistant_cannot_submit(self):
        cc = self.line("I02")
        asst_user = User.objects.create_user("as@example.com", "as@example.com", "pass12345")
        asst = Priest.objects.create(title="Fr.", full_name="Assistant", user=asst_user)
        Assignment.objects.create(priest=asst, parish=self.parish,
                                  role=Assignment.ROLE_ASSISTANT, start_date=datetime.date(2025, 1, 1))
        self.client.force_login(asst_user)
        with mock.patch("returns.views.timezone.localdate", return_value=datetime.date(2026, 4, 5)):
            self.client.post(self.edit_url(), {"tab": "summary", "action": "submit", "confirm": "yes",
                                               f"inc-{cc.id}-1-c": "500", "opening_balance": "0"})
        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        self.assertEqual(ret.status, QuarterlyReturn.STATUS_DRAFT)
        self.assertEqual(ret.total_income, D("500.00"))   # draft saved, not submitted


class CarryForwardTests(LogicBase):
    def test_carry_forward_follows_submit_unlock_and_resubmit(self):
        cc, rent = self.line("I02"), self.line("E02")
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        services.save_entries(ret, {"opening_balance": "1000", f"inc-{cc.id}-1-c": "10000",
                                    f"exp-{rent.id}-1-a": "4000"}, self.user)
        services.submit_return(ret, self.user)
        q2 = services.get_or_start_return(self.parish, self.q2, self.user)
        self.assertTrue(q2.opening_balance_carried)
        self.assertEqual(q2.opening_balance, D("7000.00"))        # 1000 + 10000 - 4000

        # Unfiled previous quarter must NOT carry forward
        services.unlock_return(ret, self.admin, "Fix")
        q2 = services.get_or_start_return(self.parish, self.q2, self.user)
        self.assertFalse(q2.opening_balance_carried)

        # Resubmit with a corrected figure -> Q2 draft opening balance and closing update
        ret.refresh_from_db()
        services.save_entries(ret, {f"inc-{cc.id}-1-c": "12000"}, self.user)
        services.submit_return(ret, self.user)
        q2.refresh_from_db()
        self.assertTrue(q2.opening_balance_carried)
        self.assertEqual(q2.opening_balance, D("9000.00"))        # 1000 + 12000 - 4000
        self.assertEqual(q2.closing_balance, D("9000.00"))


class LogToSheetTests(LogicBase):
    def post_log(self, **data):
        self.client.force_login(self.user)
        base = {"tab": "collections", "period_id": self.q1.pk, "entry_date": "2026-02-10", "location": "central"}
        base.update(data)
        with mock.patch("returns.views.timezone.localdate", return_value=datetime.date(2026, 2, 10)):
            return self.client.post(reverse("parish_log", args=[self.parish.pk]), base)

    def test_logs_sum_into_sheet_and_levy_and_deletion_reverses(self):
        self.post_log(amount="30,000", collection_key="cc")
        self.post_log(amount="20,000", collection_key="cc")
        self.post_log(amount="5,000", collection_key="donations")        # not levyable
        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        self.assertEqual(ret.total_income, D("55000.00"))
        self.assertEqual(ret.levy_due, D("12500.00"))                    # only the 50,000 C.C. is levyable
        entry = ParishLogEntry.objects.get(parish=self.parish, line_item__code="I02", amount=D("30000"))
        self.client.post(reverse("parish_log_delete", args=[self.parish.pk, entry.pk]))
        ret.refresh_from_db()
        self.assertEqual(ret.total_income, D("25000.00"))     # 20,000 C.C. + 5,000 donation
        self.assertEqual(ret.levy_due, D("5000.00"))          # 25% of the remaining 20,000 C.C.

    def test_fixed_scope_lines_show_amount_in_their_visible_column(self):
        """Amounts logged against a single-location line must land in the column the Quarterly sheet displays."""
        self.post_log(amount="1,000", collection_key="harvest_children", location="outstation")   # I11 (central row)
        self.post_log(amount="2,000", collection_key="harvest_inst", location="central")           # I13 (other row)
        self.post_log(amount="3,000", collection_key="cc", location="other")                       # I02 (central row)
        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        sheet = services.build_sheet(ret)
        rows = {r["line"].code: r for rows in sheet["income_groups"].values() for r in rows}
        self.assertEqual(rows["I11"]["quarter"]["central"], D("1000.00"))
        self.assertEqual(rows["I13"]["quarter"]["other"], D("2000.00"))
        self.assertEqual(rows["I02"]["quarter"]["central"], D("3000.00"))
        self.assertEqual(ret.total_income, D("6000.00"))

    def test_manual_sheet_edit_survives_a_later_log_entry(self):
        """Priest verifies/edits the quarterly figure, then logs one more item: the edit must not be lost."""
        self.post_log(amount="50,000", collection_key="cc")
        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        cc = self.line("I02")
        services.save_entries(ret, {f"inc-{cc.id}-2-c": "60000"}, self.user)      # Feb slot: manual correction +10,000
        self.post_log(amount="5,000", collection_key="cc")
        ret.refresh_from_db()
        self.assertEqual(ret.total_income, D("65000.00"))                          # 60,000 + new 5,000

    def test_early_submission_toggle_and_rollups_expected_levy(self):
        q4 = ReportingPeriod.objects.create(
            year=2026, quarter=4, due_date=datetime.date(2027, 1, 30), levy_rate=D("0.25"), is_open=True
        )
        self.post_log(amount="80,000", collection_key="cc", period_id=q4.pk, entry_date="2026-11-15")
        self.post_log(amount="20,000", collection_key="donations", period_id=q4.pk, entry_date="2026-11-16")
        rollups = services.build_log_rollups(self.parish, q4)
        self.assertEqual(rollups["levyable_income"], D("80000.00"))
        self.assertEqual(rollups["expected_levy"], D("20000.00"))

        # Chancery enables allow_early_submission on Q4 -> priest can submit before Dec 31
        self.client.force_login(self.admin)
        self.client.post(reverse("period_toggle_early_submit", args=[q4.pk]))
        q4.refresh_from_db()
        self.assertTrue(q4.allow_early_submission)

        self.client.force_login(self.user)
        cc = self.line("I02")
        with mock.patch("returns.views.timezone.localdate", return_value=datetime.date(2026, 12, 1)):
            self.client.post(reverse("return_edit", args=[self.parish.pk, q4.pk]), {
                "tab": "summary", "action": "submit", "confirm": "yes",
                "opening_balance": "0", f"inc-{cc.id}-2-c": "80000",
            })
        q4_ret = QuarterlyReturn.objects.get(parish=self.parish, period=q4)
        self.assertEqual(q4_ret.status, QuarterlyReturn.STATUS_SUBMITTED)
        self.assertEqual(q4_ret.levy_due, D("20000.00"))

    def test_draft_autosave_endpoint_persists_and_blocks_when_submitted(self):
        self.client.force_login(self.user)
        cc = self.line("I02")
        url = reverse("return_edit", args=[self.parish.pk, self.q1.pk])
        r = self.client.post(
            url,
            {"action": "autosave", "opening_balance": "0", f"inc-{cc.id}-1-c": "120000"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        self.assertEqual(ret.total_income, D("120000.00"))
        self.assertEqual(ret.levy_due, D("30000.00"))

        services.submit_return(ret, self.user)
        r_locked = self.client.post(
            url,
            {"action": "autosave", "opening_balance": "0", f"inc-{cc.id}-1-c": "999"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(r_locked.status_code, 400)
        self.assertFalse(r_locked.json()["ok"])

    def test_mandatory_stipend_detail_live_poll_emails_and_personalized_announcements(self):
        from django.core import mail

        # Log Mandatory + Mass Stipends (with 5 Masses) and submit -> verifies email sent & detail context
        epiphany = LineItem.objects.get(code="IM01")
        with mock.patch("returns.views.timezone.localdate", return_value=datetime.date(2026, 2, 10)):
            self.client.force_login(self.user)
            self.client.post(reverse("parish_log", args=[self.parish.pk]), {
                "tab": "mandatory", "period_id": self.q1.pk, "amount": "45,000",
                "entry_date": "2026-02-01", "mandatory_line_id": epiphany.pk,
            })
            self.client.post(reverse("parish_log", args=[self.parish.pk]), {
                "tab": "stipends", "period_id": self.q1.pk, "amount": "15,000",
                "entry_date": "2026-02-05", "mass_count": "5", "note": "Requiem Masses",
            })

        ret = QuarterlyReturn.objects.get(parish=self.parish, period=self.q1)
        mail.outbox.clear()
        services.submit_return(ret, self.user)
        # Priest confirmation email + Chancery alert email
        self.assertGreaterEqual(len(mail.outbox), 2)

        # Return detail exposes mandatory & stipend breakdowns separately
        self.client.force_login(self.admin)
        detail = self.client.get(reverse("return_detail", args=[ret.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(detail.context["mandatory_total"], D("45000.00"))
        self.assertEqual(detail.context["stipend_total"], D("15000.00"))
        self.assertEqual(detail.context["stipend_mass_count"], 5)

        # Unlock return -> email + live_status_poll reflects new status for priest
        mail.outbox.clear()
        services.unlock_return(ret, self.admin, "Fix mandatory note")
        self.assertEqual(len(mail.outbox), 1)
        self.client.force_login(self.user)
        poll = self.client.get(reverse("live_status_poll") + f"?return_id={ret.pk}").json()
        self.assertEqual(poll["return_status"], QuarterlyReturn.STATUS_UNLOCKED)
        self.assertGreaterEqual(poll["unread_count"], 1)

        # Personalized broadcast targeted to selected parish only
        dean = self.parish.deanery
        other_parish = Parish.objects.create(name="St. Other", deanery=dean, email="other@example.com")
        mail.outbox.clear()
        self.client.force_login(self.admin)
        self.client.post(reverse("announcement_push"), {
            "audience": "selected",
            "parish_ids": [self.parish.pk],
            "title": "Action for {parish_name}",
            "body": "Dear {priest_name}, owing {levy_outstanding} in {period}.",
            "send_email": "on",
        })
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertIn("St Test", mail.outbox[0].subject)
        self.assertIn("Fr. Test Priest", mail.outbox[0].body)
        self.assertIn("Q2 2026", mail.outbox[0].body)

    def test_pdf_export_modern_renders_cleanly(self):
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        cc = LineItem.objects.get(code="I02")
        services.save_entries(ret, {"opening_balance": "10000", f"inc-{cc.id}-1-c": "250000"}, self.user)
        self.client.force_login(self.user)
        resp = self.client.get(reverse("return_pdf", args=[ret.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertTrue(resp.content.startswith(b"%PDF"))

    def test_payment_proof_upload_view_and_chancery_verify(self):
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        cc = LineItem.objects.get(code="I02")
        services.save_entries(ret, {"opening_balance": "0", f"inc-{cc.id}-1-c": "400000"}, self.user)
        ret.refresh_from_db()
        self.assertEqual(ret.levy_due, D("100000.00"))

        dean = self.parish.deanery
        other_parish = Parish.objects.create(name="St. Unrelated", deanery=dean)
        other_user = User.objects.create_user("otherpp@example.com", "otherpp@example.com", "pass12345")
        other_priest = Priest.objects.create(title="Fr.", full_name="Other Priest", user=other_user)
        Assignment.objects.create(
            priest=other_priest, parish=other_parish,
            role=Assignment.ROLE_PARISH_PRIEST, start_date=datetime.date(2025, 1, 1),
        )

        with tempfile.TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            self.client.force_login(self.user)
            receipt = SimpleUploadedFile("teller.pdf", b"%PDF-1.4 sample receipt", content_type="application/pdf")
            up = self.client.post(reverse("payment_proof_upload", args=[ret.pk]), {
                "file": receipt,
                "amount": "100000.00",
                "date_paid": "2026-04-15",
                "method": "transfer",
                "reference": "NIP-99881",
                "note": "Q1 transfer",
            })
            self.assertEqual(up.status_code, 302)
            proof = PaymentProof.objects.get(ret=ret)
            self.assertEqual(proof.status, PaymentProof.STATUS_PENDING)
            self.assertEqual(proof.amount, D("100000.00"))

            # Parish priest and Chancery can view file; unrelated priest gets 403
            file_url = reverse("payment_proof_file", args=[ret.pk, proof.pk])
            r_priest = self.client.get(file_url)
            self.assertEqual(r_priest.status_code, 200)
            r_priest.close()

            self.client.force_login(other_user)
            self.assertEqual(self.client.get(file_url).status_code, 403)

            self.client.force_login(self.admin)
            r_admin = self.client.get(file_url)
            self.assertEqual(r_admin.status_code, 200)
            r_admin.close()

            ver = self.client.post(reverse("payment_proof_review", args=[ret.pk, proof.pk]), {
                "action": "verify",
                "review_note": "Confirmed on Zenith statement",
            })
            self.assertEqual(ver.status_code, 302)
            proof.refresh_from_db()
            ret.refresh_from_db()
            self.assertEqual(proof.status, PaymentProof.STATUS_VERIFIED)
            self.assertIsNotNone(proof.recorded_payment)
            self.assertEqual(proof.recorded_payment.amount, D("100000.00"))
            self.assertEqual(ret.amount_paid, D("100000.00"))
            self.assertEqual(ret.levy_outstanding, D("0.00"))

    def test_payment_proof_reject_notifies_priest(self):
        ret = services.get_or_start_return(self.parish, self.q1, self.user)
        with tempfile.TemporaryDirectory() as media_dir, override_settings(MEDIA_ROOT=media_dir):
            self.client.force_login(self.user)
            receipt = SimpleUploadedFile("blurry.png", b"\x89PNG\r\n\x1a\nfake", content_type="image/png")
            self.client.post(reverse("payment_proof_upload", args=[ret.pk]), {
                "file": receipt,
                "amount": "50000.00",
                "date_paid": "2026-04-16",
                "method": "deposit",
                "reference": "DEP-123",
            })
            proof = PaymentProof.objects.get(ret=ret)
            before_count = PortalNotification.objects.filter(user=self.user).count()

            self.client.force_login(self.admin)
            rej = self.client.post(reverse("payment_proof_review", args=[ret.pk, proof.pk]), {
                "action": "reject",
                "review_note": "Teller image is unreadable; please re-upload.",
            })
            self.assertEqual(rej.status_code, 302)
            proof.refresh_from_db()
            self.assertEqual(proof.status, PaymentProof.STATUS_REJECTED)
            self.assertEqual(proof.review_note, "Teller image is unreadable; please re-upload.")
            self.assertEqual(LevyPayment.objects.filter(ret=ret).count(), 0)
            after_count = PortalNotification.objects.filter(user=self.user).count()
            self.assertEqual(after_count, before_count + 1)

    def test_chancery_dashboard_orders_latest_submissions_first_and_paginates(self):
        from django.utils import timezone

        dean = self.parish.deanery
        p_older = Parish.objects.create(name="Aa Older Parish", deanery=dean)
        p_newer = Parish.objects.create(name="Zz Newer Parish", deanery=dean)
        p_draft = Parish.objects.create(name="Mm Draft Parish", deanery=dean)
        # Create extra not-started parishes so total exceeds default per_page=15
        for idx in range(15):
            Parish.objects.create(name=f"Extra Parish {idx:02d}", deanery=dean)

        r_older = services.get_or_start_return(p_older, self.q1, self.user)
        services.submit_return(r_older, self.user)
        QuarterlyReturn.objects.filter(pk=r_older.pk).update(
            submitted_at=timezone.now() - datetime.timedelta(hours=2)
        )

        r_newer = services.get_or_start_return(p_newer, self.q1, self.user)
        services.submit_return(r_newer, self.user)
        QuarterlyReturn.objects.filter(pk=r_newer.pk).update(
            submitted_at=timezone.now() - datetime.timedelta(minutes=5)
        )

        cc = LineItem.objects.get(code="I02")
        r_draft = services.get_or_start_return(self.parish, self.q1, self.user)
        services.save_entries(r_draft, {"opening_balance": "0", f"inc-{cc.id}-1-c": "500000"}, self.user)
        services.get_or_start_return(p_draft, self.q1, self.user)

        self.client.force_login(self.admin)
        resp = self.client.get(reverse("chancery_dashboard") + f"?period={self.q1.pk}")
        self.assertEqual(resp.status_code, 200)
        ordered_names = [row["parish"].name for row in resp.context["rows"]]
        self.assertEqual(len(ordered_names), 15)
        self.assertEqual(ordered_names[:2], ["Zz Newer Parish", "Aa Older Parish"])
        self.assertEqual(resp.context["page_obj"].paginator.num_pages, 2)
        # Drafts must not appear in Chancery totals or dashboard rows
        self.assertEqual(resp.context["totals"]["income"], D("0.00"))
        self.assertEqual(resp.context["totals"]["draft"], 0)
        resp_draft_row = self.client.get(reverse("chancery_dashboard") + f"?period={self.q1.pk}&q=Mm+Draft+Parish")
        self.assertIsNone(resp_draft_row.context["rows"][0]["ret"])
        self.assertNotEqual(resp_draft_row.context["rows"][0]["state"], QuarterlyReturn.STATUS_DRAFT)
        self.assertIn(resp_draft_row.context["rows"][0]["state"], ("not_started", "overdue"))

        # Chancery cannot inspect or export an unsubmitted draft; assigned priest still can
        self.assertEqual(self.client.get(reverse("return_detail", args=[r_draft.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("return_pdf", args=[r_draft.pk])).status_code, 403)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("return_detail", args=[r_draft.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("return_pdf", args=[r_draft.pk])).status_code, 200)

        # Server-side search finds matching parish even if beyond page 1
        self.client.force_login(self.admin)
        resp_q = self.client.get(reverse("chancery_dashboard") + f"?period={self.q1.pk}&q=Extra+Parish+14")
        self.assertEqual([r["parish"].name for r in resp_q.context["rows"]], ["Extra Parish 14"])
