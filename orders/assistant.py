"""CHAYAKADA business assistant (the tea cartoon).

How it works
------------
* It understands Malayalam, English and Manglish (Malayalam typed in English
  letters) with keyword rules. It does NOT call any outside AI service.
* Every number comes from ONE shop's own records (the shop passed in).
  Nothing is invented: when there is not enough data, it says so.
* Every answer is a list of blocks:
    fact        - recorded figures from the shop's database
    suggestion  - an estimate / advice. NOT a recorded figure
    note        - a limitation or explanation
  The page shows them with different labels so they are never confused.
"""
import math
import re
from collections import defaultdict
from datetime import timedelta

from django.utils import timezone

from .models import Bill, MenuItem, Order
from .services import build_report, dashboard_summary, stock_overview

MALAYALAM = re.compile("[\u0d00-\u0d7f]")

# strong Manglish words (Malayalam typed in English letters)
MANGLISH = re.compile(
    r"\b(innu|innale|naale|nale|ethra|ethanu|etha|enthu|engane|enganeyund\w*|"
    r"kachavad\w*|kachodam|vilpana|varumanam|roopa|rupa|chelav|cheleev|labham|laabham|"
    r"nashtam|paal|vangenam|vaangenam|vangano|aazhcha|azhcha|masam|undo|undo|aanu|"
    r"venam|kooduthal|kuravu|kuravaayi|sadhanam|theerarayath|theerum|baki|"
    r"undakkanam|undakkano|ente|kada|athikam|cheyyanam|parayu|paranju)\b"
)

CATEGORY_LABEL = {
    "milk": ("പാൽ", "Milk"), "sugar": ("പഞ്ചസാര", "Sugar"),
    "tea_powder": ("ചായപ്പൊടി", "Tea powder"), "snacks": ("പലഹാരം", "Snacks"),
    "electricity": ("കറന്റ്", "Electricity"), "staff": ("ജോലിക്കാർ", "Staff"),
    "rent": ("വാടക", "Rent"), "other": ("മറ്റുള്ളവ", "Other"),
}


# ----------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------

def inr(n):
    n = int(round(n))
    neg, s = n < 0, str(abs(n))
    if len(s) > 3:
        head, tail, parts = s[:-3], s[-3:], []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if neg else "") + "₹" + s


def has(text, words):
    return any(w in text for w in words)


def detect_language(message):
    """'ml' if the person wrote Malayalam (script or Manglish), else 'en'."""
    if MALAYALAM.search(message):
        return "ml"
    if MANGLISH.search(message.lower()):
        return "ml"
    return "en"


def fact(text):
    return {"type": "fact", "text": text}


def suggestion(text):
    return {"type": "suggestion", "text": text}


def note(text):
    return {"type": "note", "text": text}


def _menu_maps(shop):
    items = list(MenuItem.objects.filter(shop=shop))
    return items, {i.name: (i.category or "") for i in items}


def _is_tea(name, category):
    return category.lower() == "chaya"


def _is_milk_tea(name, category):
    low = name.lower()
    return _is_tea(name, category) and "sulaimani" not in low and "സുലൈമാനി" not in low


def find_item(text, items):
    """Return the menu item the message talks about (by English or Malayalam name)."""
    for item in items:
        english = re.split(r"[(\[]", item.name)[0].strip().lower()
        if len(english) >= 4 and english in text:
            return item
        inside = re.findall(r"[(\[]([^)\]]+)[)\]]", item.name)
        for word in inside:
            if word.strip() and word.strip() in text:
                return item
    return None


def _scope(text):
    if has(text, ["ഇന്നലെ", "innale", "yesterday"]):
        return "yesterday"
    if has(text, ["ആഴ്ച", "aazhcha", "azhcha", "week"]):
        return "week"
    if has(text, ["മാസ", "masam", "month"]):
        return "month"
    return "today"


def _range(scope):
    today = timezone.localdate()
    if scope == "yesterday":
        d = today - timedelta(days=1)
        return d, d, d - timedelta(days=1), d - timedelta(days=1)
    if scope == "week":
        return (today - timedelta(days=6), today,
                today - timedelta(days=13), today - timedelta(days=7))
    if scope == "month":
        return today.replace(day=1), today, None, None
    return today, today, today - timedelta(days=1), today - timedelta(days=1)


def _label(scope, lang):
    names = {
        "today": ("ഇന്ന്", "Today"), "yesterday": ("ഇന്നലെ", "Yesterday"),
        "week": ("കഴിഞ്ഞ 7 ദിവസം", "In the last 7 days"),
        "month": ("ഈ മാസം", "This month"),
    }
    return names[scope][0 if lang == "ml" else 1]


def L(lang, ml, en):
    return ml if lang == "ml" else en


def _item_sales(shop, start, end):
    """name -> {qty, revenue} for non-cancelled orders; menu items with 0 included."""
    sales = defaultdict(lambda: {"qty": 0, "revenue": 0})
    orders = Order.objects.filter(
        bill__shop=shop, created__date__gte=start, created__date__lte=end
    ).exclude(status="cancelled")
    for o in orders:
        for line in o.items or []:
            name = str(line.get("name", "?"))
            qty = int(line.get("qty", 0) or 0)
            price = int(line.get("price", 0) or 0)
            sales[name]["qty"] += qty
            sales[name]["revenue"] += qty * price
    for name in MenuItem.objects.filter(shop=shop).values_list("name", flat=True):
        sales[name]
    return sales


def _open_bills_value(shop):
    total, count = 0, 0
    for bill in Bill.objects.filter(shop=shop, paid_at__isnull=True):
        total += bill.total
        count += 1
    return count, total


# ----------------------------------------------------------------
# history based estimates (tomorrow)
# ----------------------------------------------------------------

def _daily_item_qty(shop, days=28):
    today = timezone.localdate()
    start = today - timedelta(days=days)
    per = defaultdict(lambda: defaultdict(int))
    orders = Order.objects.filter(
        bill__shop=shop, created__date__gte=start, created__date__lt=today
    ).exclude(status="cancelled")
    for o in orders:
        d = timezone.localtime(o.created).date()
        for line in o.items or []:
            per[d][str(line.get("name", "?"))] += int(line.get("qty", 0) or 0)
    return per


def forecast_tomorrow(shop):
    """Average quantity per item for tomorrow, from past days that had orders.
    Returns None when there are fewer than 3 days of history."""
    per = _daily_item_qty(shop)
    active = sorted(per)
    if len(active) < 3:
        return {"enough": False, "days": len(active)}
    tomorrow = timezone.localdate() + timedelta(days=1)
    same = [d for d in active if d.weekday() == tomorrow.weekday()]
    use, basis = (same, "weekday") if len(same) >= 2 else (active, "all")
    names = {n for d in per.values() for n in d}
    est = {n: sum(per[d].get(n, 0) for d in use) / len(use) for n in names}
    return {"enough": True, "days": len(active), "used": len(use),
            "basis": basis, "per_item": est, "per_day": per, "active": active}


def _basis_text(f, lang):
    if f["basis"] == "weekday":
        return L(lang,
                 f"കഴിഞ്ഞ {f['used']} സമാന ആഴ്ചദിവസങ്ങളിലെ ശരാശരി വെച്ച്",
                 f"the average of the last {f['used']} same weekdays")
    return L(lang,
             f"കച്ചവടം നടന്ന കഴിഞ്ഞ {f['used']} ദിവസങ്ങളിലെ ശരാശരി വെച്ച്",
             f"the average of the last {f['used']} days that had orders")


def _not_enough(f, lang):
    return [note(L(lang,
        f"നിർദ്ദേശം നൽകാൻ ഇനിയും കണക്ക് വേണം. ഇതുവരെ {f['days']} ദിവസത്തെ ഓർഡർ കണക്കേ ഉള്ളൂ; "
        "കുറഞ്ഞത് 3 ദിവസത്തെ (നല്ലത് 7+) കച്ചവടം ആയാൽ ഇത് പറഞ്ഞു തരാം. ഊഹിച്ച് പറയുന്നില്ല.",
        f"I need more history to suggest this. There are only {f['days']} day(s) of orders so far; "
        "after at least 3 days (better 7+) I can tell you. I will not guess."))]


# ----------------------------------------------------------------
# answer builders
# ----------------------------------------------------------------

def a_help(lang, greeting=False):
    intro = L(lang,
              "നമസ്കാരം! ഞാൻ നിങ്ങളുടെ ചായക്കടയുടെ സഹായി. നിങ്ങളുടെ കടയിലെ യഥാർത്ഥ കണക്ക് നോക്കി ഉത്തരം പറയാം. ഇങ്ങനെ ചോദിക്കാം:",
              "Hello! I am your tea shop assistant. I answer from your shop's real records. You can ask:")
    ex = L(lang, [
        "ഇന്ന് എത്ര രൂപയുടെ കച്ചവടം നടന്നു?", "ഇന്ന് ഏറ്റവും കൂടുതൽ വിറ്റ ചായ ഏതാണ്?",
        "ഏത് സാധനമാണ് സ്റ്റോക്ക് തീരാറായത്?", "ഇന്ന് എത്ര രൂപ ചെലവായി?",
        "ഈ ആഴ്ചയിലെ കച്ചവടം എങ്ങനെയുണ്ട്?", "നാളെ എത്ര പാൽ വാങ്ങണം?",
        "ഇന്നത്തെ ക്ലോസിങ് സമ്മറി", "ലാഭം എത്ര?"], [
        "How much did we sell today?", "Which tea sold the most today?",
        "Which items are running low?", "How much did we spend today?",
        "How is this week's business?", "How much milk should I buy for tomorrow?",
        "Today's closing summary", "What is my profit?"])
    return [note(intro + "\n• " + "\n• ".join(ex))]


def a_sales(shop, lang, scope):
    start, end, p_start, p_end = _range(scope)
    r = build_report(shop, start, end)
    label = _label(scope, lang)
    s = r["sales"]
    blocks = []

    if s["collected"] == 0 and r["orders"]["count"] == 0:
        blocks.append(fact(L(lang,
            f"{label} രേഖപ്പെടുത്തിയ ഓർഡറോ വിൽപ്പനയോ ഇല്ല.",
            f"{label}: no orders or sales are recorded.")))
    else:
        blocks.append(fact(L(lang,
            f"{label} ആകെ {inr(s['collected'])} വിൽപ്പന (ക്യാഷ് {inr(s['cash'])}, UPI {inr(s['upi_verified'] + s['upi_owner_confirmed'])}). "
            f"{r['orders']['count']} ഓർഡർ, {s['paid_bills']} ബിൽ അടച്ചു"
            + (f", {r['orders']['cancelled']} ഓർഡർ റദ്ദാക്കി." if r['orders']['cancelled'] else "."),
            f"{label}: total sales {inr(s['collected'])} (cash {inr(s['cash'])}, UPI {inr(s['upi_verified'] + s['upi_owner_confirmed'])}). "
            f"{r['orders']['count']} orders, {s['paid_bills']} bills paid"
            + (f", {r['orders']['cancelled']} orders cancelled." if r['orders']['cancelled'] else "."))))

    if scope in ("today", "week") or scope == "month":
        open_n, open_v = _open_bills_value(shop)
        if open_n and scope == "today":
            blocks.append(fact(L(lang,
                f"ഇപ്പോൾ {open_n} തുറന്ന ബിൽ ഉണ്ട് ({inr(open_v)}), ഇത് പണം കിട്ടുന്നത് വരെ വിൽപ്പനയായി കണക്കാക്കില്ല.",
                f"There are {open_n} open bill(s) worth {inr(open_v)}; these are not counted as sales until paid.")))

    if p_start is not None:
        pr = build_report(shop, p_start, p_end, daily_rows=False)
        prev = pr["sales"]["collected"]
        diff = s["collected"] - prev
        word_prev = {"today": ("ഇന്നലെ", "Yesterday"), "yesterday": ("അതിന്റെ തലേന്ന്", "The day before"),
                     "week": ("അതിന് മുമ്പത്തെ 7 ദിവസം", "The 7 days before")}[scope]
        if prev == 0 and pr["orders"]["count"] == 0:
            blocks.append(fact(L(lang, f"{word_prev[0]} താരതമ്യം ചെയ്യാൻ കണക്കില്ല.",
                                 f"No records for {word_prev[1].lower()} to compare with.")))
        else:
            direction = L(lang, "കൂടുതൽ" if diff >= 0 else "കുറവ്", "more" if diff >= 0 else "less")
            tail = L(lang, " (ഇന്ന് ഇനിയും തീർന്നിട്ടില്ല)", " (today is not over yet)") if scope == "today" else ""
            blocks.append(fact(L(lang,
                f"{word_prev[0]} {inr(prev)} ആയിരുന്നു; ഇപ്പോൾ {inr(abs(diff))} {direction}{tail}.",
                f"{word_prev[1]} was {inr(prev)}; now {inr(abs(diff))} {direction}{tail}.")))

    if scope in ("week", "month"):
        days = [d for d in r["daily"] if d["sales"] > 0]
        if days:
            best = max(days, key=lambda d: d["sales"])
            worst = min(days, key=lambda d: d["sales"])
            blocks.append(fact(L(lang,
                f"ഏറ്റവും കൂടുതൽ കച്ചവടം {best['date']} ({inr(best['sales'])}); ഏറ്റവും കുറവ് {worst['date']} ({inr(worst['sales'])}).",
                f"Best day {best['date']} ({inr(best['sales'])}); weakest day {worst['date']} ({inr(worst['sales'])}).")))

    blocks.append(note(L(lang,
        "അടച്ച (paid) ബില്ലുകൾ മാത്രമാണ് വിൽപ്പനയായി കണക്കാക്കുന്നത്.",
        "Only paid bills are counted as sales.")))
    return blocks


def a_ranking(shop, lang, scope, text, least):
    start, end, _, _ = _range(scope)
    sales = _item_sales(shop, start, end)
    _, cat = _menu_maps(shop)
    label = _label(scope, lang)

    want = None
    if has(text, ["ചായ", "chaya", "chai", "tea"]):
        want = "chaya"
    elif has(text, ["പലഹാര", "കടി", "snack", "palahar"]):
        want = "snacks"
    if want:
        sales = {n: v for n, v in sales.items() if cat.get(n, "").lower() == want}

    sold = {n: v for n, v in sales.items() if v["qty"] > 0}
    if not sold:
        return [fact(L(lang, f"{label} വിറ്റ കണക്ക് ഒന്നും ഇല്ല.", f"{label}: nothing has been sold."))]

    if least:
        rows = sorted(sales.items(), key=lambda kv: (kv[1]["qty"], kv[0]))[:5]
        head = L(lang, f"{label} ഏറ്റവും കുറച്ച് വിറ്റവ:", f"{label} - sold the least:")
    else:
        rows = sorted(sold.items(), key=lambda kv: (-kv[1]["qty"], kv[0]))[:5]
        head = L(lang, f"{label} ഏറ്റവും കൂടുതൽ വിറ്റവ:", f"{label} - sold the most:")
    lines = [f"{i}. {n}: {v['qty']} " + L(lang, "എണ്ണം", "pcs") + f" ({inr(v['revenue'])})"
             for i, (n, v) in enumerate(rows, 1)]
    return [fact(head + "\n" + "\n".join(lines))]


def a_stock(shop, lang, text):
    items, _ = _menu_maps(shop)
    one = find_item(text, items)
    if one:
        state = L(lang, "തീർന്നു", "out of stock") if one.stock <= 0 else (
            L(lang, "കുറവാണ്", "low") if one.is_low_stock else L(lang, "മതിയായ സ്റ്റോക്ക് ഉണ്ട്", "fine"))
        return [fact(L(lang,
            f"{one.name}: {one.stock} എണ്ണം സ്റ്റോക്ക് ഉണ്ട് ({state}). അലർട്ട് നില {one.low_stock_threshold}.",
            f"{one.name}: {one.stock} in stock ({state}). Alert level is {one.low_stock_threshold}."))]

    rows = stock_overview(shop)
    if has(text, ["എല്ലാം", "all ", "muzhuvan", "മുഴുവൻ"]):
        lines = [f"• {r['name']}: {r['stock']}" for r in rows]
        return [fact(L(lang, "ഇപ്പോഴത്തെ സ്റ്റോക്ക്:\n", "Current stock:\n") + "\n".join(lines))]
    low = [r for r in rows if r["low"] or r["out"]]
    if not rows:
        return [fact(L(lang, "മെനുവിൽ ഐറ്റങ്ങൾ ഇല്ല.", "There are no menu items."))]
    if not low:
        return [fact(L(lang, "ഒരു സാധനത്തിനും സ്റ്റോക്ക് കുറവില്ല.", "No item is low on stock."))]
    lines = [f"• {r['name']}: " + (L(lang, "തീർന്നു", "OUT") if r["out"] else f"{r['stock']} " + L(lang, "മാത്രം (അലർട്ട് ", "left (alert ") + f"{r['threshold']})")
             for r in low]
    return [fact(L(lang, "സ്റ്റോക്ക് തീരാറായതോ തീർന്നതോ ആയവ:\n", "Low or finished items:\n") + "\n".join(lines))]


def a_expense(shop, lang, scope):
    start, end, _, _ = _range(scope)
    r = build_report(shop, start, end, daily_rows=False)
    label = _label(scope, lang)
    total = r["expenses"]["total"]
    if total == 0:
        return [fact(L(lang, f"{label} ചെലവ് ഒന്നും രേഖപ്പെടുത്തിയിട്ടില്ല.",
                       f"{label}: no expenses are recorded.")),
                note(L(lang, "ചെലവുകൾ 'Expenses' പേജിൽ ചേർത്താൽ ഇവിടെ കാണാം.",
                       "Add expenses on the Expenses page and they will show here."))]
    idx = 0 if lang == "ml" else 1
    lines = [f"• {CATEGORY_LABEL.get(c, (c, c))[idx]}: {inr(a)}"
             for c, a in sorted(r["expenses"]["by_category"].items(), key=lambda kv: -kv[1])]
    return [fact(L(lang, f"{label} ആകെ ചെലവ് {inr(total)}:\n", f"{label} total expenses {inr(total)}:\n") + "\n".join(lines))]


def a_profit(shop, lang, scope):
    start, end, _, _ = _range(scope)
    r = build_report(shop, start, end, daily_rows=False)
    label = _label(scope, lang)
    collected, spent = r["sales"]["collected"], r["expenses"]["total"]
    blocks = [fact(L(lang,
        f"{label}: വിൽപ്പന {inr(collected)}, രേഖപ്പെടുത്തിയ ചെലവ് {inr(spent)}. ഏകദേശ ലാഭം/നഷ്ടം {inr(collected - spent)}.",
        f"{label}: sales {inr(collected)}, recorded expenses {inr(spent)}. Estimated profit/loss {inr(collected - spent)}."))]
    blocks.append(note(L(lang,
        "ഇത് ഏകദേശ കണക്ക് മാത്രമാണ്: വിൽപ്പന - രേഖപ്പെടുത്തിയ ചെലവ്. ചെലവ് മുഴുവൻ ചേർത്തിട്ടില്ലെങ്കിൽ ലാഭം യഥാർത്ഥത്തേക്കാൾ കൂടുതലായി കാണും. ഇത് അക്കൗണ്ടിങ് കണക്കല്ല.",
        "This is an estimate only: sales minus recorded expenses. If some expenses are missing the profit will look higher than reality. It is not an accounting figure.")))
    if spent == 0 and collected > 0:
        blocks.append(suggestion(L(lang,
            "ചെലവ് ഒന്നും ചേർത്തിട്ടില്ല; പാൽ, പഞ്ചസാര തുടങ്ങിയവ ചേർത്താൽ ലാഭം കൂടുതൽ ശരിയാകും.",
            "No expenses are recorded; add milk, sugar etc. for a more realistic profit.")))
    return blocks


def a_closing(shop, lang):
    today = timezone.localdate()
    r = build_report(shop, today, today, daily_rows=False)
    summary = dashboard_summary(shop)
    s = r["sales"]
    blocks = [fact(L(lang,
        f"ഇന്നത്തെ സംഗ്രഹം ({today}):\n"
        f"• വിൽപ്പന {inr(s['collected'])} (ക്യാഷ് {inr(s['cash'])}, UPI {inr(s['upi_verified'] + s['upi_owner_confirmed'])})\n"
        f"• {r['orders']['count']} ഓർഡർ, {s['paid_bills']} ബിൽ അടച്ചു, {r['orders']['cancelled']} റദ്ദാക്കി\n"
        f"• ചെലവ് {inr(r['expenses']['total'])}; ഏകദേശ ലാഭം {inr(r['estimated_profit'])}",
        f"Today's summary ({today}):\n"
        f"• Sales {inr(s['collected'])} (cash {inr(s['cash'])}, UPI {inr(s['upi_verified'] + s['upi_owner_confirmed'])})\n"
        f"• {r['orders']['count']} orders, {s['paid_bills']} bills paid, {r['orders']['cancelled']} cancelled\n"
        f"• Expenses {inr(r['expenses']['total'])}; estimated profit {inr(r['estimated_profit'])}"))]
    if r["best_selling"]:
        b = r["best_selling"][0]
        blocks.append(fact(L(lang, f"ഇന്ന് ഏറ്റവും കൂടുതൽ വിറ്റത്: {b['name']} ({b['qty']} എണ്ണം).",
                             f"Best seller today: {b['name']} ({b['qty']} pcs).")))
    open_n, open_v = _open_bills_value(shop)
    if open_n:
        blocks.append(fact(L(lang, f"ഇനിയും അടയ്ക്കാത്ത {open_n} ബിൽ ഉണ്ട് ({inr(open_v)}).",
                             f"{open_n} bill(s) are still unpaid ({inr(open_v)}).")))
    if summary["pending_orders"]:
        blocks.append(fact(L(lang, f"{summary['pending_orders']} ഓർഡർ ഇപ്പോഴും തയ്യാറായിട്ടില്ല.",
                             f"{summary['pending_orders']} order(s) are not served yet.")))
    if summary["low_stock"]:
        names = ", ".join(x["name"] for x in summary["low_stock"][:6])
        blocks.append(fact(L(lang, f"സ്റ്റോക്ക് കുറവ്: {names}.", f"Low stock: {names}.")))
    tips = []
    if open_n:
        tips.append(L(lang, "അടയ്ക്കുന്നതിന് മുമ്പ് തുറന്ന ബില്ലുകൾ ക്ലോസ് ചെയ്യുക.", "Close the open bills before shutting."))
    if summary["low_stock"]:
        tips.append(L(lang, "നാളത്തേക്ക് സ്റ്റോക്ക് കുറവുള്ളവ വാങ്ങിവെക്കുക.", "Restock the low items for tomorrow."))
    if r["expenses"]["total"] == 0:
        tips.append(L(lang, "ഇന്നത്തെ ചെലവുകൾ ചേർക്കാൻ മറക്കരുത്.", "Do not forget to add today's expenses."))
    if tips:
        blocks.append(suggestion(" ".join(tips)))
    return blocks


def a_prepare(shop, lang):
    f = forecast_tomorrow(shop)
    if not f["enough"]:
        return _not_enough(f, lang)
    items, cat = _menu_maps(shop)
    names_now = {i.name for i in items}
    rows = sorted(((n, v) for n, v in f["per_item"].items() if n in names_now and v >= 0.5),
                  key=lambda kv: -kv[1])[:8]
    if not rows:
        return [note(L(lang, "നാളത്തേക്ക് പറയാൻ മതിയായ വിൽപ്പന ഈ ഐറ്റങ്ങളിൽ ഇല്ല.", "Not enough sales per item to estimate tomorrow."))]
    lines = [f"• {n}: ≈ {math.ceil(v * 1.1)}" for n, v in rows]
    return [suggestion(L(lang,
        f"നാളത്തേക്ക് ഏകദേശം ഇത്ര ഉണ്ടാക്കിവെക്കാം ({_basis_text(f, lang)}, 10% അധികം ചേർത്ത്):\n",
        f"Roughly this much to prepare for tomorrow ({_basis_text(f, lang)}, plus 10% buffer):\n") + "\n".join(lines)),
        note(L(lang, "ഇത് കഴിഞ്ഞ കച്ചവടത്തിൽ നിന്നുള്ള കണക്ക് മാത്രം; മഴ, ഉത്സവം, അവധി എന്നിവ ഇതിൽ ഇല്ല.",
               "This is based only on past sales; weather, festivals and holidays are not included."))]


def a_milk(shop, lang):
    f = forecast_tomorrow(shop)
    if not f["enough"]:
        return _not_enough(f, lang)
    items, cat = _menu_maps(shop)
    cups = sum(v for n, v in f["per_item"].items() if _is_milk_tea(n, cat.get(n, "")))
    cups_r = math.ceil(cups * 1.1)
    if cups_r == 0:
        return [note(L(lang, "ചായയുടെ വിൽപ്പന കണക്കിൽ ഇല്ല.", "There are no tea sales in the records."))]
    blocks = [suggestion(L(lang,
        f"നാളെ ഏകദേശം {cups_r} കപ്പ് പാൽച്ചായ വേണ്ടിവരും ({_basis_text(f, lang)}, 10% അധികം ചേർത്ത്).",
        f"Tomorrow you may need about {cups_r} cups of milk tea ({_basis_text(f, lang)}, plus 10% buffer)."))]
    ml = shop.milk_ml_per_tea
    if ml:
        litres = math.ceil(cups_r * ml / 500) / 2          # round UP to half litres
        blocks.append(suggestion(L(lang,
            f"ഒരു ചായയ്ക്ക് {ml} മില്ലി എന്ന് നിങ്ങൾ നൽകിയ കണക്ക് വെച്ച്, ഏകദേശം {litres:g} ലിറ്റർ പാൽ വാങ്ങാം.",
            f"With {ml} ml per cup (the value you set), buy about {litres:g} litres of milk.")))
    else:
        blocks.append(note(L(lang,
            "പാൽ ലിറ്ററിൽ പറയാൻ ഒരു ചായയ്ക്ക് എത്ര മില്ലി പാൽ പോകുമെന്ന് അറിയണം. Settings ൽ 'ഒരു ചായയ്ക്ക് പാൽ (മില്ലി)' നൽകിയാൽ പറഞ്ഞു തരാം.",
            "To give litres I need to know the milk per cup. Set 'Milk per cup of tea (ml)' in Settings and I will tell you.")))
    return blocks


def a_purchase(shop, lang):
    f = forecast_tomorrow(shop)
    if not f["enough"]:
        return _not_enough(f, lang)
    items, _ = _menu_maps(shop)
    lines = []
    for item in items:
        need = math.ceil(f["per_item"].get(item.name, 0) * 1.1)
        if need and item.stock < need:
            lines.append(f"• {item.name}: " + L(lang,
                f"സ്റ്റോക്ക് {item.stock}, നാളത്തേക്ക് ≈ {need} വേണം, {need - item.stock} എണ്ണം കൂടി ഒരുക്കുക",
                f"stock {item.stock}, need ≈ {need}, prepare {need - item.stock} more"))
    if not lines:
        return [suggestion(L(lang, "നാളത്തെ കണക്കനുസരിച്ച് ഇപ്പോഴത്തെ സ്റ്റോക്ക് മതിയാകും.",
                             "Current stock looks enough for tomorrow's expected sales."))]
    return [suggestion(L(lang, f"നാളത്തേക്ക് ({_basis_text(f, lang)}):\n", f"For tomorrow ({_basis_text(f, lang)}):\n") + "\n".join(lines))]


def a_wastage(shop, lang):
    f = forecast_tomorrow(shop)
    if not f["enough"]:
        return _not_enough(f, lang)
    items, _ = _menu_maps(shop)
    today = timezone.localdate()
    recent = [d for d in f["active"] if d >= today - timedelta(days=7)]
    lines = []
    for item in items:
        week_qty = sum(f["per_day"][d].get(item.name, 0) for d in recent)
        avg = sum(f["per_day"][d].get(item.name, 0) for d in f["active"]) / len(f["active"])
        if item.stock > 0 and week_qty == 0:
            lines.append("• " + L(lang, f"{item.name}: 7 ദിവസമായി വിൽപ്പന ഇല്ല, {item.stock} എണ്ണം സ്റ്റോക്കിൽ ഇരിക്കുന്നു. കൂടുതൽ വാങ്ങരുത്.",
                                  f"{item.name}: no sales in 7 days, {item.stock} sitting in stock. Do not buy more."))
        elif item.stock >= 10 and avg > 0 and item.stock > avg * 3:
            lines.append("• " + L(lang, f"{item.name}: ദിവസം ശരാശരി {avg:.0f} വിൽക്കുന്നു, സ്റ്റോക്ക് {item.stock} (3 ദിവസത്തിലേറെ). കുറച്ച് വാങ്ങിയാൽ മതി.",
                                  f"{item.name}: sells about {avg:.0f}/day, stock is {item.stock} (over 3 days' worth). Buy less."))
    blocks = []
    if lines:
        blocks.append(suggestion(L(lang, "നഷ്ടം/പാഴാകൽ കുറയ്ക്കാൻ:\n", "To cut waste:\n") + "\n".join(lines)))
    else:
        blocks.append(suggestion(L(lang, "സ്റ്റോക്ക് കണക്കിൽ അധികം കെട്ടിക്കിടക്കുന്ന ഐറ്റം കാണുന്നില്ല.",
                                   "No item looks overstocked in the stock records.")))
    blocks.append(note(L(lang,
        "ഉണ്ടാക്കിയിട്ട് ബാക്കി വരുന്നത് (wastage) സിസ്റ്റത്തിൽ രേഖപ്പെടുത്തുന്നില്ല; അതുകൊണ്ട് ഇത് വിൽപ്പന-സ്റ്റോക്ക് കണക്കിൽ നിന്നുള്ള ഏകദേശ സൂചന മാത്രം.",
        "Wastage after preparing is not recorded in the system, so this is only a hint from sales and stock figures.")))
    return blocks


def a_improve(shop, lang):
    today = timezone.localdate()
    start = today - timedelta(days=6)
    r = build_report(shop, start, today, daily_rows=False)
    items, cat = _menu_maps(shop)
    tips = []
    total_orders = r["orders"]["count"] + r["orders"]["cancelled"]
    if total_orders >= 10 and r["orders"]["cancelled"] / total_orders > 0.1:
        tips.append(L(lang, f"7 ദിവസത്തിൽ {r['orders']['cancelled']} ഓർഡർ റദ്ദാക്കി ({total_orders}-ൽ). കാരണം നോക്കുക (സ്റ്റോക്ക് തീർന്നതാണോ?).",
                      f"{r['orders']['cancelled']} of {total_orders} orders were cancelled in 7 days. Check why (stock-outs?)."))
    if r["sales"]["collected"] > 0 and r["expenses"]["total"] > 0.7 * r["sales"]["collected"]:
        tips.append(L(lang, f"7 ദിവസത്തെ ചെലവ് ({inr(r['expenses']['total'])}) വിൽപ്പനയുടെ 70% ത്തിലേറെ ആണ് ({inr(r['sales']['collected'])}). വലിയ ചെലവുകൾ പരിശോധിക്കുക.",
                      f"Expenses ({inr(r['expenses']['total'])}) are over 70% of sales ({inr(r['sales']['collected'])}) in 7 days. Review the big costs."))
    best = r["best_selling"][0]["name"] if r["best_selling"] else None
    for it in items:
        if it.name == best and (it.is_low_stock or it.is_out_of_stock):
            tips.append(L(lang, f"നന്നായി വിൽക്കുന്ന {it.name} ന് സ്റ്റോക്ക് കുറവാണ് ({it.stock}); തീർന്നാൽ വിൽപ്പന നഷ്ടപ്പെടും.",
                          f"Your best seller {it.name} is low ({it.stock}); running out means lost sales."))
    sales = _item_sales(shop, start, today)
    dead = [n for n, v in sales.items() if v["qty"] == 0]
    if dead and r["orders"]["count"] >= 10:
        tips.append(L(lang, "7 ദിവസമായി വിൽക്കാത്തവ: " + ", ".join(dead[:5]) + ". വിലയോ സ്ഥാനമോ മാറ്റി നോക്കാം, അല്ലെങ്കിൽ മെനുവിൽ നിന്ന് ഒഴിവാക്കാം.",
                      "Not sold in 7 days: " + ", ".join(dead[:5]) + ". Try a new price or position, or remove them."))
    if not tips:
        if r["orders"]["count"] < 10:
            return [note(L(lang, "ഉപദേശം തരാൻ ഇനിയും കണക്ക് വേണം (കഴിഞ്ഞ 7 ദിവസത്തിൽ 10 ഓർഡറിലും കുറവ്).",
                           "Not enough data for advice yet (fewer than 10 orders in the last 7 days)."))]
        return [suggestion(L(lang, "കഴിഞ്ഞ 7 ദിവസത്തെ കണക്കിൽ പ്രത്യേകം ശ്രദ്ധിക്കേണ്ടത് ഒന്നും കാണുന്നില്ല. നന്നായി പോകുന്നു!",
                             "Nothing needs special attention in the last 7 days. Going well!"))]
    return [suggestion(L(lang, "കഴിഞ്ഞ 7 ദിവസത്തെ കണക്ക് നോക്കി:\n", "Based on the last 7 days:\n") + "\n".join("• " + t for t in tips))]


def a_unknown(lang):
    return [note(L(lang,
        "ക്ഷമിക്കണം, ആ ചോദ്യം എനിക്ക് മനസ്സിലായില്ല. ഊഹിച്ച് തെറ്റായ കണക്ക് പറയാൻ ഞാൻ ആഗ്രഹിക്കുന്നില്ല. ഇങ്ങനെ ചോദിച്ചു നോക്കൂ:\n"
        "• ഇന്ന് എത്ര രൂപയുടെ കച്ചവടം നടന്നു?\n• ഏത് സാധനമാണ് സ്റ്റോക്ക് തീരാറായത്?\n• ഇന്ന് എത്ര രൂപ ചെലവായി?\n• നാളെ എത്ര പാൽ വാങ്ങണം?",
        "Sorry, I did not understand that, and I do not want to guess and give a wrong figure. Try:\n"
        "• How much did we sell today?\n• Which items are running low?\n• How much did we spend today?\n• How much milk should I buy tomorrow?"))]


# ----------------------------------------------------------------
# entry point
# ----------------------------------------------------------------

def answer(shop, message):
    message = (message or "").strip()[:300]
    lang = detect_language(message)
    t = message.lower()

    if not t:
        return {"lang": lang, "blocks": a_help(lang)}

    scope = _scope(t)

    if len(t) <= 25 and has(t, ["hi", "hello", "hey", "നമസ്കാരം", "ഹലോ", "namaskaram", "help", "സഹായം", "sahayam"]):
        return {"lang": lang, "blocks": a_help(lang, greeting=True)}

    if has(t, ["ക്ലോസ", "closing", "closing summary", "സമ്മറി", "സംഗ്രഹം", "summary", "day end", "end of day", "innathe vivaram"]) \
            and scope == "today":
        return {"lang": lang, "blocks": a_closing(shop, lang)}

    if has(t, ["ലാഭ", "laabham", "labham", "profit", "loss", "നഷ്ടം", "nashtam"]) and not has(t, ["വേസ്റ്റ്", "waste"]):
        return {"lang": lang, "blocks": a_profit(shop, lang, scope)}

    if has(t, ["വേസ്റ്റ്", "waste", "wastage", "പാഴ്", "പാഴാ"]):
        return {"lang": lang, "blocks": a_wastage(shop, lang)}

    if has(t, ["improve", "suggest", "advice", "tips", "upadesham", "ഉപദേശ", "മെച്ചപ്പെട", "നിർദ്ദേശ", "business improvement"]):
        return {"lang": lang, "blocks": a_improve(shop, lang)}

    if has(t, ["ചെലവ്", "ചെലവാ", "chelav", "cheleev", "expense", "spend", "spent", "kharchu", "cost"]):
        return {"lang": lang, "blocks": a_expense(shop, lang, scope)}

    tomorrow = has(t, ["നാളെ", "naale", "nale", "tomorrow"])
    buy = has(t, ["വാങ്ങ", "vang", "vaang", "buy", "purchase", "restock", "order more"])
    make = has(t, ["ഉണ്ടാക്ക", "undakk", "prepare", "make", "തയ്യാറാക്ക", "preparation"])

    if has(t, ["പാൽ", "paal", "milk"]) and (tomorrow or buy or has(t, ["എത്ര", "ethra", "how much", "how many"])):
        return {"lang": lang, "blocks": a_milk(shop, lang)}

    if tomorrow or make:
        if buy and not make:
            return {"lang": lang, "blocks": a_purchase(shop, lang)}
        return {"lang": lang, "blocks": a_prepare(shop, lang)}
    if buy:
        return {"lang": lang, "blocks": a_purchase(shop, lang)}

    least = has(t, ["ഏറ്റവും കുറവ്", "ഏറ്റവും കുറച്ച്", "കുറവ് വിറ്റ", "കുറച്ച് വിറ്റ", "least", "worst", "slow", "lowest",
                    "kuravu", "kuravaayi", "വിറ്റുപോകാത്ത", "വിറ്റു പോകാത്ത", "not selling"])
    most = has(t, ["ഏറ്റവും കൂടുതൽ", "കൂടുതൽ വിറ്റ", "best", "top", "most", "athikam", "kooduthal", "popular", "ഹിറ്റ്"])
    if least or most:
        return {"lang": lang, "blocks": a_ranking(shop, lang, scope, t, least)}

    if has(t, ["സ്റ്റോക്ക്", "stock", "തീരാറായ", "theera", "theer", "ബാക്കി", "baki", "availab", "ലഭ്യ", "ഉണ്ടോ", "undo"]):
        return {"lang": lang, "blocks": a_stock(shop, lang, t)}

    items, _ = _menu_maps(shop)
    if find_item(t, items) and has(t, ["എത്ര", "ethra", "how many", "how much"]):
        return {"lang": lang, "blocks": a_stock(shop, lang, t)}

    if has(t, ["കച്ചവട", "വിൽപ്പ", "വിൽപ", "വില്പ", "വിറ്റ", "വരുമാന", "രൂപ", "ഓർഡർ", "sales", "sold", "revenue", "income",
               "collection", "earn", "order", "kachavad", "kachodam", "vilpana", "varumanam", "roopa", "rupa",
               "എങ്ങനെ", "engane", "trend", "how is", "how are", "how much", "ethra", "എത്ര", "business"]):
        return {"lang": lang, "blocks": a_sales(shop, lang, scope)}

    return {"lang": lang, "blocks": a_unknown(lang)}
