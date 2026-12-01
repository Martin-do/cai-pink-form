import datetime
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from directory.access import can_edit_parish, can_submit_for_parish, can_view_parish, current_parishes
from directory.models import AccountProfile, Assignment, Deanery, Parish, Priest

User = get_user_model()


class PriestAccessAndTransferTests(TestCase):
    def setUp(self):
        self.deanery = Deanery.objects.create(name="Oke Padi", order=1)
        self.parish_a = Parish.objects.create(name="St. Mary Cathedral", deanery=self.deanery)
        self.parish_b = Parish.objects.create(name="St. Jude, Iwo Road", deanery=self.deanery)
        self.priest = Priest.objects.create(title="Fr.", full_name="Julius Akinyode")
        self.user = User.objects.create_user(username="fr.julius@example.com", email="fr.julius@example.com", password="pass12345")
        self.admin = User.objects.create_user(username="chancery@example.com", email="chancery@example.com", password="pass12345", is_staff=True)

    def test_unlinked_user_has_no_parish_access(self):
        self.assertEqual(list(current_parishes(self.user)), [])
        self.assertFalse(can_view_parish(self.user, self.parish_a))
        self.client.force_login(self.user)
        resp = self.client.get(reverse("my_dashboard"))
        self.assertRedirects(resp, reverse("pending"))

    def test_signup_and_chancery_approval_links_priest(self):
        resp = self.client.post(reverse("signup"), {
            "full_name": "Fr. Julius Akinyode",
            "email": "newpriest@example.com",
            "phone": "08012345678",
            "claimed_parish": self.parish_a.pk,
            "password1": "StrongPass!99",
            "password2": "StrongPass!99",
        }, follow=True)
        self.assertRedirects(resp, reverse("pending"))
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.wsgi_request.user.is_authenticated)
        profile = AccountProfile.objects.get(user__email="newpriest@example.com")
        self.assertEqual(profile.status, AccountProfile.STATUS_PENDING)

        self.client.force_login(self.admin)
        resp = self.client.post(reverse("signup_decide", args=[profile.pk]), {
            "action": "approve",
            f"p{profile.pk}-priest": self.priest.pk,
            f"p{profile.pk}-note": "Verified",
        })
        self.assertEqual(resp.status_code, 302)
        self.priest.refresh_from_db()
        self.assertEqual(self.priest.user, profile.user)

    def test_transfer_switches_parish_access_cleanly(self):
        today = timezone.localdate()
        self.priest.user = self.user
        self.priest.save()
        Assignment.objects.create(
            priest=self.priest, parish=self.parish_a,
            role=Assignment.ROLE_PARISH_PRIEST, start_date=today - datetime.timedelta(days=30),
        )
        self.assertEqual(list(current_parishes(self.user)), [self.parish_a])
        self.assertTrue(can_submit_for_parish(self.user, self.parish_a))
        self.assertFalse(can_view_parish(self.user, self.parish_b))

        # Chancery transfers priest to Parish B
        self.client.force_login(self.admin)
        resp = self.client.post(reverse("transfer"), {
            "priest": self.priest.pk,
            "parish": self.parish_b.pk,
            "role": Assignment.ROLE_PARISH_PRIEST,
            "start_date": today.isoformat(),
            "end_current": "on",
            "end_incumbent": "on",
            "note": "Annual postings",
        })
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(list(current_parishes(self.user)), [self.parish_b])
        self.assertFalse(can_edit_parish(self.user, self.parish_a))
        self.assertTrue(can_submit_for_parish(self.user, self.parish_b))

    def test_low_confidence_signup_not_preselected_and_approve_new_and_unlink(self):
        # Different priest sharing only first name ("Fr. Martin Olowoyeye") assigned to Parish A
        other_priest = Priest.objects.create(title="Fr.", full_name="Martin Olowoyeye")
        Assignment.objects.create(
            priest=other_priest, parish=self.parish_a,
            role=Assignment.ROLE_PARISH_PRIEST, start_date=datetime.date(2025, 1, 1),
        )
        # New signup ("Martin Jaiyeola") claims Parish B
        self.client.post(reverse("signup"), {
            "full_name": "Martin Jaiyeola",
            "email": "martinj@example.com",
            "phone": "08130597795",
            "claimed_parish": self.parish_b.pk,
            "password1": "StrongPass!99",
            "password2": "StrongPass!99",
        })
        profile = AccountProfile.objects.get(user__email="martinj@example.com")

        # 1. Pending sign-ups must NOT pre-select "Fr. Martin Olowoyeye"
        self.client.force_login(self.admin)
        resp = self.client.get(reverse("signup_list"))
        self.assertEqual(resp.status_code, 200)
        row = next(r for r in resp.context["rows"] if r["profile"].pk == profile.pk)
        self.assertIsNone(row["form"].initial.get("priest"))
        self.assertFalse(row["has_exact_match"])

        # 2. "Create New & Approve" creates Martin Jaiyeola and assigns him to claimed_parish (Parish B)
        resp = self.client.post(reverse("signup_decide", args=[profile.pk]), {"action": "approve_new"})
        self.assertEqual(resp.status_code, 302)
        profile.refresh_from_db()
        self.assertEqual(profile.status, AccountProfile.STATUS_APPROVED)
        created_priest = Priest.objects.get(user=profile.user)
        self.assertEqual(created_priest.full_name, "Martin Jaiyeola")
        self.assertEqual(list(current_parishes(profile.user)), [self.parish_b])

        # 3. "Unlink & Re-open" detaches the priest and restores Pending status
        resp = self.client.post(reverse("signup_decide", args=[profile.pk]), {"action": "unlink"})
        self.assertEqual(resp.status_code, 302)
        profile.refresh_from_db()
        created_priest.refresh_from_db()
        self.assertEqual(profile.status, AccountProfile.STATUS_PENDING)
        self.assertIsNone(created_priest.user)
        self.assertEqual(list(current_parishes(profile.user)), [])

    def test_priest_unlink_syncs_profile_and_approved_unlinked_recovery(self):
        priest = Priest.objects.create(title="Fr.", full_name="Christopher Areoye")
        Assignment.objects.create(
            priest=priest, parish=self.parish_a,
            role=Assignment.ROLE_PARISH_PRIEST, start_date=datetime.date(2025, 1, 1),
        )
        u = User.objects.create_user("chris@example.com", "chris@example.com", "pass12345")
        profile = AccountProfile.objects.create(
            user=u, name_as_listed="Fr Christopher Areoye",
            claimed_parish=self.parish_a, status=AccountProfile.STATUS_APPROVED,
        )
        priest.user = u
        priest.save()

        self.client.force_login(self.admin)
        # Approved tab must NOT show accidental "Unlink & Re-open" button
        approved_page = self.client.get(reverse("signup_list") + "?status=approved")
        self.assertEqual(approved_page.status_code, 200)
        self.assertNotContains(approved_page, "Unlink &amp; Re-open")
        self.assertNotContains(approved_page, "Unlink & Re-open")

        # Unlinking via Priest Detail keeps AccountProfile in sync (returns to Pending)
        r_unlink = self.client.post(reverse("priest_unlink", args=[priest.pk]))
        self.assertEqual(r_unlink.status_code, 302)
        priest.refresh_from_db()
        profile.refresh_from_db()
        self.assertIsNone(priest.user)
        self.assertEqual(profile.status, AccountProfile.STATUS_PENDING)

        # Simulate a broken Approved-but-unlinked row and recover cleanly via front-end Re-link Priest
        profile.status = AccountProfile.STATUS_APPROVED
        profile.save(update_fields=["status"])
        broken_page = self.client.get(reverse("signup_list") + "?status=approved")
        self.assertContains(broken_page, "Unlinked account")
        self.assertContains(broken_page, "Re-link Priest")

        r_relink = self.client.post(reverse("signup_decide", args=[profile.pk]), {
            "action": "approve",
            "return_status": "approved",
            f"p{profile.pk}-priest": priest.pk,
        })
        self.assertEqual(r_relink.status_code, 302)
        self.assertIn("status=approved", r_relink["Location"])
        priest.refresh_from_db()
        self.assertEqual(priest.user, u)
