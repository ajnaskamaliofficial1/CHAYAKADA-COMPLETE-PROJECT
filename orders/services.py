"""Shop-scoped business calculations (reports, dashboard numbers).

Every function takes ONE shop and only reads that shop's rows, so the
numbers can never include another shop's data.

Money rules
-----------
* "Sales" = bills that are really paid (cash recorded, or gateway-verified UPI).
  Open/unpaid bills are NOT sales.
* Cancelled orders are never counted.
* "Estimated profit" = collected sales - recorded expenses. It is an estimate
  (no stock-cost accounting), not a verified accounting figure.
"""
from collections import defaultdict
from datetime import date, timedelta

from django.db.models import Sum
from django.utils import timezone

from .models import Bill, Expense, MenuItem, Order, StockEntry


class RangeError(ValueError):
    pass


def parse_range(kind, start=None, end=None, today=None):
    today = today or timezone.localdate()

    if kind == "today":
        return today, today
    if kind == "week":
        return today - timedelta(days=6), today
    if kind == "month":
        return today.replace(day=1), today
    if kind == "custom":
        try:
            s = date.fromisoformat(start or "")
            e = date.fromisoformat(end or "")
        except ValueError:
            raise RangeError("Choose a valid start and end date")
        if e < s:
            raise RangeError("End date is before start date")
        if (e - s).days > 366:
            raise RangeError("Maximum range is 1 year")
        return s, e
    raise RangeError("Unknown range")


def _bill_amount(bill):
    # uses prefetched orders (no extra query per bill)
    return sum(o.total for o in bill.orders.all() if o.status != "cancelled")


def build_report(shop, start, end, daily_rows=True):
    daily = defaultdict(lambda: {"sales": 0, "orders": 0, "expenses": 0})

    # ---- collected money (paid bills) ----
    cash = upi = upi_owner = 0
    paid_bills = (
        Bill.objects.filter(
            shop=shop,
            paid_at__date__gte=start,
            paid_at__date__lte=end,
        )
        .exclude(method="none")
        .exclude(method="")
        .prefetch_related("orders", "payments")
    )
    bill_count = 0
    for bill in paid_bills:
        amount = _bill_amount(bill)
        if bill.method == "cash":
            cash += amount
        elif bill.method == "upi":
            verified = [p for p in bill.payments.all() if p.status == "verified"]
            if verified and verified[0].source == "owner":
                upi_owner += amount          # the owner vouched for it
            else:
                upi += amount                # verified by the payment gateway
        daily[timezone.localtime(bill.paid_at).date()]["sales"] += amount
        bill_count += 1

    # ---- orders & items ----
    orders = Order.objects.filter(
        bill__shop=shop,
        created__date__gte=start,
        created__date__lte=end,
    )
    cancelled = orders.filter(status="cancelled").count()
    items = defaultdict(lambda: {"qty": 0, "revenue": 0})
    order_count = 0
    for order in orders.exclude(status="cancelled"):
        order_count += 1
        daily[timezone.localtime(order.created).date()]["orders"] += 1
        for line in order.items or []:
            name = str(line.get("name", "?"))
            qty = int(line.get("qty", 0) or 0)
            price = int(line.get("price", 0) or 0)
            items[name]["qty"] += qty
            items[name]["revenue"] += qty * price

    # least-selling must also show items that sold ZERO in this period
    for name in MenuItem.objects.filter(shop=shop).values_list("name", flat=True):
        items[name]  # touch -> creates a zero entry

    ranked = sorted(
        ({"name": n, **v} for n, v in items.items()),
        key=lambda x: (-x["qty"], x["name"]),
    )
    best = [i for i in ranked if i["qty"] > 0][:5]
    least = sorted(ranked, key=lambda x: (x["qty"], x["name"]))[:5]

    # ---- expenses ----
    expenses = Expense.objects.filter(shop=shop, date__gte=start, date__lte=end)
    by_category = defaultdict(int)
    expense_total = 0
    for e in expenses:
        by_category[e.category] += e.amount
        expense_total += e.amount
        daily[e.date]["expenses"] += e.amount

    collected = cash + upi + upi_owner

    days = []
    d = start
    while daily_rows and d <= end:
        row = daily.get(d, {"sales": 0, "orders": 0, "expenses": 0})
        days.append({"date": d.isoformat(), **row})
        d += timedelta(days=1)

    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "sales": {
            "collected": collected,
            "cash": cash,
            "upi_verified": upi,
            "upi_owner_confirmed": upi_owner,
            "paid_bills": bill_count,
        },
        "orders": {"count": order_count, "cancelled": cancelled},
        "best_selling": best,
        "least_selling": least,
        "expenses": {
            "total": expense_total,
            "by_category": dict(by_category),
        },
        "estimated_profit": collected - expense_total,
        "note": (
            "Estimated profit = collected sales minus recorded expenses. "
            "It is an estimate, not a verified accounting figure."
        ),
        "daily": days,
    }


def stock_overview(shop):
    rows = []
    for item in MenuItem.objects.filter(shop=shop).order_by("category", "name"):
        rows.append({
            "id": item.id,
            "name": item.name,
            "category": item.category,
            "stock": item.stock,
            "total_added": item.total_added,
            "total_sold": item.total_sold,
            "threshold": item.low_stock_threshold,
            "low": item.is_low_stock,
            "out": item.is_out_of_stock,
        })
    return rows


def recent_stock_movements(shop, limit=50):
    qs = (
        StockEntry.objects.filter(item__shop=shop)
        .select_related("item")
        .order_by("-created_at")[:limit]
    )
    return [
        {
            "item": e.item.name,
            "type": e.entry_type,
            "quantity": e.quantity,
            "at": timezone.localtime(e.created_at).isoformat(),
        }
        for e in qs
    ]


def dashboard_summary(shop):
    today = timezone.localdate()
    report = build_report(shop, today, today)

    open_orders = Order.objects.filter(
        bill__shop=shop, bill__paid_at__isnull=True
    )
    pending = open_orders.filter(status__in=["new", "preparing"]).count()
    new_orders = open_orders.filter(status="new").count()
    served_today = Order.objects.filter(
        bill__shop=shop, status="served", created__date=today
    ).count()

    low = [
        {"name": r["name"], "stock": r["stock"], "threshold": r["threshold"]}
        for r in stock_overview(shop)
        if r["low"] or r["out"]
    ]

    return {
        "today": today.isoformat(),
        "sales_today": report["sales"]["collected"],
        "cash_today": report["sales"]["cash"],
        "upi_today": report["sales"]["upi_verified"] + report["sales"]["upi_owner_confirmed"],
        "orders_today": report["orders"]["count"],
        "pending_orders": pending,
        "new_orders": new_orders,
        "completed_orders": served_today,
        "open_bills": Bill.objects.filter(shop=shop, paid_at__isnull=True).count(),
        "low_stock": low,
        "expenses_today": report["expenses"]["total"],
    }
