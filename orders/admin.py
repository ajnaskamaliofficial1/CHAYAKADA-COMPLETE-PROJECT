from django.contrib import admin
from .models import Bill, Order, Table, MenuItem, StockEntry


@admin.register(Table)
class TableAdmin(admin.ModelAdmin):
    list_display = ("number",)


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "category",
        "price",
        "stock",
        "total_added",
        "total_sold",
        "is_available",
    )
    list_filter = ("category", "is_available")
    search_fields = ("name",)


@admin.register(StockEntry)
class StockEntryAdmin(admin.ModelAdmin):
    list_display = ("item", "entry_type", "quantity", "created_at")
    list_filter = ("entry_type", "created_at")


class OrderInline(admin.TabularInline):
    model = Order
    extra = 0


@admin.register(Bill)
class BillAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "table",
        "name",
        "phone",
        "total",
        "method",
        "paid_at",
        "created",
    )
    list_filter = ("method", "table", "created")
    search_fields = ("name", "phone", "address")
    inlines = [OrderInline]


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "code",
        "bill",
        "items_text",
        "total",
        "status",
        "created",
    )
    list_filter = ("status",)