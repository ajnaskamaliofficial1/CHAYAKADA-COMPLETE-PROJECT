from django.db import models
from django.conf import settings
from django.utils import timezone


# ==========================================
# SHOP
# ==========================================

class Shop(models.Model):
    name = models.CharField(max_length=150)

    slug = models.SlugField(
        max_length=150,
        unique=True
    )

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="shops"
    )

    is_active = models.BooleanField(default=True)

    # Shop profile (owner settings)
    logo = models.ImageField(upload_to="shop_logos/", blank=True, null=True)
    address = models.TextField(max_length=400, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    opens_at = models.TimeField(null=True, blank=True)
    closes_at = models.TimeField(null=True, blank=True)
    is_open = models.BooleanField(default=True, help_text="Owner can close the shop manually")
    notification_sound = models.BooleanField(default=True)
    # used by the AI assistant to estimate milk needs (optional)
    milk_ml_per_tea = models.PositiveIntegerField(null=True, blank=True)

    # Online payments. Each shop uses ITS OWN Razorpay account, so customers'
    # money goes straight to that shop. Secrets are stored encrypted.
    razorpay_key_id = models.CharField(max_length=60, blank=True)
    razorpay_key_secret_enc = models.TextField(blank=True)
    razorpay_webhook_secret_enc = models.TextField(blank=True)
    # The shop's own UPI ID (customer pays in their UPI app; the owner confirms)
    upi_id = models.CharField(max_length=80, blank=True)

    # Customer-to-customer chat between tables. OFF unless the owner switches it on.
    chat_enabled = models.BooleanField(default=False)
    chat_images_enabled = models.BooleanField(default=False)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


# ==========================================
# SHOP MEMBERSHIP
# ==========================================

class ShopMembership(models.Model):

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        STAFF = "staff", "Staff"

    shop = models.ForeignKey(
        Shop,
        on_delete=models.CASCADE,
        related_name="memberships"
    )

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="shop_memberships"
    )

    role = models.CharField(
        max_length=10,
        choices=Role.choices,
        default=Role.OWNER
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]

        constraints = [
            models.UniqueConstraint(
                fields=["shop", "user"],
                name="unique_user_per_shop"
            )
        ]

    def __str__(self):
        return f"{self.user} - {self.shop} ({self.role})"


# ==========================================
# TABLE
# ==========================================

class Table(models.Model):

    shop = models.ForeignKey(
        Shop,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tables"
    )

    number = models.PositiveIntegerField()

    # A table that has bill history cannot be deleted; it is switched off instead
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["number"]

        constraints = [
            models.UniqueConstraint(
                fields=["shop", "number"],
                name="unique_table_number_per_shop"
            )
        ]

    def __str__(self):
        return f"{self.shop or 'No Shop'} - Table {self.number}"


# ==========================================
# MENU ITEM
# ==========================================

class MenuItem(models.Model):

    shop = models.ForeignKey(
        Shop,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="menu_items"
    )

    name = models.CharField(max_length=150)

    category = models.CharField(
        max_length=100,
        blank=True
    )

    price = models.PositiveIntegerField()

    image = models.ImageField(
        upload_to="menu_items/",
        blank=True,
        null=True
    )

    stock = models.PositiveIntegerField(default=0)

    total_added = models.PositiveIntegerField(default=0)

    total_sold = models.PositiveIntegerField(default=0)

    low_stock_threshold = models.PositiveIntegerField(default=5)

    is_available = models.BooleanField(default=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

        constraints = [
            models.UniqueConstraint(
                fields=["shop", "name"],
                name="unique_menu_name_per_shop"
            )
        ]

    @property
    def is_out_of_stock(self):
        return self.stock <= 0

    @property
    def is_low_stock(self):
        return 0 < self.stock <= self.low_stock_threshold

    def __str__(self):
        return self.name


# ==========================================
# STOCK ENTRY
# ==========================================

class StockEntry(models.Model):

    class EntryType(models.TextChoices):
        ADDED = "added", "Stock Added"
        SOLD = "sold", "Sold"
        RETURNED = "returned", "Returned"

    item = models.ForeignKey(
        MenuItem,
        on_delete=models.CASCADE,
        related_name="stock_entries"
    )

    entry_type = models.CharField(
        max_length=10,
        choices=EntryType.choices
    )

    quantity = models.PositiveIntegerField()

    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.item.name} - {self.entry_type} - {self.quantity}"


# ==========================================
# BILL
# ==========================================

class Bill(models.Model):

    shop = models.ForeignKey(
        Shop,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="bills"
    )

    table = models.ForeignKey(
        Table,
        null=True,
        blank=True,
        on_delete=models.PROTECT
    )

    token = models.CharField(
        max_length=64,
        blank=True,
        db_index=True
    )

    name = models.CharField(
        max_length=80,
        blank=True
    )

    phone = models.CharField(
        max_length=20,
        blank=True
    )

    address = models.TextField(
        max_length=400,
        blank=True
    )

    pay_choice = models.CharField(
        max_length=4,
        blank=True
    )

    method = models.CharField(
        max_length=4,
        blank=True
    )

    created = models.DateTimeField(auto_now_add=True)

    paid_at = models.DateTimeField(
        null=True,
        blank=True
    )

    class Meta:
        ordering = ["created"]

    @property
    def code(self):
        return f"B{self.pk}"

    @property
    def total(self):
        return sum(
            order.total
            for order in self.orders.exclude(status="cancelled")
        )

    def close(self, method):
        self.method = method
        self.paid_at = timezone.now()

        self.save(
            update_fields=["method", "paid_at"]
        )

    def __str__(self):
        return f"{self.code} - {self.table or 'Delivery'} - {self.name or '-'}"


# ==========================================
# ORDER
# ==========================================

class Order(models.Model):

    class Status(models.TextChoices):
        NEW = "new", "New"
        PREPARING = "preparing", "Preparing"
        SERVED = "served", "Served"
        CANCELLED = "cancelled", "Cancelled"

    bill = models.ForeignKey(
        Bill,
        on_delete=models.CASCADE,
        related_name="orders"
    )

    items = models.JSONField(
        help_text="[{name, qty, price}]"
    )

    total = models.PositiveIntegerField()

    status = models.CharField(
        max_length=10,
        choices=Status.choices,
        default=Status.NEW
    )

    stock_deducted = models.BooleanField(default=False)

    # Prevents duplicate orders from repeated submissions (sent by customer page)
    request_id = models.CharField(max_length=64, blank=True, db_index=True)

    status_changed_at = models.DateTimeField(null=True, blank=True)

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created"]

    @property
    def code(self):
        return f"#{1000 + self.pk}"

    def items_text(self):
        return ", ".join(
            f"{item['name']} x {item['qty']}"
            for item in self.items
        )

    def __str__(self):
        return f"{self.code} ({self.bill})"


# ==========================================
# PAYMENT  (a UPI payment is only "verified" by a gateway, never by a click)
# ==========================================

class Payment(models.Model):

    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        UPI = "upi", "UPI"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        VERIFIED = "verified", "Verified"
        FAILED = "failed", "Failed"

    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="payments")
    bill = models.ForeignKey(Bill, on_delete=models.PROTECT, related_name="payments")
    method = models.CharField(max_length=4, choices=Method.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    amount = models.PositiveIntegerField()

    # Gateway data (filled only by the verified gateway webhook / signature check)
    class Source(models.TextChoices):
        GATEWAY = "gateway", "Payment gateway (verified by Razorpay)"
        OWNER = "owner", "Confirmed by the shop owner"

    # who vouches for this payment: the gateway, or the owner looking at their UPI app
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.GATEWAY)
    reference = models.CharField(max_length=20, blank=True)     # e.g. last 4 digits of the UPI ref

    gateway = models.CharField(max_length=30, blank=True)
    gateway_order_id = models.CharField(max_length=100, blank=True, db_index=True)
    gateway_payment_id = models.CharField(max_length=100, blank=True, unique=True, null=True)

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="recorded_payments"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    verified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # a bill can have only ONE verified payment -> no double confirmation
            models.UniqueConstraint(
                fields=["bill"],
                condition=models.Q(status="verified"),
                name="one_verified_payment_per_bill",
            )
        ]

    def __str__(self):
        return f"{self.bill.code} {self.method} {self.status} Rs{self.amount}"


# ==========================================
# EXPENSE
# ==========================================

class Expense(models.Model):

    class Category(models.TextChoices):
        MILK = "milk", "Milk"
        SUGAR = "sugar", "Sugar"
        TEA_POWDER = "tea_powder", "Tea powder"
        SNACKS = "snacks", "Snacks"
        ELECTRICITY = "electricity", "Electricity"
        STAFF = "staff", "Staff"
        RENT = "rent", "Rent"
        OTHER = "other", "Other"

    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="expenses")
    category = models.CharField(max_length=20, choices=Category.choices)
    amount = models.PositiveIntegerField()
    description = models.CharField(max_length=200, blank=True)
    date = models.DateField()
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.SET_NULL, related_name="expenses"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self):
        return f"{self.shop} {self.category} Rs{self.amount} {self.date}"


# ==========================================
# AUDIT LOG
# ==========================================

class AuditLog(models.Model):
    shop = models.ForeignKey(Shop, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_logs")
    action = models.CharField(max_length=60)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.action}"


# ==========================================
# TABLE-TO-TABLE CHAT  (customers in the same shop)
# ==========================================
# Privacy by design: customers are identified ONLY by table number and a group
# label (friends / single / family). No names, phone numbers or accounts.
# Everything here is deleted automatically after a few hours.

class ChatPresence(models.Model):

    class Group(models.TextChoices):
        FRIENDS = "friends", "Friends"
        SINGLE = "single", "Single"
        FAMILY = "family", "Family"

    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="chat_presences")
    table = models.ForeignKey(Table, on_delete=models.CASCADE, related_name="chat_presences")
    token = models.CharField(max_length=64)          # secret kept on the customer's phone
    group = models.CharField(max_length=10, choices=Group.choices)
    visible = models.BooleanField(default=True)
    last_seen = models.DateTimeField(default=timezone.now)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["shop", "token"], name="one_chat_presence_per_phone")
        ]

    def __str__(self):
        return f"{self.shop} table {self.table.number} ({self.group})"


class ChatThread(models.Model):

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        ACCEPTED = "accepted", "Accepted"
        DECLINED = "declined", "Declined"
        ENDED = "ended", "Ended"
        BLOCKED = "blocked", "Blocked"

    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="chat_threads")
    a = models.ForeignKey(ChatPresence, on_delete=models.CASCADE, related_name="threads_started")
    b = models.ForeignKey(ChatPresence, on_delete=models.CASCADE, related_name="threads_received")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    blocked_by = models.ForeignKey(
        ChatPresence, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    a_read = models.PositiveIntegerField(default=0)
    b_read = models.PositiveIntegerField(default=0)
    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-updated"]


class ChatMessage(models.Model):
    thread = models.ForeignKey(ChatThread, on_delete=models.CASCADE, related_name="messages")
    sender = models.ForeignKey(ChatPresence, on_delete=models.CASCADE, related_name="+")
    text = models.CharField(max_length=500, blank=True)
    # photos are stored privately in the database (never in the public media folder)
    image_data = models.BinaryField(null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]


class ChatReport(models.Model):
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="chat_reports")
    thread = models.ForeignKey(ChatThread, null=True, on_delete=models.SET_NULL, related_name="+")
    reported_token = models.CharField(max_length=64)
    reported_table = models.PositiveIntegerField()
    reported_group = models.CharField(max_length=10, blank=True)
    reporter_table = models.PositiveIntegerField()
    reason = models.CharField(max_length=300, blank=True)
    evidence = models.TextField(blank=True)          # last text messages only
    had_image = models.BooleanField(default=False)
    handled = models.BooleanField(default=False)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]


class ChatBan(models.Model):
    shop = models.ForeignKey(Shop, on_delete=models.CASCADE, related_name="chat_bans")
    token = models.CharField(max_length=64)
    until = models.DateTimeField()
    reason = models.CharField(max_length=300, blank=True)
    created = models.DateTimeField(auto_now_add=True)
