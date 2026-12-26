import json

from django.contrib.auth import get_user_model
from django.test import TestCase, Client

from .models import (
    Shop, ShopMembership, Table, MenuItem, Bill, Order, Payment, AuditLog
)

User = get_user_model()


def post_json(client, url, data):
    return client.post(url, json.dumps(data), content_type="application/json")


class Base(TestCase):

    def setUp(self):
        self.shop1 = Shop.objects.create(name="Shop One", slug="one")
        self.shop2 = Shop.objects.create(name="Shop Two", slug="two")

        self.t1 = Table.objects.create(shop=self.shop1, number=1)
        self.t2 = Table.objects.create(shop=self.shop2, number=1)

        self.tea1 = MenuItem.objects.create(shop=self.shop1, name="Tea", price=10, stock=20)
        self.tea2 = MenuItem.objects.create(shop=self.shop2, name="Tea", price=12, stock=20)

        self.owner1 = User.objects.create_user("owner1", password="pw12345!x")
        self.owner2 = User.objects.create_user("owner2", password="pw12345!x")
        ShopMembership.objects.create(shop=self.shop1, user=self.owner1)
        ShopMembership.objects.create(shop=self.shop2, user=self.owner2)

    def order(self, shop="one", table=1, qty=2, rid="", token="tok-12345678", item=None):
        item = item or self.tea1
        data = {"shop": shop, "table": table, "token": token,
                "items": [{"id": item.id, "qty": qty}], "pay": "cash"}
        if rid:
            data["request_id"] = rid
        return post_json(Client(), "/api/orders/", data)

    def owner_client(self, username):
        c = Client()
        self.assertTrue(c.login(username=username, password="pw12345!x"))
        return c


class CustomerOrderTests(Base):

    def test_order_reduces_stock_and_appends_to_same_bill(self):
        self.assertEqual(self.order(qty=2).status_code, 201)
        self.assertEqual(self.order(qty=3).status_code, 201)
        self.tea1.refresh_from_db()
        self.assertEqual(self.tea1.stock, 15)
        self.assertEqual(Bill.objects.filter(shop=self.shop1).count(), 1)
        self.assertEqual(Order.objects.count(), 2)
        self.assertEqual(Bill.objects.get().total, 50)

    def test_repeated_submission_creates_one_order(self):
        r1 = self.order(rid="abc-123")
        r2 = self.order(rid="abc-123")
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["duplicate"])
        self.assertEqual(Order.objects.count(), 1)
        self.tea1.refresh_from_db()
        self.assertEqual(self.tea1.stock, 18)

    def test_closed_shop_rejects_orders(self):
        self.shop1.is_open = False
        self.shop1.save()
        self.assertEqual(self.order().status_code, 403)
        self.assertEqual(Order.objects.count(), 0)

    def test_cannot_order_other_shops_item(self):
        r = self.order(shop="one", item=self.tea2)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Order.objects.count(), 0)

    def test_not_enough_stock(self):
        self.assertEqual(self.order(qty=21).status_code, 400)
        self.tea1.refresh_from_db()
        self.assertEqual(self.tea1.stock, 20)


class OwnerBillingTests(Base):

    def setUp(self):
        super().setUp()
        self.order(qty=2)
        self.bill = Bill.objects.get()
        self.o = self.owner_client("owner1")

    def pay(self, client, method):
        return post_json(client, "/staff/api/action/",
                         {"action": "pay", "id": self.bill.id, "method": method})

    def test_upi_cannot_be_confirmed_by_click(self):
        r = self.pay(self.o, "upi")
        self.assertEqual(r.status_code, 409)
        self.bill.refresh_from_db()
        self.assertIsNone(self.bill.paid_at)
        self.assertEqual(Payment.objects.count(), 0)

    def test_upi_closes_only_with_gateway_verified_payment(self):
        Payment.objects.create(shop=self.shop1, bill=self.bill, method="upi",
                               status="verified", amount=20,
                               gateway="razorpay", gateway_payment_id="pay_TEST1")
        self.assertEqual(self.pay(self.o, "upi").status_code, 200)
        self.bill.refresh_from_db()
        self.assertEqual(self.bill.method, "upi")

    def test_cash_payment_recorded_once(self):
        self.assertEqual(self.pay(self.o, "cash").status_code, 200)
        self.assertEqual(self.pay(self.o, "cash").status_code, 409)  # duplicate
        self.assertEqual(Payment.objects.filter(status="verified").count(), 1)
        self.bill.refresh_from_db()
        self.assertIsNotNone(self.bill.paid_at)
        self.assertTrue(AuditLog.objects.filter(action="bill_closed").exists())

    def test_next_order_after_payment_starts_new_bill(self):
        self.pay(self.o, "cash")
        self.order(qty=1)
        self.assertEqual(Bill.objects.filter(paid_at__isnull=True).count(), 1)
        self.assertEqual(Bill.objects.count(), 2)

    def test_other_owner_cannot_touch_bill_or_order(self):
        o2 = self.owner_client("owner2")
        self.assertEqual(self.pay(o2, "cash").status_code, 404)
        order = Order.objects.get()
        r = post_json(o2, "/staff/api/action/",
                      {"action": "order", "id": order.id, "status": "served"})
        self.assertEqual(r.status_code, 404)
        self.bill.refresh_from_db()
        self.assertIsNone(self.bill.paid_at)

    def test_other_owner_does_not_see_bill(self):
        o2 = self.owner_client("owner2")
        self.assertEqual(o2.get("/staff/api/bills/").json()["bills"], [])
        self.assertEqual(len(self.o.get("/staff/api/bills/").json()["bills"]), 1)

    def test_cancel_restores_stock_and_status_time_is_set(self):
        order = Order.objects.get()
        r = post_json(self.o, "/staff/api/action/",
                      {"action": "order", "id": order.id, "status": "cancelled"})
        self.assertEqual(r.status_code, 200)
        self.tea1.refresh_from_db()
        self.assertEqual(self.tea1.stock, 20)
        order.refresh_from_db()
        self.assertIsNotNone(order.status_changed_at)
        # original order time untouched
        self.assertIsNotNone(order.created)

    def test_anonymous_cannot_use_owner_api(self):
        c = Client()
        self.assertNotEqual(c.get("/staff/api/bills/").status_code, 200)
        self.assertNotEqual(
            post_json(c, "/staff/api/action/", {"action": "pay", "id": 1, "method": "cash"}).status_code, 200)


class PagesTests(Base):

    def test_customer_page_and_owner_pages_load(self):
        self.assertEqual(Client().get("/chaya.html").status_code, 200)
        o = self.owner_client("owner1")
        for url in ("/staff/", "/owner/", "/owner/menu/"):
            self.assertEqual(o.get(url).status_code, 200, url)


# ======================= PHASE 2 =======================
import io
import zipfile
from datetime import timedelta

from django.utils import timezone

from .models import Expense
from .services import build_report


class Phase2Base(Base):

    def paid_bill(self, shop, table, item, qty, method="cash"):
        data = {"shop": shop.slug, "table": table.number, "token": "tk-%s-%s" % (shop.id, table.number) + "xxxxxxxx",
                "items": [{"id": item.id, "qty": qty}]}
        r = post_json(Client(), "/api/orders/", data)
        assert r.status_code == 201, r.content
        bill = Bill.objects.filter(shop=shop, paid_at__isnull=True).latest("id")
        if method == "cash":
            Payment.objects.create(shop=shop, bill=bill, method="cash", status="verified", amount=bill.total)
            bill.close("cash")
        else:
            Payment.objects.create(shop=shop, bill=bill, method="upi", status="verified", amount=bill.total,
                                   gateway="razorpay", gateway_payment_id="pay_%s" % bill.id)
            bill.close("upi")
        return bill


class ReportTests(Phase2Base):

    def test_report_numbers_are_correct_and_estimate_labelled(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 3)            # 30 cash
        self.paid_bill(self.shop1, self.t1, self.tea1, 2, "upi")     # 20 upi
        self.order(qty=4)                                            # open bill, NOT a sale
        Expense.objects.create(shop=self.shop1, category="milk", amount=15, date=timezone.localdate())
        today = timezone.localdate()
        r = build_report(self.shop1, today, today)
        self.assertEqual(r["sales"]["cash"], 30)
        self.assertEqual(r["sales"]["upi_verified"], 20)
        self.assertEqual(r["sales"]["collected"], 50)
        self.assertEqual(r["orders"]["count"], 3)
        self.assertEqual(r["expenses"]["total"], 15)
        self.assertEqual(r["estimated_profit"], 35)
        self.assertIn("estimate", r["note"].lower())
        self.assertEqual(r["best_selling"][0]["name"], "Tea")
        self.assertEqual(r["best_selling"][0]["qty"], 9)

    def test_cancelled_orders_not_counted(self):
        self.order(qty=2)
        o = Order.objects.get()
        c = self.owner_client("owner1")
        post_json(c, "/staff/api/action/", {"action": "order", "id": o.id, "status": "cancelled"})
        today = timezone.localdate()
        r = build_report(self.shop1, today, today)
        self.assertEqual(r["orders"]["count"], 0)
        self.assertEqual(r["orders"]["cancelled"], 1)

    def test_least_selling_includes_zero_sale_items(self):
        MenuItem.objects.create(shop=self.shop1, name="Samosa", price=8, stock=5)
        self.paid_bill(self.shop1, self.t1, self.tea1, 1)
        today = timezone.localdate()
        r = build_report(self.shop1, today, today)
        self.assertEqual(r["least_selling"][0]["name"], "Samosa")
        self.assertEqual(r["least_selling"][0]["qty"], 0)

    def test_report_never_includes_other_shop(self):
        self.paid_bill(self.shop2, self.t2, self.tea2, 5)
        today = timezone.localdate()
        r = build_report(self.shop1, today, today)
        self.assertEqual(r["sales"]["collected"], 0)
        self.assertEqual(r["orders"]["count"], 0)

    def test_api_and_csv(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 2)
        c = self.owner_client("owner1")
        j = c.get("/owner/api/report/?range=week").json()
        self.assertEqual(j["sales"]["collected"], 20)
        self.assertEqual(len(j["daily"]), 7)
        csv_resp = c.get("/owner/api/report.csv?range=today")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("Collected sales", csv_resp.content.decode("utf-8-sig"))
        self.assertEqual(c.get("/owner/api/report/?range=custom&start=2026-02-01&end=2026-01-01").status_code, 400)
        self.assertEqual(c.get("/owner/api/report/?range=bogus").status_code, 400)


class ExpenseTests(Phase2Base):

    def setUp(self):
        super().setUp()
        self.c1 = self.owner_client("owner1")
        self.c2 = self.owner_client("owner2")
        self.today = timezone.localdate().isoformat()

    def add(self, c, **kw):
        body = {"category": "milk", "amount": 40, "date": self.today, "description": "milk"}
        body.update(kw)
        return post_json(c, "/owner/api/expenses/", body)

    def test_add_edit_delete(self):
        r = self.add(self.c1)
        self.assertEqual(r.status_code, 201)
        eid = r.json()["id"]
        r = self.c1.patch(f"/owner/api/expenses/{eid}/", json.dumps({"amount": 55}), content_type="application/json")
        self.assertEqual(r.json()["amount"], 55)
        self.assertEqual(self.c1.delete(f"/owner/api/expenses/{eid}/").status_code, 200)
        self.assertEqual(Expense.objects.count(), 0)

    def test_validation(self):
        self.assertEqual(self.add(self.c1, amount=0).status_code, 400)
        self.assertEqual(self.add(self.c1, amount="abc").status_code, 400)
        self.assertEqual(self.add(self.c1, category="gold").status_code, 400)
        future = (timezone.localdate() + timedelta(days=3)).isoformat()
        self.assertEqual(self.add(self.c1, date=future).status_code, 400)

    def test_isolation(self):
        eid = self.add(self.c1).json()["id"]
        self.assertEqual(self.c2.get("/owner/api/expenses/").json()["expenses"], [])
        self.assertEqual(self.c2.delete(f"/owner/api/expenses/{eid}/").status_code, 404)
        r = self.c2.patch(f"/owner/api/expenses/{eid}/", json.dumps({"amount": 1}), content_type="application/json")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(Expense.objects.get().amount, 40)


class TableQRTests(Phase2Base):

    def setUp(self):
        super().setUp()
        self.c1 = self.owner_client("owner1")
        self.c2 = self.owner_client("owner2")

    def test_add_duplicate_and_range(self):
        self.assertEqual(post_json(self.c1, "/owner/api/tables/", {"number": 5}).status_code, 201)
        self.assertEqual(post_json(self.c1, "/owner/api/tables/", {"number": 5}).status_code, 400)
        self.assertEqual(post_json(self.c1, "/owner/api/tables/", {"number": 0}).status_code, 400)
        # same number in another shop is fine
        self.assertEqual(post_json(self.c2, "/owner/api/tables/", {"number": 5}).status_code, 201)

    def test_remove_rules(self):
        t = Table.objects.create(shop=self.shop1, number=9)
        self.assertEqual(self.c1.delete(f"/owner/api/tables/{t.id}/").json()["deactivated"], False)  # no history
        self.order(table=1)                                           # open bill on table 1
        self.assertEqual(self.c1.delete(f"/owner/api/tables/{self.t1.id}/").status_code, 409)
        bill = Bill.objects.get()
        bill.close("cash")                                            # now only history
        r = self.c1.delete(f"/owner/api/tables/{self.t1.id}/")
        self.assertTrue(r.json()["deactivated"])
        self.t1.refresh_from_db()
        self.assertFalse(self.t1.is_active)
        # customers can no longer order from an inactive table
        self.assertEqual(self.order(table=1).status_code, 400)

    def test_cannot_renumber_occupied_table(self):
        self.order(table=1)
        r = self.c1.patch(f"/owner/api/tables/{self.t1.id}/", json.dumps({"number": 7}), content_type="application/json")
        self.assertEqual(r.status_code, 409)

    def test_qr_png_and_zip_and_isolation(self):
        r = self.c1.get(f"/owner/api/tables/{self.t1.id}/qr.png")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.content.startswith(b"\x89PNG"))
        self.assertEqual(self.c2.get(f"/owner/api/tables/{self.t1.id}/qr.png").status_code, 404)
        z = self.c1.get("/owner/api/tables/qr-all.zip")
        names = zipfile.ZipFile(io.BytesIO(z.content)).namelist()
        self.assertEqual(names, ["one-table-1.png"])

    def test_other_owner_cannot_edit_table(self):
        r = self.c2.patch(f"/owner/api/tables/{self.t1.id}/", json.dumps({"active": False}), content_type="application/json")
        self.assertEqual(r.status_code, 404)


class SettingsAndAccessTests(Phase2Base):

    def setUp(self):
        super().setUp()
        self.c1 = self.owner_client("owner1")

    def test_profile_save_and_closed_shop(self):
        r = post_json(self.c1, "/owner/api/settings/", {"name": "New Name", "address": "MG Road", "phone": "9999999999",
                                                       "opens_at": "06:30", "closes_at": "21:00", "is_open": False})
        self.assertEqual(r.status_code, 200)
        self.shop1.refresh_from_db()
        self.assertEqual(self.shop1.name, "New Name")
        self.assertFalse(self.shop1.is_open)
        self.assertEqual(self.order().status_code, 403)
        self.assertEqual(post_json(self.c1, "/owner/api/settings/", {"name": ""}).status_code, 400)
        self.assertEqual(post_json(self.c1, "/owner/api/settings/", {"name": "X", "opens_at": "99:99x"}).status_code, 400)

    def test_logo_upload_validation(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from PIL import Image
        import tempfile, shutil
        buf = io.BytesIO(); Image.new("RGB", (20, 20), "red").save(buf, "PNG")
        with self.settings(MEDIA_ROOT=tempfile.mkdtemp()):
            ok = self.c1.post("/owner/api/settings/", {"name": "Shop One", "logo": SimpleUploadedFile("evil.php", buf.getvalue())})
            self.assertEqual(ok.status_code, 200)
            self.shop1.refresh_from_db()
            self.assertTrue(self.shop1.logo.name.endswith(".png"))      # name forced, not trusted
            bad = self.c1.post("/owner/api/settings/", {"name": "Shop One", "logo": SimpleUploadedFile("a.png", b"not an image")})
            self.assertEqual(bad.status_code, 400)

    def test_password_change(self):
        r = post_json(self.c1, "/owner/api/password/", {"current": "wrong", "new": "Better#Pass2026"})
        self.assertEqual(r.status_code, 400)
        r = post_json(self.c1, "/owner/api/password/", {"current": "pw12345!x", "new": "123"})
        self.assertEqual(r.status_code, 400)
        r = post_json(self.c1, "/owner/api/password/", {"current": "pw12345!x", "new": "Better#Pass2026"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.c1.get("/owner/api/summary/").status_code, 200)   # still logged in
        self.assertTrue(Client().login(username="owner1", password="Better#Pass2026"))

    def test_staff_accounts_and_limited_access(self):
        r = post_json(self.c1, "/owner/api/staff/", {"username": "ramu", "password": "Tea#Shop2026"})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(post_json(self.c1, "/owner/api/staff/", {"username": "ramu", "password": "Tea#Shop2026"}).status_code, 400)
        staff = self.owner_client_with("ramu", "Tea#Shop2026")
        # staff may use orders + dashboard numbers (no money) ...
        self.assertEqual(staff.get("/staff/api/bills/").status_code, 200)
        s = staff.get("/owner/api/summary/").json()
        self.assertNotIn("sales_today", s)
        # ... but not reports, expenses, settings, tables API, staff management
        for url in ("/owner/api/report/?range=today", "/owner/api/expenses/", "/owner/api/settings/",
                    "/owner/api/tables/", "/owner/api/staff/"):
            self.assertEqual(staff.get(url).status_code, 403, url)
        for url in ("/owner/reports/", "/owner/expenses/", "/owner/tables/", "/owner/settings/"):
            self.assertEqual(staff.get(url).status_code, 403, url)
        # removing staff blocks their login
        mid = ShopMembership.objects.get(user__username="ramu").id
        self.assertEqual(self.c1.delete(f"/owner/api/staff/{mid}/").status_code, 200)
        self.assertFalse(Client().login(username="ramu", password="Tea#Shop2026"))

    def test_owner_cannot_remove_owner_membership(self):
        mid = ShopMembership.objects.get(user=self.owner1).id
        self.assertEqual(self.c1.delete(f"/owner/api/staff/{mid}/").status_code, 403)

    def test_cannot_manage_other_shops_staff(self):
        o2 = self.owner_client("owner2")
        post_json(o2, "/owner/api/staff/", {"username": "other", "password": "Tea#Shop2026"})
        mid = ShopMembership.objects.get(user__username="other").id
        self.assertEqual(self.c1.delete(f"/owner/api/staff/{mid}/").status_code, 404)

    def test_pages_render_for_owner(self):
        for url in ("/owner/", "/owner/reports/", "/owner/expenses/", "/owner/tables/", "/owner/settings/", "/staff/"):
            self.assertEqual(self.c1.get(url).status_code, 200, url)

    def test_anonymous_blocked_everywhere(self):
        c = Client()
        for url in ("/owner/api/summary/", "/owner/api/report/", "/owner/api/expenses/", "/owner/api/tables/",
                    "/owner/api/settings/", "/owner/api/staff/", f"/owner/api/tables/{self.t1.id}/qr.png"):
            self.assertEqual(c.get(url).status_code, 401, url)
        for url in ("/owner/reports/", "/owner/expenses/", "/owner/tables/", "/owner/settings/"):
            self.assertEqual(c.get(url).status_code, 302, url)

    def owner_client_with(self, username, password):
        c = Client()
        self.assertTrue(c.login(username=username, password=password))
        return c


class DashboardSummaryTests(Phase2Base):

    def test_summary_numbers_and_low_stock(self):
        self.tea1.stock = 20; self.tea1.low_stock_threshold = 5; self.tea1.save()
        self.paid_bill(self.shop1, self.t1, self.tea1, 16)           # 4 left -> low
        self.order(qty=1)                                           # open new order
        c = self.owner_client("owner1")
        s = c.get("/owner/api/summary/").json()
        self.assertEqual(s["sales_today"], 160)
        self.assertEqual(s["cash_today"], 160)
        self.assertEqual(s["pending_orders"], 1)
        self.assertEqual(s["open_bills"], 1)
        self.assertEqual([x["name"] for x in s["low_stock"]], ["Tea"])


class HomeRedirectTests(Base):
    def test_root_redirects(self):
        r = Client().get("/")
        self.assertEqual((r.status_code, r["Location"]), (302, "/login/"))
        r = Client().get("/?shop=one&table=1")
        self.assertEqual(r["Location"], "/chaya.html?shop=one&table=1")


class MalayalamRepairTests(TestCase):

    def test_mojibake_is_repaired_and_good_text_untouched(self):
        import importlib
        from django.apps import apps
        mod = importlib.import_module("orders.migrations.0009_repair_malayalam_text")
        good = "ചായ"
        broken = good.encode("utf-8").decode("cp437")
        self.assertNotEqual(broken, good)
        self.assertEqual(mod._repair(broken), good)       # damage reversed exactly
        self.assertEqual(mod._repair(good), good)         # healthy text unchanged
        self.assertEqual(mod._repair("Masala Chai"), "Masala Chai")
        shop = Shop.objects.create(name="S", slug="s")
        MenuItem.objects.create(shop=shop, name="Tea (%s)" % broken, price=10, stock=1)
        mod.repair(apps, None)
        self.assertEqual(MenuItem.objects.get(shop=shop).name, "Tea (ചായ)")

    def test_malayalam_roundtrips_through_order_api_and_pages(self):
        shop = Shop.objects.create(name="കട", slug="kada")
        Table.objects.create(shop=shop, number=1)
        item = MenuItem.objects.create(shop=shop, name="കടുപ്പൻ ചായ", price=10, stock=5)
        r = post_json(Client(), "/api/orders/", {"shop": "kada", "table": 1, "token": "tok-12345678",
                                                  "items": [{"id": item.id, "qty": 1}]})
        self.assertEqual(r.status_code, 201)
        self.assertEqual(Order.objects.get().items[0]["name"], "കടുപ്പൻ ചായ")
        page = Client().get("/chaya.html")
        self.assertIn("utf-8", page["Content-Type"].lower())


# ======================= PHASE 3: MAIN ADMIN + CUSTOMER PAGE =======================

class AdminBase(Phase2Base):

    def setUp(self):
        super().setUp()
        self.admin = User.objects.create_superuser("boss", password="Boss#Pass2026")
        self.a = Client()
        self.assertTrue(self.a.login(username="boss", password="Boss#Pass2026"))

    ADMIN_GET = ["/main-admin/api/overview/", "/main-admin/api/shops/", "/main-admin/api/reports/?range=today",
                 "/main-admin/api/audit/", "/main-admin/api/system/"]
    ADMIN_PAGES = ["/main-admin/", "/main-admin/shops/", "/main-admin/reports/",
                   "/main-admin/audit/", "/main-admin/system/"]


class MainAdminAccessTests(AdminBase):

    def test_owner_and_staff_and_anonymous_blocked(self):
        owner = self.owner_client("owner1")
        for url in self.ADMIN_GET:
            self.assertEqual(owner.get(url).status_code, 403, url)
            self.assertEqual(Client().get(url).status_code, 401, url)
        for url in self.ADMIN_PAGES:
            self.assertEqual(owner.get(url).status_code, 403, url)
            self.assertEqual(Client().get(url).status_code, 302, url)
        for url, body in (("/main-admin/api/shops/", {"name": "X", "owner_username": "xx1", "owner_password": "Tea#Shop2026"}),):
            self.assertEqual(post_json(owner, url, body).status_code, 403)
        self.assertEqual(post_json(owner, f"/main-admin/api/users/{self.owner2.id}/reset-password/", {}).status_code, 403)

    def test_admin_pages_and_apis_work(self):
        for url in self.ADMIN_PAGES:
            self.assertEqual(self.a.get(url).status_code, 200, url)
        for url in self.ADMIN_GET:
            self.assertEqual(self.a.get(url).status_code, 200, url)


class ShopCreationTests(AdminBase):

    def create(self, **kw):
        body = {"name": "Malabar Tea House", "owner_username": "malabar_owner", "owner_password": "Tea#Shop2026",
                "tables": 3, "starter_menu": True}
        body.update(kw)
        return post_json(self.a, "/main-admin/api/shops/", body)

    def test_create_shop_with_owner_tables_and_menu(self):
        r = self.create()
        self.assertEqual(r.status_code, 201, r.content)
        shop = Shop.objects.get(name="Malabar Tea House")
        self.assertEqual(shop.slug, "malabar-tea-house")
        self.assertEqual(shop.tables.count(), 3)
        self.assertEqual(shop.menu_items.count(), 11)
        self.assertTrue(all(m.stock == 0 for m in shop.menu_items.all()))
        self.assertTrue(shop.menu_items.filter(name__contains="കടുപ്പൻ").exists())      # Malayalam intact
        self.assertEqual(ShopMembership.objects.get(shop=shop).role, "owner")
        self.assertIn("chaya.html?shop=malabar-tea-house&table=1", r.json()["customer_link"])
        self.assertTrue(AuditLog.objects.filter(action="shop_created").exists())

    def test_new_owner_sees_only_own_shop_and_old_shops_untouched(self):
        self.create()
        before = list(MenuItem.objects.filter(shop=self.shop1).values_list("id", "name", "stock"))
        c = Client(); self.assertTrue(c.login(username="malabar_owner", password="Tea#Shop2026"))
        self.assertEqual(c.get("/owner/api/tables/").json()["tables"].__len__(), 3)
        self.assertEqual(c.get("/staff/api/bills/").json()["bills"], [])
        self.assertEqual(list(MenuItem.objects.filter(shop=self.shop1).values_list("id", "name", "stock")), before)
        # the new owner cannot touch shop one's table
        self.assertEqual(c.delete(f"/owner/api/tables/{self.t1.id}/").status_code, 404)

    def test_validation_and_duplicates(self):
        self.assertEqual(self.create(name="").status_code, 400)
        self.assertEqual(self.create(owner_password="123").status_code, 400)
        self.assertEqual(self.create(owner_username="a b").status_code, 400)
        self.assertEqual(self.create(owner_username="owner1").status_code, 400)       # taken
        self.assertEqual(self.create(tables=500).status_code, 400)
        self.assertEqual(self.create().status_code, 201)
        r = self.create(owner_username="second_owner")                                 # same shop name again
        self.assertEqual(r.status_code, 201)
        self.assertEqual(sorted(Shop.objects.filter(name="Malabar Tea House").values_list("slug", flat=True)),
                         ["malabar-tea-house", "malabar-tea-house-1"])

    def test_two_new_shops_do_not_mix_orders(self):
        self.create()
        self.create(name="Calicut Chai", owner_username="calicut_owner")
        s1, s2 = Shop.objects.get(slug="malabar-tea-house"), Shop.objects.get(slug="calicut-chai")
        i1 = s1.menu_items.first(); i1.stock = 10; i1.save()
        r = post_json(Client(), "/api/orders/", {"shop": "malabar-tea-house", "table": 1, "token": "tok-12345678",
                                                  "items": [{"id": i1.id, "qty": 1}]})
        self.assertEqual(r.status_code, 201)
        c2 = Client(); c2.login(username="calicut_owner", password="Tea#Shop2026")
        self.assertEqual(c2.get("/staff/api/bills/").json()["bills"], [])
        c1 = Client(); c1.login(username="malabar_owner", password="Tea#Shop2026")
        self.assertEqual(len(c1.get("/staff/api/bills/").json()["bills"]), 1)


class ShopControlTests(AdminBase):

    def test_deactivate_blocks_customers_and_owner_then_reactivate(self):
        r = self.a.patch(f"/main-admin/api/shops/{self.shop1.id}/", json.dumps({"active": False}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.order().status_code, 404)                                # customers cannot order
        o = self.owner_client("owner1")
        self.assertEqual(o.get("/owner/api/summary/").status_code, 403)                # owner locked out
        self.assertEqual(self.owner_client("owner2").get("/owner/api/summary/").status_code, 200)  # others fine
        self.a.patch(f"/main-admin/api/shops/{self.shop1.id}/", json.dumps({"active": True}), content_type="application/json")
        self.assertEqual(self.order().status_code, 201)
        self.assertEqual(Order.objects.count(), 1)                                     # data was kept

    def test_edit_shop_details(self):
        r = self.a.patch(f"/main-admin/api/shops/{self.shop1.id}/",
                         json.dumps({"name": "Renamed", "address": "MG Road", "phone": "9876543210"}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.shop1.refresh_from_db()
        self.assertEqual((self.shop1.name, self.shop1.address), ("Renamed", "MG Road"))
        self.assertEqual(self.a.patch(f"/main-admin/api/shops/{self.shop1.id}/", json.dumps({"name": ""}),
                                      content_type="application/json").status_code, 400)

    def test_reset_password_and_disable_account(self):
        r = post_json(self.a, f"/main-admin/api/users/{self.owner1.id}/reset-password/", {})
        self.assertEqual(r.status_code, 200)
        temp = r.json()["temporary_password"]
        self.assertGreaterEqual(len(temp), 8)
        self.assertFalse(Client().login(username="owner1", password="pw12345!x"))      # old one dead
        self.assertTrue(Client().login(username="owner1", password=temp))
        self.a.patch(f"/main-admin/api/users/{self.owner1.id}/", json.dumps({"active": False}), content_type="application/json")
        self.assertFalse(Client().login(username="owner1", password=temp))
        self.assertTrue(AuditLog.objects.filter(action="password_reset_by_admin").exists())
        # a superuser account can never be reset/disabled through this API
        self.assertEqual(post_json(self.a, f"/main-admin/api/users/{self.admin.id}/reset-password/", {}).status_code, 404)
        self.assertEqual(self.a.patch(f"/main-admin/api/users/{self.admin.id}/", json.dumps({"active": False}),
                                      content_type="application/json").status_code, 404)

    def test_add_extra_account_to_shop(self):
        r = post_json(self.a, f"/main-admin/api/shops/{self.shop1.id}/accounts/",
                      {"username": "cashier1", "password": "Tea#Shop2026", "role": "staff"})
        self.assertEqual(r.status_code, 201)
        m = ShopMembership.objects.get(user__username="cashier1")
        self.assertEqual((m.shop_id, m.role), (self.shop1.id, "staff"))


class AdminReportTests(AdminBase):

    def test_comparison_totals_ranking_and_csv(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 3)            # 30
        self.paid_bill(self.shop2, self.t2, self.tea2, 5)            # 60
        j = self.a.get("/main-admin/api/reports/?range=today").json()
        names = [s["shop"] for s in j["shops"]]
        self.assertEqual(names[0], "Shop Two")
        self.assertEqual(j["shops"][0]["rank"], 1)
        self.assertEqual(j["totals"]["sales"], 90)
        self.assertEqual(j["top_shop"], "Shop Two")
        o = self.a.get("/main-admin/api/overview/").json()
        self.assertEqual(o["total_shops"], Shop.objects.count())
        self.assertEqual(o["sales_today"], 90)
        self.assertEqual(o["total_sales"], 90)
        csv_text = self.a.get("/main-admin/api/reports.csv?range=today").content.decode("utf-8-sig")
        self.assertIn("TOTAL", csv_text)
        self.assertEqual(self.a.get("/main-admin/api/reports/?range=custom&start=bad&end=bad").status_code, 400)


class AdminSystemTests(AdminBase):

    def test_audit_filter_and_system_status(self):
        c = self.owner_client("owner1")
        post_json(c, "/owner/api/tables/", {"number": 7})
        post_json(self.owner_client("owner2"), "/owner/api/tables/", {"number": 8})
        logs = self.a.get("/main-admin/api/audit/").json()["logs"]
        self.assertTrue({"table_added"} <= {l["action"] for l in logs})
        only1 = self.a.get(f"/main-admin/api/audit/?shop={self.shop1.id}").json()["logs"]
        self.assertTrue(all(l["shop"] == "Shop One" for l in only1))
        self.assertEqual(self.a.get("/main-admin/api/audit/?shop=abc").json()["logs"], [])
        s = self.a.get("/main-admin/api/system/").json()
        self.assertTrue(s["database_ok"])
        self.assertEqual(s["counts"]["shops"], Shop.objects.count())

    def test_backup_creates_real_copy(self):
        import shutil, sqlite3, tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from unittest import mock
        from . import admin_views

        tmp = Path(tempfile.mkdtemp())
        db = tmp / "live.sqlite3"
        con = sqlite3.connect(db)
        con.execute("create table t (x text)")
        con.execute("insert into t values ('ചായ')")
        con.commit(); con.close()
        fake = SimpleNamespace(
            DATABASES={"default": {"NAME": str(db), "ENGINE": "django.db.backends.sqlite3"}},
            BASE_DIR=tmp,
        )
        with mock.patch.object(admin_views, "settings", fake):
            target = admin_views.make_backup()
        self.assertTrue(target.is_file())
        self.assertEqual(target.parent.name, "backups")
        self.assertEqual(sqlite3.connect(target).execute("select x from t").fetchone()[0], "ചായ")
        shutil.rmtree(tmp, ignore_errors=True)

    def test_backup_endpoint_fails_cleanly_without_file_db(self):
        r = post_json(self.a, "/main-admin/api/backup/", {})
        self.assertEqual(r.status_code, 500)          # in-memory test DB: clear error, no hang
        self.assertIn("error", r.json())


class CustomerPageFeatureTests(Base):

    def test_menu_api_has_shop_info_and_shows_unavailable(self):
        self.tea1.stock = 0; self.tea1.save()
        j = Client().get("/api/menu/?shop=one").json()
        self.assertEqual(j["shop_name"], "Shop One")
        self.assertTrue(j["shop_open"])
        item = [m for m in j["menu"] if m["name"] == "Tea"][0]
        self.assertFalse(item["available"])                 # still LISTED, flagged unavailable

    def test_my_orders_only_for_this_phones_token(self):
        self.order(qty=2, token="phone-aaaa1111")
        self.order(qty=1, token="phone-bbbb2222")
        c = Client()
        a = c.get("/api/my-orders/?shop=one&table=1&token=phone-aaaa1111").json()
        self.assertEqual(len(a["orders"]), 1)
        self.assertEqual(a["orders"][0]["items"][0]["qty"], 2)
        self.assertEqual(a["orders"][0]["status"], "new")
        self.assertEqual(a["bill_total"], 20)
        self.assertEqual(c.get("/api/my-orders/?shop=one&table=1&token=wrong-token-1").json()["orders"], [])
        self.assertEqual(c.get("/api/my-orders/?shop=one&table=1&token=short").status_code, 404)
        self.assertEqual(c.get("/api/my-orders/?shop=two&table=1&token=phone-aaaa1111").json()["orders"], [])

    def test_blank_categories_get_filled(self):
        import importlib
        from django.apps import apps
        mod = importlib.import_module("orders.migrations.0010_fill_blank_menu_categories")
        shop = Shop.objects.create(name="C", slug="c")
        a = MenuItem.objects.create(shop=shop, name="Inji Chaya", category="", price=1, stock=1)
        b = MenuItem.objects.create(shop=shop, name="Samosa", category="", price=1, stock=1)
        c = MenuItem.objects.create(shop=shop, name="Juice", category="Drinks", price=1, stock=1)
        mod.fill(apps, None)
        for m in (a, b, c): m.refresh_from_db()
        self.assertEqual((a.category, b.category, c.category), ("Chaya", "Snacks", "Drinks"))


# ======================= PHASE 4: AI ASSISTANT =======================
from . import assistant as bot


def texts(result, kind=None):
    return "\n".join(b["text"] for b in result["blocks"] if kind is None or b["type"] == kind)


class AssistantBase(Phase2Base):

    def ask(self, shop, message):
        return bot.answer(shop, message)

    def seed_history(self, shop, table, item, per_day, days=8):
        """Create `days` past days of paid orders (per_day cups each) with REAL back-dated timestamps."""
        now = timezone.now()
        for back in range(1, days + 1):
            when = now - timedelta(days=back)
            b = Bill.objects.create(shop=shop, table=table, token="hist-%02d-xxxxxxxx" % back)
            o = Order.objects.create(bill=b, items=[{"id": item.id, "name": item.name, "qty": per_day, "price": item.price}],
                                     total=per_day * item.price, stock_deducted=True)
            Order.objects.filter(id=o.id).update(created=when)
            Bill.objects.filter(id=b.id).update(created=when) if hasattr(b, "created") else None
            Bill.objects.filter(id=b.id).update(paid_at=when, method="cash")


class AssistantLanguageTests(AssistantBase):

    def test_language_detection(self):
        self.assertEqual(bot.detect_language("ഇന്ന് എത്ര രൂപയുടെ കച്ചവടം നടന്നു?"), "ml")
        self.assertEqual(bot.detect_language("innu ethra roopa kachavadam"), "ml")
        self.assertEqual(bot.detect_language("How much did we sell today?"), "en")

    def test_indian_money_format(self):
        self.assertEqual(bot.inr(0), "₹0")
        self.assertEqual(bot.inr(1200), "₹1,200")
        self.assertEqual(bot.inr(123456), "₹1,23,456")
        self.assertEqual(bot.inr(-500), "-₹500")


class AssistantFactsTests(AssistantBase):

    def test_todays_sales_exact_in_malayalam_english_manglish(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 3)             # 30 cash
        self.paid_bill(self.shop1, self.t1, self.tea1, 2, "upi")      # 20 upi
        for q in ("ഇന്ന് എത്ര രൂപയുടെ കച്ചവടം നടന്നു?", "How much did we sell today?", "innu ethra roopa kachavadam"):
            r = self.ask(self.shop1, q)
            facts = texts(r, "fact")
            self.assertIn("₹50", facts, q)
            self.assertIn("₹30", facts, q)
            self.assertIn("₹20", facts, q)
        self.assertEqual(self.ask(self.shop1, "ഇന്ന് എത്ര രൂപയുടെ കച്ചവടം നടന്നു?")["lang"], "ml")
        self.assertEqual(self.ask(self.shop1, "How much did we sell today?")["lang"], "en")

    def test_open_bills_not_counted_as_sales(self):
        self.order(qty=5)                                              # open, unpaid
        r = self.ask(self.shop1, "How much did we sell today?")
        self.assertIn("₹0", texts(r, "fact"))
        self.assertIn("open bill", texts(r, "fact"))

    def test_no_sales_says_so_instead_of_inventing(self):
        r = self.ask(self.shop1, "ഇന്ന് എത്ര രൂപയുടെ കച്ചവടം നടന്നു?")
        self.assertIn("ഇല്ല", texts(r, "fact"))
        self.assertNotIn("₹1", texts(r, "fact").replace("₹0", ""))

    def test_best_and_least_selling(self):
        samosa = MenuItem.objects.create(shop=self.shop1, name="Samosa", category="Snacks", price=12, stock=50)
        self.tea1.category = "Chaya"; self.tea1.save()
        self.paid_bill(self.shop1, self.t1, self.tea1, 7)
        self.paid_bill(self.shop1, self.t1, samosa, 2)
        best = texts(self.ask(self.shop1, "Which tea sold the most today?"), "fact")
        self.assertIn("Tea: 7", best)
        self.assertNotIn("Samosa", best)                               # category filter: only tea
        least = texts(self.ask(self.shop1, "which item sold the least today"), "fact")
        self.assertTrue(least.index("Samosa") < least.index("Tea"))
        ml = texts(self.ask(self.shop1, "ഇന്ന് ഏറ്റവും കൂടുതൽ വിറ്റ ചായ ഏതാണ്?"), "fact")
        self.assertIn("Tea: 7", ml)

    def test_stock_low_and_single_item(self):
        self.tea1.stock = 3; self.tea1.low_stock_threshold = 5; self.tea1.save()
        low = texts(self.ask(self.shop1, "ഏത് സാധനമാണ് സ്റ്റോക്ക് തീരാറായത്?"), "fact")
        self.assertIn("Tea", low)
        self.assertIn("3", low)
        one = texts(self.ask(self.shop1, "tea stock"), "fact")
        self.assertIn("3 ", one)
        self.tea1.stock = 50; self.tea1.save()
        self.assertIn("No item is low", texts(self.ask(self.shop1, "which items are running low stock"), "fact"))

    def test_expenses_and_profit_are_labelled_estimate(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 10)             # 100
        Expense.objects.create(shop=self.shop1, category="milk", amount=40, date=timezone.localdate())
        e = texts(self.ask(self.shop1, "ഇന്ന് എത്ര രൂപ ചെലവായി?"), "fact")
        self.assertIn("₹40", e)
        self.assertIn("പാൽ", e)
        p = self.ask(self.shop1, "What is my profit?")
        self.assertIn("₹60", texts(p, "fact"))
        self.assertIn("estimate", texts(p, "note").lower())
        self.assertEqual(texts(p, "suggestion"), "")                   # expenses exist -> no nagging

    def test_closing_summary(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 4)
        self.order(qty=1)                                              # unpaid bill left open
        r = self.ask(self.shop1, "ഇന്നത്തെ ക്ലോസിങ് സമ്മറി")
        self.assertIn("₹40", texts(r, "fact"))
        self.assertIn("1", texts(r, "fact"))
        self.assertIn("ക്ലോസ് ചെയ്യുക", texts(r, "suggestion"))      # reminds to close open bill

    def test_week_scope_compares_with_previous_period(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 3)
        r = self.ask(self.shop1, "ഈ ആഴ്ചയിലെ കച്ചവടം എങ്ങനെയുണ്ട്?")
        self.assertIn("₹30", texts(r, "fact"))
        self.assertIn("കഴിഞ്ഞ 7 ദിവസം", texts(r, "fact"))


class AssistantIsolationTests(AssistantBase):

    def test_assistant_never_reports_another_shops_numbers(self):
        self.tea2.stock = 100; self.tea2.save()
        self.paid_bill(self.shop2, self.t2, self.tea2, 50)            # shop two sells 600
        r1 = self.ask(self.shop1, "How much did we sell today?")
        self.assertNotIn("600", texts(r1))
        self.assertIn("no orders or sales", texts(r1, "fact").lower())
        r2 = self.ask(self.shop2, "How much did we sell today?")
        self.assertIn("₹600", texts(r2, "fact"))
        # same for stock and ranking
        self.assertNotIn("Tea: 50", texts(self.ask(self.shop1, "which item sold the most today")))

    def test_endpoint_uses_logged_in_owners_shop_only(self):
        self.tea2.stock = 100; self.tea2.save()
        self.paid_bill(self.shop2, self.t2, self.tea2, 50)
        c1, c2 = self.owner_client("owner1"), self.owner_client("owner2")
        j1 = post_json(c1, "/owner/api/assistant/", {"message": "How much did we sell today?"}).json()
        j2 = post_json(c2, "/owner/api/assistant/", {"message": "How much did we sell today?"}).json()
        self.assertNotIn("600", texts(j1))
        self.assertIn("₹600", texts(j2, "fact"))
        # a shop id in the request is ignored
        j = post_json(c1, "/owner/api/assistant/", {"message": "sales today", "shop": self.shop2.id, "shop_id": self.shop2.id}).json()
        self.assertNotIn("600", texts(j))

    def test_staff_and_anonymous_cannot_use_assistant(self):
        post_json(self.owner_client("owner1"), "/owner/api/staff/", {"username": "ramu", "password": "Tea#Shop2026"})
        s = Client(); s.login(username="ramu", password="Tea#Shop2026")
        self.assertEqual(post_json(s, "/owner/api/assistant/", {"message": "sales"}).status_code, 403)
        self.assertEqual(post_json(Client(), "/owner/api/assistant/", {"message": "sales"}).status_code, 401)

    def test_input_validation(self):
        c = self.owner_client("owner1")
        self.assertEqual(post_json(c, "/owner/api/assistant/", {"message": "x" * 301}).status_code, 400)
        self.assertEqual(post_json(c, "/owner/api/assistant/", {"message": 123}).status_code, 400)
        self.assertEqual(c.get("/owner/api/assistant/").status_code, 405)
        r = post_json(c, "/owner/api/assistant/", {"message": "<script>alert(1)</script>"}).json()
        self.assertIn("blocks", r)                                     # answered safely (fallback), no crash


class AssistantSuggestionsTests(AssistantBase):

    def test_not_enough_history_is_stated_not_guessed(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 3)              # only today
        for q in ("നാളെ എത്ര പാൽ വാങ്ങണം?", "How many teas should I make tomorrow?", "what to buy tomorrow"):
            r = self.ask(self.shop1, q)
            self.assertEqual(texts(r, "suggestion"), "", q)            # no made-up suggestion
            self.assertIn("note", [b["type"] for b in r["blocks"]], q)

    def test_forecast_uses_history_and_is_marked_suggestion(self):
        self.tea1.category = "Chaya"; self.tea1.stock = 5; self.tea1.save()
        self.seed_history(self.shop1, self.t1, self.tea1, per_day=20)
        r = self.ask(self.shop1, "How many teas should I make tomorrow?")
        s = texts(r, "suggestion")
        self.assertIn("Tea: ≈ 22", s)                                  # 20/day + 10% buffer
        self.assertEqual(texts(r, "fact"), "")                         # estimates never posed as records
        buy = texts(self.ask(self.shop1, "what should I buy for tomorrow"), "suggestion")
        self.assertIn("need ≈ 22", buy)
        self.assertIn("prepare 17 more", buy)                          # 22 needed - 5 in stock

    def test_milk_needs_the_ml_setting_then_computes(self):
        self.tea1.category = "Chaya"; self.tea1.save()
        self.seed_history(self.shop1, self.t1, self.tea1, per_day=20)
        r = self.ask(self.shop1, "നാളെ എത്ര പാൽ വാങ്ങണം?")
        self.assertIn("22", texts(r, "suggestion"))
        self.assertIn("Settings", texts(r, "note"))                    # asks for milk-per-cup first
        self.assertNotIn("ലിറ്റർ പാൽ വാങ്ങാം", texts(r))
        self.shop1.milk_ml_per_tea = 80; self.shop1.save()
        r = self.ask(self.shop1, "നാളെ എത്ര പാൽ വാങ്ങണം?")
        self.assertIn("2 ലിറ്റർ", texts(r, "suggestion"))              # 22*80=1760ml -> rounded UP to 2 L

    def test_sulaimani_and_snacks_excluded_from_milk(self):
        sul = MenuItem.objects.create(shop=self.shop1, name="Sulaimani (സുലൈമാനി)", category="Chaya", price=15, stock=9)
        self.seed_history(self.shop1, self.t1, sul, per_day=30)
        r = self.ask(self.shop1, "how much milk for tomorrow")
        self.assertIn("no tea sales", texts(r, "note").lower())

    def test_wastage_hints_marked_as_estimates(self):
        dead = MenuItem.objects.create(shop=self.shop1, name="Unnakaya", category="Snacks", price=15, stock=12)
        self.seed_history(self.shop1, self.t1, self.tea1, per_day=5)
        r = self.ask(self.shop1, "how can I reduce wastage")
        self.assertIn("Unnakaya", texts(r, "suggestion"))
        self.assertIn("not recorded", texts(r, "note"))

    def test_improve_needs_data_then_flags_problems(self):
        r = self.ask(self.shop1, "business improvement suggestions")
        self.assertEqual(texts(r, "suggestion"), "")
        self.assertIn("Not enough data", texts(r, "note"))


class AssistantFallbackTests(AssistantBase):

    def test_unknown_question_is_not_answered_with_numbers(self):
        self.paid_bill(self.shop1, self.t1, self.tea1, 3)
        r = self.ask(self.shop1, "what is the meaning of life")
        self.assertEqual([b["type"] for b in r["blocks"]], ["note"])
        self.assertNotIn("₹30", texts(r))
        self.assertIn("did not understand", texts(r))
        self.assertIn("മനസ്സിലായില്ല", texts(self.ask(self.shop1, "പൂച്ച കറുത്തതാണ്")))

    def test_help_and_empty(self):
        self.assertIn("നമസ്കാരം", texts(self.ask(self.shop1, "ഹലോ")))
        self.assertIn("Hello", texts(self.ask(self.shop1, "hi")))
        self.assertIn("How much did we sell today", texts(self.ask(self.shop1, "")))


class AssistantPagesTests(AssistantBase):

    def test_dashboard_has_cartoon_and_chat_only_for_owner(self):
        owner = self.owner_client("owner1").get("/owner/").content.decode()
        self.assertIn('id="chayaChar"', owner)
        self.assertIn('id="chatInput"', owner)
        self.assertIn('stop-color="#d98a2b"', owner)                   # same gradient as the customer page cartoon
        post_json(self.owner_client("owner1"), "/owner/api/staff/", {"username": "ramu", "password": "Tea#Shop2026"})
        s = Client(); s.login(username="ramu", password="Tea#Shop2026")
        staff_page = s.get("/owner/").content.decode()
        self.assertNotIn('id="chatInput"', staff_page)

    def test_cartoon_is_the_same_drawing_as_customer_page(self):
        import re
        customer = open("frontend/chaya.html", encoding="utf-8").read()
        partial = open("orders/templates/orders/_chaya_character.html", encoding="utf-8").read()
        drawing = re.search(r'<svg class="bd".*?</svg>', customer, re.S).group(0)
        self.assertIn(drawing, partial)                               # byte-for-byte the same character

    def test_milk_setting_validation(self):
        c = self.owner_client("owner1")
        ok = post_json(c, "/owner/api/settings/", {"name": "Shop One", "milk_ml_per_tea": 80})
        self.assertEqual(ok.json()["milk_ml_per_tea"], 80)
        self.assertEqual(post_json(c, "/owner/api/settings/", {"name": "Shop One", "milk_ml_per_tea": 5000}).status_code, 400)
        self.assertEqual(post_json(c, "/owner/api/settings/", {"name": "Shop One", "milk_ml_per_tea": "abc"}).status_code, 400)
        self.assertEqual(post_json(c, "/owner/api/settings/", {"name": "Shop One", "milk_ml_per_tea": ""}).json()["milk_ml_per_tea"], "")


# ======================= PHASE 5: CUSTOMER TABLE CHAT =======================
from .models import ChatBan, ChatMessage, ChatPresence, ChatReport, ChatThread
from . import chat_views as chat


class ChatBase(Phase2Base):

    def setUp(self):
        super().setUp()
        self.shop1.chat_enabled = True
        self.shop1.save()
        self.tables = {1: self.t1}
        for n in range(2, 7):
            self.tables[n] = Table.objects.create(shop=self.shop1, number=n)

    def hdr(self, token):
        return {"HTTP_X_CHAT_TOKEN": token}

    def call(self, method, path, token, data=None, shop="one", **extra):
        c = Client()
        if method == "GET":
            q = {"shop": shop, **(data or {})}
            return c.get(path, q, **self.hdr(token), **extra)
        body = {"shop": shop, **(data or {})}
        return c.post(path, json.dumps(body), content_type="application/json", **self.hdr(token))

    def join(self, token, table, group, visible=True, shop="one"):
        return self.call("POST", "/api/chat/join/", token,
                         {"table": table, "group": group, "visible": visible}, shop=shop)

    def state(self, token, table=1):
        return self.call("GET", "/api/chat/state/", token, {"table": table}).json()

    def request_chat(self, token, peer_id):
        return self.call("POST", "/api/chat/request/", token, {"peer": peer_id})

    def respond(self, token, thread, action):
        return self.call("POST", "/api/chat/respond/", token, {"thread": thread, "action": action})

    def send(self, token, thread, text="hi"):
        return self.call("POST", "/api/chat/send/", token, {"thread": thread, "text": text})

    def presence_id(self, token):
        return ChatPresence.objects.get(token=token).id

    def start_chat(self, ta="tokenAAAA1", tb="tokenBBBB2", ga="friends", gb="friends", table_a=1, table_b=2):
        self.join(ta, table_a, ga)
        self.join(tb, table_b, gb)
        r = self.request_chat(ta, self.presence_id(tb))
        self.assertEqual(r.status_code, 201, r.content)
        thread = r.json()["thread"]
        self.assertEqual(self.respond(tb, thread, "accept").status_code, 200)
        return thread


class ChatSwitchTests(ChatBase):

    def test_chat_is_off_by_default_and_for_other_shops(self):
        self.assertEqual(Shop.objects.create(name="N", slug="n").chat_enabled, False)
        r = self.call("GET", "/api/chat/state/", "tokenAAAA1", {"table": 1}, shop="two")
        self.assertEqual(r.json(), {"enabled": False})
        self.assertEqual(self.join("tokenAAAA1", 1, "friends", shop="two").status_code, 403)
        self.assertEqual(ChatPresence.objects.count(), 0)

    def test_menu_api_tells_page_chat_flag(self):
        self.assertTrue(Client().get("/api/menu/?shop=one").json()["chat_enabled"])
        self.assertFalse(Client().get("/api/menu/?shop=two").json()["chat_enabled"])

    def test_token_required_and_inactive_table_rejected(self):
        self.assertEqual(self.call("GET", "/api/chat/state/", "x", {"table": 1}).status_code, 401)
        self.assertEqual(self.join("tokenAAAA1", 99, "friends").status_code, 404)
        self.assertEqual(self.join("tokenAAAA1", 1, "boss").status_code, 400)


class ChatGroupRuleTests(ChatBase):

    def test_family_only_sees_family_and_others_never_see_family(self):
        self.join("famTOKEN01", 1, "family")
        self.join("famTOKEN02", 2, "family")
        self.join("friTOKEN03", 3, "friends")
        self.join("sinTOKEN04", 4, "single")
        fam = self.state("famTOKEN01")
        self.assertEqual([t["table"] for t in fam["tables"]], [2])
        self.assertEqual(fam["tables"][0]["group"], "family")
        fri = self.state("friTOKEN03", 3)
        self.assertEqual([t["table"] for t in fri["tables"]], [4])      # sees single, NOT family
        sin = self.state("sinTOKEN04", 4)
        self.assertEqual([t["table"] for t in sin["tables"]], [3])

    def test_server_blocks_cross_group_requests_even_if_page_is_bypassed(self):
        self.join("famTOKEN01", 1, "family")
        self.join("friTOKEN03", 3, "friends")
        fam_id, fri_id = self.presence_id("famTOKEN01"), self.presence_id("friTOKEN03")
        self.assertEqual(self.request_chat("friTOKEN03", fam_id).status_code, 403)
        self.assertEqual(self.request_chat("famTOKEN01", fri_id).status_code, 403)
        self.assertEqual(ChatThread.objects.count(), 0)

    def test_changing_to_family_closes_open_chats(self):
        thread = self.start_chat()
        self.assertEqual(self.join("tokenAAAA1", 1, "family").status_code, 200)
        self.assertEqual(ChatThread.objects.get(id=thread).status, "ended")
        self.assertEqual(self.send("tokenAAAA1", thread).status_code, 409)

    def test_hidden_or_expired_tables_are_not_listed(self):
        self.join("tokenAAAA1", 1, "friends")
        self.join("tokenBBBB2", 2, "friends", visible=False)
        self.assertEqual(self.state("tokenAAAA1")["tables"], [])
        self.join("tokenBBBB2", 2, "friends", visible=True)
        self.assertEqual(len(self.state("tokenAAAA1")["tables"]), 1)
        ChatPresence.objects.filter(token="tokenBBBB2").update(last_seen=timezone.now() - timedelta(minutes=5))
        self.assertEqual(self.state("tokenAAAA1")["tables"], [])        # inactive -> gone

    def test_same_table_and_other_shops_never_listed(self):
        self.join("tokenAAAA1", 1, "friends")
        self.join("tokenAAAA9", 1, "friends")                           # same table, other phone
        self.assertEqual(self.state("tokenAAAA1")["tables"], [])
        self.shop2.chat_enabled = True; self.shop2.save()
        self.join("tokenCCCC3", 1, "friends", shop="two")
        self.assertEqual(self.state("tokenAAAA1")["tables"], [])


class ChatConsentTests(ChatBase):

    def test_no_messages_before_accept(self):
        self.join("tokenAAAA1", 1, "friends"); self.join("tokenBBBB2", 2, "friends")
        thread = self.request_chat("tokenAAAA1", self.presence_id("tokenBBBB2")).json()["thread"]
        self.assertEqual(self.send("tokenAAAA1", thread).status_code, 409)
        self.assertEqual(self.send("tokenBBBB2", thread).status_code, 409)
        self.assertEqual(ChatMessage.objects.count(), 0)
        # the receiver sees the request, the sender sees pending
        inc = self.state("tokenBBBB2", 2)["incoming"]
        self.assertEqual((inc[0]["table"], inc[0]["group"]), (1, "friends"))
        self.assertEqual(self.state("tokenAAAA1")["tables"][0]["relation"], "pending_out")

    def test_only_the_receiver_can_accept(self):
        self.join("tokenAAAA1", 1, "friends"); self.join("tokenBBBB2", 2, "friends")
        thread = self.request_chat("tokenAAAA1", self.presence_id("tokenBBBB2")).json()["thread"]
        self.assertEqual(self.respond("tokenAAAA1", thread, "accept").status_code, 409)   # requester cannot
        self.assertEqual(ChatThread.objects.get(id=thread).status, "pending")

    def test_decline_cooldown_and_block_are_permanent(self):
        self.join("tokenAAAA1", 1, "friends"); self.join("tokenBBBB2", 2, "friends")
        pb = self.presence_id("tokenBBBB2")
        t1 = self.request_chat("tokenAAAA1", pb).json()["thread"]
        self.respond("tokenBBBB2", t1, "decline")
        self.assertEqual(self.request_chat("tokenAAAA1", pb).status_code, 429)           # must wait
        self.assertEqual(self.state("tokenAAAA1")["tables"][0]["relation"], "cooldown")
        ChatThread.objects.filter(id=t1).update(updated=timezone.now() - timedelta(minutes=31))
        t2 = self.request_chat("tokenAAAA1", pb).json()["thread"]                         # ok later
        self.respond("tokenBBBB2", t2, "block")
        self.assertEqual(self.request_chat("tokenAAAA1", pb).status_code, 403)
        self.assertEqual(self.request_chat("tokenBBBB2", self.presence_id("tokenAAAA1")).status_code, 403)
        self.assertEqual(self.state("tokenAAAA1")["tables"], [])                          # vanished for both
        self.assertEqual(self.state("tokenBBBB2", 2)["tables"], [])

    def test_duplicate_requests_and_pending_limit(self):
        self.join("tokenAAAA1", 1, "friends")
        for n, tok in ((2, "tokenBBBB2"), (3, "tokenCCCC3"), (4, "tokenDDDD4"), (5, "tokenEEEE5")):
            self.join(tok, n, "friends")
        self.assertEqual(self.request_chat("tokenAAAA1", self.presence_id("tokenBBBB2")).status_code, 201)
        self.assertEqual(self.request_chat("tokenAAAA1", self.presence_id("tokenBBBB2")).status_code, 409)
        self.assertEqual(self.request_chat("tokenAAAA1", self.presence_id("tokenCCCC3")).status_code, 201)
        self.assertEqual(self.request_chat("tokenAAAA1", self.presence_id("tokenDDDD4")).status_code, 201)
        self.assertEqual(self.request_chat("tokenAAAA1", self.presence_id("tokenEEEE5")).status_code, 429)

    def test_cannot_request_yourself_or_same_table(self):
        self.join("tokenAAAA1", 1, "friends"); self.join("tokenAAAA9", 1, "friends")
        self.assertEqual(self.request_chat("tokenAAAA1", self.presence_id("tokenAAAA1")).status_code, 404)
        self.assertEqual(self.request_chat("tokenAAAA1", self.presence_id("tokenAAAA9")).status_code, 404)


class ChatMessageTests(ChatBase):

    def test_two_way_messages_unread_and_privacy_of_third_party(self):
        thread = self.start_chat()
        self.assertEqual(self.send("tokenAAAA1", thread, "hello table 2").status_code, 201)
        self.assertEqual(self.send("tokenBBBB2", thread, "hi table 1").status_code, 201)
        st = self.state("tokenBBBB2", 2)
        self.assertEqual(st["chats"][0]["table"], 1)
        # table 2 has read nothing yet except by calling messages
        a = self.call("GET", "/api/chat/messages/", "tokenBBBB2", {"thread": thread}).json()
        self.assertEqual([m["text"] for m in a["messages"]], ["hello table 2", "hi table 1"])
        self.assertEqual([m["mine"] for m in a["messages"]], [False, True])
        self.assertEqual(a["peer_table"], 1)
        self.assertEqual(self.state("tokenBBBB2", 2)["chats"][0]["unread"], 0)
        self.assertEqual(self.state("tokenAAAA1")["chats"][0]["unread"], 1)
        # a third customer can neither read nor write in this chat
        self.join("tokenCCCC3", 3, "friends")
        self.assertEqual(self.call("GET", "/api/chat/messages/", "tokenCCCC3", {"thread": thread}).status_code, 404)
        self.assertEqual(self.send("tokenCCCC3", thread, "intrude").status_code, 404)
        # no personal data is ever returned
        blob = json.dumps(a) + json.dumps(self.state("tokenAAAA1"))
        self.assertNotIn("tokenAAAA1", blob); self.assertNotIn("tokenBBBB2", blob)

    def test_text_limits_rate_limit_and_malayalam(self):
        thread = self.start_chat()
        self.assertEqual(self.send("tokenAAAA1", thread, "x" * 501).status_code, 400)
        self.assertEqual(self.send("tokenAAAA1", thread, "   ").status_code, 400)
        self.assertEqual(self.send("tokenAAAA1", thread, "ഹായ്, ചായ കുടിച്ചോ?").status_code, 201)
        got = self.call("GET", "/api/chat/messages/", "tokenBBBB2", {"thread": thread}).json()
        self.assertEqual(got["messages"][0]["text"], "ഹായ്, ചായ കുടിച്ചോ?")
        for _ in range(19):
            self.assertEqual(self.send("tokenAAAA1", thread, "spam").status_code, 201)
        self.assertEqual(self.send("tokenAAAA1", thread, "spam").status_code, 429)

    def test_html_is_stored_as_text_never_executed_by_api(self):
        thread = self.start_chat()
        self.send("tokenAAAA1", thread, "<script>alert(1)</script>")
        got = self.call("GET", "/api/chat/messages/", "tokenBBBB2", {"thread": thread}).json()
        self.assertEqual(got["messages"][0]["text"], "<script>alert(1)</script>")   # JSON text, page uses textContent

    def test_end_chat_stops_messages(self):
        thread = self.start_chat()
        self.assertEqual(self.respond("tokenBBBB2", thread, "end").status_code, 200)
        self.assertEqual(self.send("tokenAAAA1", thread).status_code, 409)

    def test_peer_gone_closes_chat(self):
        thread = self.start_chat()
        ChatPresence.objects.filter(token="tokenBBBB2").update(last_seen=timezone.now() - timedelta(minutes=11))
        self.assertEqual(self.send("tokenAAAA1", thread).status_code, 409)
        self.assertEqual(self.state("tokenAAAA1")["chats"], [])

    def test_leave_deletes_my_chats(self):
        thread = self.start_chat()
        self.send("tokenAAAA1", thread, "bye")
        self.call("POST", "/api/chat/leave/", "tokenAAAA1")
        self.assertEqual(ChatMessage.objects.count(), 0)
        self.assertEqual(ChatThread.objects.count(), 0)

    def test_old_data_is_purged(self):
        thread = self.start_chat()
        self.send("tokenAAAA1", thread, "old")
        old = timezone.now() - timedelta(hours=7)
        ChatThread.objects.update(updated=old)
        ChatPresence.objects.update(last_seen=old)
        chat.purge_chat_data()
        self.assertEqual((ChatThread.objects.count(), ChatMessage.objects.count(), ChatPresence.objects.count()), (0, 0, 0))


def make_png(size=(40, 30), color="red"):
    from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", size, color).save(buf, "PNG"); return buf.getvalue()


class ChatImageTests(ChatBase):

    def post_image(self, token, thread, data, name="p.png", text=""):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return Client().post("/api/chat/send/", {"shop": "one", "thread": thread, "text": text,
                             "image": SimpleUploadedFile(name, data)}, **self.hdr(token))

    def test_images_off_by_default(self):
        thread = self.start_chat()
        r = self.post_image("tokenAAAA1", thread, make_png())
        self.assertEqual(r.status_code, 403)
        self.assertEqual(ChatMessage.objects.count(), 0)

    def test_image_flow_when_enabled(self):
        self.shop1.chat_images_enabled = True; self.shop1.save()
        thread = self.start_chat()
        r = self.post_image("tokenAAAA1", thread, make_png((3000, 2000)), name="evil.php")
        self.assertEqual(r.status_code, 201, r.content)
        msg = ChatMessage.objects.get()
        from PIL import Image
        img = Image.open(io.BytesIO(bytes(msg.image_data)))
        self.assertEqual(img.format, "JPEG")                    # re-encoded, original bytes gone
        self.assertLessEqual(max(img.size), 1024)               # shrunk
        listing = self.call("GET", "/api/chat/messages/", "tokenBBBB2", {"thread": thread}).json()
        self.assertTrue(listing["messages"][0]["image"])
        ok = Client().get(f"/api/chat/image/{msg.id}/?shop=one", **self.hdr("tokenBBBB2"))
        self.assertEqual((ok.status_code, ok["Content-Type"]), (200, "image/jpeg"))
        self.assertIn("no-store", ok["Cache-Control"])

    def test_image_only_visible_to_the_two_people(self):
        self.shop1.chat_images_enabled = True; self.shop1.save()
        thread = self.start_chat()
        self.post_image("tokenAAAA1", thread, make_png())
        mid = ChatMessage.objects.get().id
        self.join("tokenCCCC3", 3, "friends")
        self.assertEqual(Client().get(f"/api/chat/image/{mid}/?shop=one", **self.hdr("tokenCCCC3")).status_code, 404)
        self.assertEqual(Client().get(f"/api/chat/image/{mid}/?shop=one").status_code, 401)
        self.assertEqual(Client().get(f"/api/chat/image/{mid}/?shop=one", **self.hdr("nosuchtoken")).status_code, 409)

    def test_exif_gps_removed_and_bad_files_rejected(self):
        from PIL import Image
        self.shop1.chat_images_enabled = True; self.shop1.save()
        thread = self.start_chat()
        buf = io.BytesIO()
        img = Image.new("RGB", (50, 50), "blue")
        exif = Image.Exif(); exif[0x010F] = "SecretPhoneMaker"
        img.save(buf, "JPEG", exif=exif)
        self.assertIn(b"SecretPhoneMaker", buf.getvalue())
        self.assertEqual(self.post_image("tokenAAAA1", thread, buf.getvalue(), name="a.jpg").status_code, 201)
        self.assertNotIn(b"SecretPhoneMaker", bytes(ChatMessage.objects.get().image_data))
        self.assertEqual(self.post_image("tokenAAAA1", thread, b"not an image", name="a.png").status_code, 400)
        self.assertEqual(self.post_image("tokenAAAA1", thread, b"GIF89a" + b"0" * 50, name="a.gif").status_code, 400)
        big = b"\xff\xd8\xff" + b"0" * (3 * 1024 * 1024 + 10)
        self.assertEqual(self.post_image("tokenAAAA1", thread, big, name="big.jpg").status_code, 400)

    def test_owner_cannot_enable_photos_without_chat(self):
        c = self.owner_client("owner2")
        r = post_json(c, "/owner/api/settings/", {"name": "Shop Two", "chat_enabled": False, "chat_images_enabled": True})
        self.assertFalse(r.json()["chat_images_enabled"])
        r = post_json(c, "/owner/api/settings/", {"name": "Shop Two", "chat_enabled": True, "chat_images_enabled": True})
        self.assertTrue(r.json()["chat_enabled"] and r.json()["chat_images_enabled"])


class ChatReportAndBanTests(ChatBase):

    def test_report_ends_chat_and_reaches_owner_who_can_ban(self):
        thread = self.start_chat()
        self.send("tokenBBBB2", thread, "rude message")
        r = self.call("POST", "/api/chat/report/", "tokenAAAA1", {"thread": thread, "reason": "rude"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(ChatThread.objects.get(id=thread).status, "blocked")
        self.assertEqual(self.send("tokenBBBB2", thread, "again").status_code, 409)
        owner = self.owner_client("owner1")
        reports = owner.get("/owner/api/chat-reports/").json()
        self.assertEqual(reports["open"], 1)
        rep = reports["reports"][0]
        self.assertEqual((rep["reported_table"], rep["reporter_table"], rep["reason"]), (2, 1, "rude"))
        self.assertIn("rude message", rep["evidence"])
        self.assertNotIn("tokenBBBB2", json.dumps(reports))                 # token never shown to anyone
        self.assertEqual(post_json(owner, f"/owner/api/chat-reports/{rep['id']}/", {"action": "ban"}).status_code, 200)
        self.assertEqual(self.join("tokenBBBB2", 2, "friends").status_code, 403)   # banned for today
        self.assertTrue(ChatBan.objects.filter(token="tokenBBBB2").exists())
        self.assertEqual(owner.get("/owner/api/chat-reports/").json()["open"], 0)

    def test_other_shop_owner_cannot_see_or_handle_reports(self):
        thread = self.start_chat()
        self.call("POST", "/api/chat/report/", "tokenAAAA1", {"thread": thread})
        rid = ChatReport.objects.get().id
        o2 = self.owner_client("owner2")
        self.assertEqual(o2.get("/owner/api/chat-reports/").json()["reports"], [])
        self.assertEqual(post_json(o2, f"/owner/api/chat-reports/{rid}/", {"action": "ban"}).status_code, 404)
        self.assertEqual(Client().get("/owner/api/chat-reports/").status_code, 401)

    def test_staff_cannot_read_chat_reports(self):
        post_json(self.owner_client("owner1"), "/owner/api/staff/", {"username": "ramu", "password": "Tea#Shop2026"})
        s = Client(); s.login(username="ramu", password="Tea#Shop2026")
        self.assertEqual(s.get("/owner/api/chat-reports/").status_code, 403)

    def test_switching_chat_off_stops_everything_at_once(self):
        thread = self.start_chat()
        post_json(self.owner_client("owner1"), "/owner/api/settings/", {"name": "Shop One", "chat_enabled": False})
        self.assertEqual(self.send("tokenAAAA1", thread).status_code, 403)
        self.assertEqual(self.state("tokenAAAA1"), {"enabled": False})


class ChatPagesAndVoiceMarkupTests(ChatBase):

    def test_settings_page_and_api_have_chat_switches_off_by_default(self):
        o = self.owner_client("owner2")
        self.assertEqual(o.get("/owner/api/settings/").json()["chat_enabled"], False)
        self.assertEqual(o.get("/owner/api/settings/").json()["chat_images_enabled"], False)
        page = o.get("/owner/settings/").content.decode()
        self.assertIn('id="chat"', page)
        self.assertIn('id="chatimg"', page)

    def test_customer_page_has_chat_screens_and_safe_rendering(self):
        html = b"".join(Client().get("/chaya.html").streaming_content).decode()
        for needle in ('id="chatb"', 'id="cht"', 'data-join="family"', "X-Chat-Token", "chatInit(data.chat_enabled)"):
            self.assertIn(needle, html)
        # chat text is only ever put on the page with textContent (never innerHTML)
        chat_js = html[html.index("function chAdd"):html.index("async function chLoadMessages")]
        self.assertIn("t.textContent=m.text", chat_js)
        self.assertNotIn("innerHTML", chat_js)

    def test_dashboard_voice_controls_only_for_owner(self):
        owner = self.owner_client("owner1").get("/owner/").content.decode()
        for needle in ('id="voiceToggle"', 'id="voicePick"', "speechSynthesis", "chayaVoice", "reportsBox"):
            self.assertIn(needle, owner)
        post_json(self.owner_client("owner1"), "/owner/api/staff/", {"username": "ramu", "password": "Tea#Shop2026"})
        s = Client(); s.login(username="ramu", password="Tea#Shop2026")
        staff = s.get("/owner/").content.decode()
        self.assertNotIn('id="voiceToggle"', staff)

    def test_purge_command_runs(self):
        from django.core.management import call_command
        thread = self.start_chat()
        ChatThread.objects.update(updated=timezone.now() - timedelta(hours=8))
        call_command("purge_chat", stdout=io.StringIO())
        self.assertEqual(ChatThread.objects.count(), 0)


# ======================= PHASE 6: ONLINE PAYMENTS + SECURITY =======================
import hashlib
import hmac as _hmac
from unittest import mock

from django.core.cache import cache
from django.test import override_settings

from . import payments as pay
from .secrets_box import seal, unseal

KEY_ID, KEY_SECRET, HOOK = "rzp_test_ABCDEF123456", "supersecretkeyvalue99", "webhooksecret77"


def sign(order_id, payment_id, secret=KEY_SECRET):
    return _hmac.new(secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


class PayBase(Phase2Base):

    def setUp(self):
        super().setUp()
        self.shop1.razorpay_key_id = KEY_ID
        self.shop1.razorpay_key_secret_enc = seal(KEY_SECRET)
        self.shop1.razorpay_webhook_secret_enc = seal(HOOK)
        self.shop1.save()
        self.tea1.stock = 100; self.tea1.save()
        self.counter = 0

    def fake_order(self, *a, **k):
        self.counter += 1
        self.last_order_args = (a, k)
        return {"id": f"order_TEST{self.counter:04d}"}

    def customer(self, token="custTOKEN01"):
        self.order(qty=3, token=token)            # 3 x Rs10 = Rs30
        return token

    def create(self, token, amount_from_page=None):
        body = {"shop": "one", "table": 1, "token": token}
        if amount_from_page is not None:
            body["amount"] = amount_from_page
        with mock.patch.object(pay, "create_gateway_order", side_effect=self.fake_order):
            return post_json(Client(), "/api/pay/create/", body)

    def verify(self, token, order_id, payment_id="pay_TEST0001", signature=None, shop="one"):
        return post_json(Client(), "/api/pay/verify/", {
            "shop": shop, "token": token, "razorpay_order_id": order_id,
            "razorpay_payment_id": payment_id,
            "razorpay_signature": sign(order_id, payment_id) if signature is None else signature})


class SecretsTests(PayBase):

    def test_secrets_are_encrypted_in_database_and_never_returned(self):
        raw = Shop.objects.values_list("razorpay_key_secret_enc", "razorpay_webhook_secret_enc").get(id=self.shop1.id)
        self.assertNotIn(KEY_SECRET, raw[0]); self.assertNotIn(HOOK, raw[1])
        self.assertEqual(unseal(raw[0]), KEY_SECRET)
        c = self.owner_client("owner1")
        j = c.get("/owner/api/settings/").json()
        self.assertTrue(j["razorpay_configured"])
        self.assertEqual(j["razorpay_mode"], "test")
        self.assertNotIn(KEY_SECRET, json.dumps(j)); self.assertNotIn(HOOK, json.dumps(j))
        self.assertNotIn("secret_enc", json.dumps(j))
        self.assertIn("/api/pay/webhook/one/", j["webhook_url"])

    def test_owner_saves_keys_with_validation_and_blank_keeps_secret(self):
        c = self.owner_client("owner2")
        bad = post_json(c, "/owner/api/settings/", {"name": "Shop Two", "razorpay_key_id": "hello"})
        self.assertEqual(bad.status_code, 400)
        ok = post_json(c, "/owner/api/settings/", {"name": "Shop Two", "razorpay_key_id": KEY_ID,
                                                   "razorpay_key_secret": KEY_SECRET, "razorpay_webhook_secret": HOOK})
        self.assertTrue(ok.json()["razorpay_configured"])
        again = post_json(c, "/owner/api/settings/", {"name": "Shop Two"})            # blank = keep
        self.assertTrue(again.json()["razorpay_configured"])
        self.assertTrue(pay.shop_keys(Shop.objects.get(id=self.shop2.id)))
        cleared = post_json(c, "/owner/api/settings/", {"name": "Shop Two", "clear_razorpay": True})
        self.assertFalse(cleared.json()["razorpay_configured"])
        self.assertTrue(AuditLog.objects.filter(action="razorpay_keys_changed").exists())
        self.assertNotIn(KEY_SECRET, " ".join(AuditLog.objects.values_list("detail", flat=True)))

    def test_upi_id_validation_and_staff_cannot_change(self):
        c = self.owner_client("owner1")
        self.assertEqual(post_json(c, "/owner/api/settings/", {"name": "Shop One", "upi_id": "not an id"}).status_code, 400)
        self.assertEqual(post_json(c, "/owner/api/settings/", {"name": "Shop One", "upi_id": "ramu@oksbi"}).json()["upi_id"], "ramu@oksbi")
        post_json(c, "/owner/api/staff/", {"username": "ramu", "password": "Tea#Shop2026"})
        s = Client(); s.login(username="ramu", password="Tea#Shop2026")
        self.assertEqual(post_json(s, "/owner/api/settings/", {"name": "x", "upi_id": "evil@upi"}).status_code, 403)

    def test_key_test_endpoint(self):
        c = self.owner_client("owner1")
        with mock.patch.object(pay, "razorpay_call", return_value={"items": []}):
            r = post_json(c, "/owner/api/payments/test/", {})
        self.assertEqual(r.json()["mode"], "test")
        with mock.patch.object(pay, "razorpay_call", side_effect=RuntimeError("Razorpay did not accept these keys")):
            self.assertEqual(post_json(c, "/owner/api/payments/test/", {}).status_code, 502)
        self.assertEqual(post_json(self.owner_client("owner2"), "/owner/api/payments/test/", {}).status_code, 400)


class OnlinePaymentTests(PayBase):

    def test_options_reflect_shop_setup(self):
        tok = self.customer()
        j = Client().get("/api/pay/options/", {"shop": "one", "table": 1, "token": tok}).json()
        self.assertTrue(j["online"]); self.assertEqual(j["bill_total"], 30)
        self.assertFalse(Client().get("/api/pay/options/", {"shop": "two", "table": 1, "token": tok}).json()["online"])

    def test_amount_comes_from_the_bill_not_the_page(self):
        tok = self.customer()
        r = self.create(tok, amount_from_page=1)                  # page tries to say Rs 1
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["amount"], 3000)                # 30 rupees in paise
        self.assertEqual(self.last_order_args[0][2], 30)
        self.assertEqual(Payment.objects.get().amount, 30)

    def test_create_requires_real_bill_and_gateway(self):
        self.assertEqual(self.create("nobodyTOKEN1").status_code, 409)
        tok = self.customer()
        shop2_call = post_json(Client(), "/api/pay/create/", {"shop": "two", "table": 1, "token": tok})
        self.assertEqual(shop2_call.status_code, 404)             # shop two has no gateway
        # another phone cannot start a payment on this bill
        self.assertEqual(self.create("otherTOKEN99").status_code, 409)

    def test_good_signature_verifies_and_closes_bill_and_reports(self):
        tok = self.customer()
        oid = self.create(tok).json()["order_id"]
        r = self.verify(tok, oid)
        self.assertEqual(r.json(), {"verified": True, "result": "closed"})
        bill = Bill.objects.get()
        self.assertEqual((bill.method, bool(bill.paid_at)), ("upi", True))
        p = Payment.objects.get()
        self.assertEqual((p.status, p.source, p.gateway_payment_id), ("verified", "gateway", "pay_TEST0001"))
        rep = build_report(self.shop1, timezone.localdate(), timezone.localdate())
        self.assertEqual((rep["sales"]["upi_verified"], rep["sales"]["upi_owner_confirmed"]), (30, 0))
        self.assertTrue(AuditLog.objects.filter(action="online_payment").exists())

    def test_bad_or_forged_signature_never_pays(self):
        tok = self.customer()
        oid = self.create(tok).json()["order_id"]
        for bad in ("", "abc", sign(oid, "pay_TEST0001", "wrongsecret"), sign("order_OTHER", "pay_TEST0001")):
            r = self.verify(tok, oid, signature=bad)
            self.assertEqual(r.status_code, 400)
        self.assertIsNone(Bill.objects.get().paid_at)
        self.assertEqual(Payment.objects.get().status, "pending")

    def test_verify_is_replay_safe_and_bound_to_the_customer(self):
        tok = self.customer()
        oid = self.create(tok).json()["order_id"]
        self.assertEqual(self.verify(tok, oid).json()["result"], "closed")
        self.assertEqual(self.verify(tok, oid).json()["result"], "already")      # double call: nothing changes
        self.assertEqual(Payment.objects.filter(status="verified").count(), 1)
        tok2 = self.customer("secondTOKEN2")
        oid2 = self.create(tok2).json()["order_id"]
        stolen = self.verify("custTOKEN01", oid2, payment_id="pay_TEST0002")     # someone else's order id
        self.assertEqual(stolen.status_code, 404)
        self.assertEqual(self.verify(tok2, oid2, payment_id="pay_TEST0001").json()["result"], "already")  # same gateway payment id reused

    def test_bill_that_grew_after_payment_stays_open_for_owner(self):
        tok = self.customer()
        oid = self.create(tok).json()["order_id"]
        self.order(qty=2, token=tok)                               # +Rs20 added while paying
        r = self.verify(tok, oid)
        self.assertEqual(r.json()["result"], "paid_open")
        bill = Bill.objects.get()
        self.assertIsNone(bill.paid_at)                            # NOT closed: Rs30 paid, bill is Rs50
        o = self.owner_client("owner1")
        data = o.get("/staff/api/bills/").json()["bills"][0]
        self.assertEqual(data["paid_online"][0]["amount"], 30)
        self.assertEqual(data["total"], 50)

    def test_other_shops_gateway_keys_are_never_used(self):
        self.shop2.razorpay_key_id = "rzp_test_SHOPTWO99999"
        self.shop2.razorpay_key_secret_enc = seal("shoptwosecret12345"); self.shop2.save()
        tok = self.customer()
        oid = self.create(tok).json()["order_id"]
        self.assertEqual(self.last_order_args[0][0], KEY_ID)       # shop ONE's id used
        forged = sign(oid, "pay_TEST0001", "shoptwosecret12345")
        self.assertEqual(self.verify(tok, oid, signature=forged).status_code, 400)


class WebhookTests(PayBase):

    def hook(self, payload, secret=HOOK, shop="one", signature=None):
        raw = json.dumps(payload).encode()
        sig = _hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest() if signature is None else signature
        return Client().post(f"/api/pay/webhook/{shop}/", raw, content_type="application/json", HTTP_X_RAZORPAY_SIGNATURE=sig)

    def event(self, order_id, amount=3000, status="captured", currency="INR", event="payment.captured", pid="pay_HOOK0001"):
        return {"event": event, "payload": {"payment": {"entity": {
            "id": pid, "order_id": order_id, "amount": amount, "currency": currency, "status": status}}}}

    def prepared(self):
        tok = self.customer()
        return tok, self.create(tok).json()["order_id"]

    def test_valid_webhook_pays_even_if_customer_closed_page(self):
        tok, oid = self.prepared()
        r = self.hook(self.event(oid))
        self.assertEqual((r.status_code, r.json()["result"]), (200, "closed"))
        self.assertEqual(Bill.objects.get().method, "upi")
        self.assertEqual(self.hook(self.event(oid)).json()["result"], "already")      # Razorpay retries safely

    def test_invalid_signature_and_missing_secret_rejected(self):
        tok, oid = self.prepared()
        self.assertEqual(self.hook(self.event(oid), signature="bad").status_code, 400)
        self.assertEqual(self.hook(self.event(oid), secret="notthesecret").status_code, 400)
        self.assertEqual(self.hook(self.event(oid), shop="two").status_code, 404)     # shop two has no webhook secret
        self.assertIsNone(Bill.objects.get().paid_at)

    def test_wrong_amount_currency_or_status_ignored(self):
        tok, oid = self.prepared()
        for ev in (self.event(oid, amount=100), self.event(oid, currency="USD"), self.event(oid, status="authorized")):
            self.assertTrue(self.hook(ev).json()["ignored"])
        self.assertIsNone(Bill.objects.get().paid_at)
        self.assertTrue(AuditLog.objects.filter(action="payment_mismatch").exists())

    def test_unknown_order_and_other_events_acknowledged_not_applied(self):
        tok, oid = self.prepared()
        self.assertTrue(self.hook(self.event("order_UNKNOWN")).json()["ignored"])
        self.assertTrue(self.hook({"event": "payment.failed", "payload": {}}).json()["ignored"])
        self.assertTrue(self.hook({"nonsense": 1}).json()["ignored"])
        self.assertIsNone(Bill.objects.get().paid_at)


class OwnerConfirmedUpiTests(PayBase):

    def setUp(self):
        super().setUp()
        self.shop1.upi_id = "ramu@oksbi"; self.shop1.save()

    def claim(self, tok, ref="4821"):
        return post_json(Client(), "/api/pay/claim/", {"shop": "one", "table": 1, "token": tok, "reference": ref})

    def test_claim_is_only_a_claim_owner_sees_it(self):
        tok = self.customer()
        self.assertEqual(self.claim(tok).status_code, 200)
        self.assertIsNone(Bill.objects.get().paid_at)                            # nothing is paid yet
        self.assertEqual(Payment.objects.get().status, "pending")
        bill = self.owner_client("owner1").get("/staff/api/bills/").json()["bills"][0]
        self.assertEqual((bill["claims"][0]["reference"], bill["claims"][0]["amount"]), ("4821", 30))
        rep = build_report(self.shop1, timezone.localdate(), timezone.localdate())
        self.assertEqual(rep["sales"]["collected"], 0)                           # a claim is never a sale

    def test_claim_validation(self):
        tok = self.customer()
        for bad in ("", "12", "abcd", "12345"):
            self.assertEqual(self.claim(tok, bad).status_code, 400, bad)
        self.assertEqual(self.claim("nobodyTOKEN1").status_code, 409)
        self.shop1.upi_id = ""; self.shop1.save()
        self.assertEqual(self.claim(tok).status_code, 404)

    def test_owner_confirms_and_it_is_reported_separately(self):
        tok = self.customer()
        self.claim(tok)
        o = self.owner_client("owner1")
        bill = Bill.objects.get()
        r = post_json(o, "/staff/api/action/", {"action": "pay", "id": bill.id, "method": "upi_owner"})
        self.assertEqual(r.status_code, 200)
        bill.refresh_from_db()
        self.assertEqual((bill.method, bool(bill.paid_at)), ("upi", True))
        p = Payment.objects.get()
        self.assertEqual((p.source, p.status), ("owner", "verified"))
        rep = build_report(self.shop1, timezone.localdate(), timezone.localdate())
        self.assertEqual((rep["sales"]["upi_verified"], rep["sales"]["upi_owner_confirmed"], rep["sales"]["collected"]), (0, 30, 30))
        self.assertEqual(post_json(o, "/staff/api/action/", {"action": "pay", "id": bill.id, "method": "upi_owner"}).status_code, 409)  # no double
        self.assertEqual(o.get("/owner/api/summary/").json()["upi_today"], 30)

    def test_plain_upi_button_still_needs_the_gateway(self):
        tok = self.customer()
        self.claim(tok)
        o = self.owner_client("owner1")
        r = post_json(o, "/staff/api/action/", {"action": "pay", "id": Bill.objects.get().id, "method": "upi"})
        self.assertEqual(r.status_code, 409)                                     # a claim does not unlock it

    def test_other_owner_cannot_confirm(self):
        tok = self.customer()
        r = post_json(self.owner_client("owner2"), "/staff/api/action/", {"action": "pay", "id": Bill.objects.get().id, "method": "upi_owner"})
        self.assertEqual(r.status_code, 404)

    def test_assistant_counts_both_kinds_of_upi_as_upi(self):
        tok = self.customer(); self.claim(tok)
        post_json(self.owner_client("owner1"), "/staff/api/action/", {"action": "pay", "id": Bill.objects.get().id, "method": "upi_owner"})
        txt = "\n".join(b["text"] for b in bot.answer(self.shop1, "How much did we sell today?")["blocks"])
        self.assertIn("UPI ₹30", txt)


LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(CACHES=LOCMEM)
class SecurityTests(Base):

    def setUp(self):
        super().setUp()
        cache.clear()

    def test_login_locks_after_five_wrong_passwords_even_for_right_one(self):
        c = Client()
        for _ in range(5):
            r = c.post("/login/", {"username": "owner1", "password": "wrong-pass"})
            self.assertEqual(r.status_code, 200)
        r = c.post("/login/", {"username": "owner1", "password": "pw12345!x"})       # correct, but locked
        self.assertEqual(r.status_code, 429)
        self.assertIn("Too many", r.content.decode())
        self.assertNotIn("_auth_user_id", c.session)
        # a different account is not affected
        self.assertEqual(Client().post("/login/", {"username": "owner2", "password": "pw12345!x"}).status_code, 302)

    def test_successful_login_resets_the_counter(self):
        c = Client()
        for _ in range(3):
            c.post("/login/", {"username": "owner1", "password": "nope"})
        self.assertEqual(c.post("/login/", {"username": "owner1", "password": "pw12345!x"}).status_code, 302)
        c2 = Client()
        for _ in range(4):
            c2.post("/login/", {"username": "owner1", "password": "nope"})
        self.assertEqual(c2.post("/login/", {"username": "owner1", "password": "pw12345!x"}).status_code, 302)

    def test_order_flood_is_stopped(self):
        self.tea1.stock = 500; self.tea1.save()
        codes = [self.order(qty=1, rid=f"flood-{i}").status_code for i in range(18)]
        self.assertEqual(codes[:15], [201] * 15)
        self.assertEqual(set(codes[15:]), {429})
        self.assertEqual(Order.objects.count(), 15)

    def test_proxy_header_ignored_unless_trusted(self):
        from . import throttle
        from django.test import RequestFactory
        req = RequestFactory().get("/", HTTP_X_FORWARDED_FOR="9.9.9.9", REMOTE_ADDR="1.2.3.4")
        self.assertEqual(throttle.client_ip(req), "1.2.3.4")                          # cannot be faked
        with override_settings(TRUST_PROXY=True):
            self.assertEqual(throttle.client_ip(req), "9.9.9.9")

    def test_customer_page_has_no_admin_entry_and_django_admin_is_hidden(self):
        html = b"".join(Client().get("/chaya.html").streaming_content).decode()
        for forbidden in ("admin()", 'class="adm"', "/staff/", "/main-admin", "/owner/"):
            self.assertNotIn(forbidden, html)
        self.assertEqual(Client().get("/admin/").status_code, 404)                    # default address is gone
        from django.conf import settings as dj
        self.assertNotEqual(dj.ADMIN_URL, "admin/")
        self.assertEqual(Client().get("/" + dj.ADMIN_URL).status_code, 302)           # real one asks for login

    def test_private_areas_need_login_and_right_role(self):
        c = Client()
        for url in ("/owner/", "/owner/reports/", "/staff/", "/main-admin/", "/main-admin/shops/"):
            self.assertEqual(c.get(url).status_code, 302, url)
        o = self.owner_client("owner1")
        self.assertEqual(o.get("/main-admin/").status_code, 403)
        self.assertEqual(Client().get("/owner/api/summary/").status_code, 401)

    def test_security_headers_present(self):
        r = Client().get("/login/")
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")
        self.assertEqual(r["X-Frame-Options"], "DENY")
        self.assertEqual(r["Referrer-Policy"], "same-origin")
