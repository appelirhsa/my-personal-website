"""Customer emails for the Appelirhsa store.

Every email is sent as plain text plus a branded HTML version (table layout and inline styles so it works in Gmail,
Outlook and phone clients; no emoji). All customer-supplied text is HTML-escaped. All wording lives in this file.

Legal content: seller identity and contact details, VAT status, links to the Terms of Sale, Shipping and returns and
Privacy Policy, the statutory cooling-off period, and a statement that these are service messages (no marketing).
This is not legal advice; have the wording reviewed by a South African lawyer before relying on it.
"""
from __future__ import annotations

from html import escape as e

SITE_URL = "https://appelirhsa.co.za"  # set from the app at start-up (Store.__init__)

INK, ACCENT, MUTED, LINE, BG = "#111827", "#6d3cf0", "#6b7280", "#e5e7eb", "#f3f4f6"
FONT = "-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"

LOGO_CID = "appelirhsa-logo"  # the logo is attached inside each email so it shows without "load images"
LOGO_SRC = f"cid:{LOGO_CID}"

PAY_LABEL = {"payfast": "Card or instant EFT (PayFast)", "eft": "Manual EFT", "free": "No payment required"}


def first(name: str) -> str:
    return (name or "").strip().split(" ")[0] or "there"


# ------------------------------------------------------------------------------------------------ building blocks
def _seller_line(cfg: dict) -> str:
    bits = [cfg.get("seller_name"), cfg.get("seller_address")]
    return ", ".join(b for b in bits if b)


def _links(cfg: dict) -> list[tuple[str, str]]:
    s = SITE_URL
    return [("Terms of Sale", f"{s}/terms-of-sale"), ("Shipping and returns", f"{s}/shipping-returns"), ("Privacy Policy", f"{s}/privacy")]


def _signature_text(cfg: dict) -> list[str]:
    name = cfg.get("mail_signoff") or "Aphiwe"
    store = cfg.get("store_name") or "Appelirhsa"
    lines = ["Warm regards,", "", name]
    if cfg.get("mail_title"):
        lines.append(cfg["mail_title"])
    lines.append(store)
    contact = [x for x in (cfg.get("seller_phone"), cfg.get("seller_email")) if x]
    if contact:
        lines.append("  |  ".join(contact))
    lines.append(SITE_URL)
    return lines


def _legal_text(cfg: dict) -> list[str]:
    out = ["--"]
    seller = _seller_line(cfg)
    if seller:
        out.append(f"Sold by {seller}. The seller is not registered for VAT.")
    out.append("This is a service message about your account or order. We do not send marketing email.")
    out.append("Your personal information is handled as described in our Privacy Policy.")
    out += [f"{a}: {b}" for a, b in _links(cfg)]
    return out


def _signature_html(cfg: dict) -> str:
    name = e(cfg.get("mail_signoff") or "Aphiwe")
    store = e(cfg.get("store_name") or "Appelirhsa")
    title = f'<div style="font-size:14px;color:{MUTED};line-height:1.5">{e(cfg["mail_title"])}</div>' if cfg.get("mail_title") else ""
    parts = []
    if cfg.get("seller_phone"):
        parts.append(f'<a href="tel:{e(cfg["seller_phone"].replace(" ", ""), quote=True)}" style="color:{INK};text-decoration:none">{e(cfg["seller_phone"])}</a>')
    if cfg.get("seller_email"):
        parts.append(f'<a href="mailto:{e(cfg["seller_email"], quote=True)}" style="color:{INK};text-decoration:none">{e(cfg["seller_email"])}</a>')
    parts.append(f'<a href="{e(SITE_URL, quote=True)}" style="color:{ACCENT};text-decoration:none">{e(SITE_URL.replace("https://", ""))}</a>')
    return f"""<table role="presentation" cellspacing="0" cellpadding="0" style="margin-top:28px"><tr>
<td style="padding-right:14px;vertical-align:top"><img src="{LOGO_SRC}" width="44" height="44" alt="{store}" style="display:block;border:0;border-radius:10px"></td>
<td style="border-left:3px solid {ACCENT};padding-left:14px;font-family:{FONT}">
<div style="font-size:15px;color:{MUTED};margin-bottom:6px">Warm regards,</div>
<div style="font-size:16px;font-weight:700;color:{INK};line-height:1.3">{name}</div>{title}
<div style="font-size:14px;color:{INK};line-height:1.5">{store}</div>
<div style="font-size:13px;color:{MUTED};line-height:1.7;margin-top:4px">{"  &nbsp;|&nbsp;  ".join(parts)}</div>
</td></tr></table>"""


def _legal_html(cfg: dict) -> str:
    seller = _seller_line(cfg)
    links = " &nbsp;&middot;&nbsp; ".join(f'<a href="{e(b, quote=True)}" style="color:{MUTED};text-decoration:underline">{e(a)}</a>' for a, b in _links(cfg))
    sold = f"Sold by {e(seller)}. The seller is not registered for VAT.<br>" if seller else ""
    return (f'{sold}This is a service message about your account or order. We do not send marketing email.<br>'
            f'Your personal information is handled as described in our Privacy Policy.<br><br>{links}')


def _details_html(details: list[tuple[str, str]]) -> str:
    if not details:
        return ""
    rows = "".join(
        f'<tr><td style="padding:6px 0;font-size:13px;color:{MUTED};width:38%;vertical-align:top">{e(a)}</td>'
        f'<td style="padding:6px 0;font-size:14px;color:{INK};vertical-align:top">{e(b)}</td></tr>' for a, b in details)
    return (f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{BG};border-radius:12px;margin:6px 0 22px">'
            f'<tr><td style="padding:12px 18px"><table role="presentation" width="100%" cellspacing="0" cellpadding="0">{rows}</table></td></tr></table>')


def _items_html(rows: list[tuple[str, str]], totals: list[tuple[str, str]], grand: tuple[str, str] | None) -> str:
    if not rows:
        return ""
    tr = "".join(
        f'<tr><td style="padding:11px 0;border-bottom:1px solid {LINE};font-size:15px;color:{INK}">{e(a)}</td>'
        f'<td style="padding:11px 0;border-bottom:1px solid {LINE};font-size:15px;color:{INK};text-align:right;white-space:nowrap">{e(b)}</td></tr>' for a, b in rows)
    tr += "".join(
        f'<tr><td style="padding:8px 0 0;font-size:14px;color:{MUTED}">{e(a)}</td>'
        f'<td style="padding:8px 0 0;font-size:14px;color:{MUTED};text-align:right;white-space:nowrap">{e(b)}</td></tr>' for a, b in totals)
    if grand:
        tr += (f'<tr><td style="padding:14px 0 0;font-size:17px;font-weight:700;color:{INK}">{e(grand[0])}</td>'
               f'<td style="padding:14px 0 0;font-size:17px;font-weight:700;color:{INK};text-align:right;white-space:nowrap">{e(grand[1])}</td></tr>')
    return f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="margin:6px 0 26px">{tr}</table>'


def build(cfg: dict, heading: str, paras: list[str], *, subject: str, preheader: str = "", label: str = "",
          button: tuple[str, str] | None = None, details: list[tuple[str, str]] | None = None,
          items: list[tuple[str, str]] | None = None, totals: list[tuple[str, str]] | None = None,
          grand: tuple[str, str] | None = None, rights: str = "", note: bool = False, security: str = ""
          ) -> tuple[str, str, str]:
    """Return (subject, plain text, html)."""
    store = cfg.get("store_name") or "Appelirhsa"
    ps = (cfg.get("mail_note") or "").strip() if note else ""

    # ---------------- plain text
    t: list[str] = [heading, "=" * min(len(heading), 60), ""]
    for p in paras:
        t += [p, ""]
    if details:
        t += [f"{a}: {b}" for a, b in details] + [""]
    if items:
        t += [f"  {a}  {b}" for a, b in items]
        t += [f"  {a}  {b}" for a, b in (totals or [])]
        if grand:
            t.append(f"  {grand[0]}  {grand[1]}")
        t.append("")
    if button:
        t += [f"{button[0]}: {button[1]}", ""]
    if rights:
        t += [rights, ""]
    if security:
        t += [security, ""]
    if ps:
        t += [ps, ""]
    t += _signature_text(cfg) + [""] + _legal_text(cfg)

    # ---------------- html
    body = "".join(f'<p style="margin:0 0 16px;font-size:16px;line-height:1.65;color:{INK}">{e(p).replace(chr(10), "<br>")}</p>' for p in paras)
    btn = ""
    if button:
        btn = (f'<table role="presentation" cellspacing="0" cellpadding="0" style="margin:10px 0 8px"><tr><td style="background:{ACCENT};border-radius:999px">'
               f'<a href="{e(button[1], quote=True)}" style="display:inline-block;padding:14px 30px;font-size:16px;font-weight:700;color:#ffffff;text-decoration:none;font-family:{FONT}">{e(button[0])}</a>'
               f'</td></tr></table>'
               f'<p style="margin:10px 0 24px;font-size:12px;line-height:1.5;color:{MUTED}">Button not working? Copy this link into your browser:<br>'
               f'<a href="{e(button[1], quote=True)}" style="color:{MUTED};word-break:break-all">{e(button[1])}</a></p>')
    box = lambda txt: (f'<p style="margin:0 0 18px;padding:14px 16px;background:{BG};border-radius:10px;font-size:13px;line-height:1.6;color:{MUTED}">{e(txt)}</p>')
    html = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"><title>{e(subject)}</title></head>
<body style="margin:0;padding:0;background:{BG};font-family:{FONT};-webkit-text-size-adjust:100%">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{e(preheader or heading)}</div>
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:{BG}"><tr><td align="center" style="padding:28px 12px">
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="max-width:600px">
<tr><td style="padding:0 4px 16px"><table role="presentation" cellspacing="0" cellpadding="0"><tr>
<td style="vertical-align:middle"><img src="{LOGO_SRC}" width="40" height="40" alt="" style="display:block;border:0;border-radius:9px"></td>
<td style="vertical-align:middle;padding-left:12px;font-size:20px;font-weight:700;letter-spacing:-.02em;color:{INK};font-family:{FONT}">{e(store)}</td></tr></table></td></tr>
<tr><td style="background:#ffffff;border-radius:16px;border-top:4px solid {ACCENT};padding:34px 34px 30px;font-family:{FONT}">
{f'<div style="font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:{ACCENT};margin-bottom:10px">{e(label)}</div>' if label else ''}
<h1 style="margin:0 0 20px;font-size:26px;line-height:1.25;color:{INK};font-weight:700">{e(heading)}</h1>
{body}{_details_html(details or [])}{_items_html(items or [], totals or [], grand)}{btn}{box(rights) if rights else ''}{box(security) if security else ''}
{f'<p style="margin:0 0 6px;font-size:15px;line-height:1.6;color:{MUTED};font-style:italic">{e(ps)}</p>' if ps else ''}
{_signature_html(cfg)}
</td></tr>
<tr><td style="padding:20px 8px 6px;font-size:12px;line-height:1.7;color:{MUTED};text-align:center;font-family:{FONT}">{_legal_html(cfg)}</td></tr>
</table></td></tr></table></body></html>"""
    return subject, "\n".join(t), html


# ------------------------------------------------------------------------------------------------ helpers for orders
def _order_parts(cfg: dict, o: dict, rand):
    items = [(f"{i['qty']} x {i['title']}", rand(i["unit_cents"] * i["qty"])) for i in o["items"]]
    totals = [("Subtotal", rand(o["subtotal_cents"]))]
    if o.get("discount_cents"):
        totals.append((f"Discount {o.get('discount_code') or ''}".strip(), "-" + rand(o["discount_cents"])))
    if o.get("shipping_cents"):
        totals.append(("Delivery", rand(o["shipping_cents"])))
    totals.append(("VAT", "Not applicable"))
    return items, totals, ("Total (ZAR)", rand(o["total_cents"]))


def _order_details(o: dict, with_payment: bool = True) -> list[tuple[str, str]]:
    d = [("Order number", o["number"]), ("Order date", (o.get("created") or "")[:10])]
    if with_payment:
        d.append(("Payment", PAY_LABEL.get(o["payment_method"], o["payment_method"].title())))
    a = o.get("address") or {}
    if a.get("line1"):
        d.append(("Delivery address", ", ".join(x for x in (a.get("line1"), a.get("line2"), a.get("suburb"), a.get("city"), a.get("postcode")) if x)))
    elif o.get("shipping_method") == "collect":
        d.append(("Delivery", "Collection"))
    when = " ".join(x for x in (o.get("preferred_date"), o.get("preferred_time")) if x)
    if when:
        d.append(("Preferred booking time", when))
    return [(a, b) for a, b in d if b]


def _rights(cfg: dict, o: dict) -> str:
    days = cfg.get("return_days", 7)
    mail = cfg.get("seller_email") or "me"
    return (f"Your rights: you may cancel an online purchase within {days} days without giving a reason (goods: from the day you receive them; "
            f"services: from the day we agreed). To cancel, email {mail} with your order number. This right does not apply to digital files once "
            "you have started downloading them, to services that have already begun with your agreement, or to goods made to your specification. "
            "Defective goods can be returned within 6 months under the Consumer Protection Act. See the Shipping and returns page for full details.")


# ------------------------------------------------------------------------------------------------ the emails
def welcome(cfg: dict, name: str, site_url: str):
    store = cfg["store_name"]
    return build(cfg, f"Welcome to {store}, {first(name)}",
                 [f"Hi {first(name)},", "Thank you for creating your account. I am glad to have you here.",
                  "With your account you can follow your orders, download your digital purchases again, and check out faster next time."],
                 subject=f"Welcome to {store}, {first(name)}", preheader="Your account is ready.", label="Account created",
                 button=("Open my account", f"{site_url}/account"),
                 security="If you did not create this account, please reply to this email and I will remove it.")


def reset(cfg: dict, name: str, link: str):
    store = cfg["store_name"]
    return build(cfg, "Choose a new password",
                 [f"Hi {first(name)},", "We received a request to reset the password for your account. "
                  "Use the button below to choose a new one. The link works once and expires in 1 hour."],
                 subject=f"Reset your {store} password", preheader="This link expires in 1 hour.", label="Password reset",
                 button=("Choose a new password", link),
                 security="If you did not ask for this, you can safely ignore this email. Your password has not been changed. "
                          "Never share this link with anyone.")


def order_placed(cfg: dict, o: dict, link: str, rand):
    n = first(o["name"])
    paras = [f"Hi {n},", f"Thank you for your order. This email confirms that we have received order {o['number']}."]
    paid = o["payment_status"] == "paid"
    if o["payment_method"] == "eft" and not paid:
        paras.append(f"To complete your order, please pay by EFT using the banking details below. Use {o['number']} as your payment reference.")
        if cfg.get("eft_instructions"):
            paras.append(cfg["eft_instructions"])
        paras.append("Your order is only processed once your payment reflects. I will email you as soon as it does.")
    elif paid:
        paras.append("Your order is already paid for, so there is nothing more you need to do right now.")
    else:
        paras.append("Your order is waiting for payment. If your card payment was interrupted, you can continue it securely from your order page.")
    items, totals, grand = _order_parts(cfg, o, rand)
    return build(cfg, f"Thank you for your order, {n}", paras, subject=f"Order confirmation {o['number']}",
                 preheader=f"We have received order {o['number']}.", label="Order confirmation",
                 details=_order_details(o), items=items, totals=totals, grand=grand,
                 button=("View my order", link), rights=_rights(cfg, o), note=True)


def order_paid(cfg: dict, o: dict, link: str, rand):
    n = first(o["name"])
    kinds = {i["kind"] for i in o["items"]}
    paras = [f"Hi {n},", f"We have received your payment for order {o['number']}. Thank you."]
    if "digital" in kinds:
        paras.append("Your digital files are ready. Open your order page to download them. "
                     f"Each file can be downloaded up to {cfg.get('download_limit', 5)} times, so please save them somewhere safe.")
    if "physical" in kinds:
        if o.get("shipping_method") == "delivery":
            paras.append("I will pack your items and send them to your delivery address. You will receive another email when your order is on its way.")
        else:
            paras.append(cfg.get("collection_note") or "Collection is by arrangement. I will contact you to agree a time.")
    if "service_fixed" in kinds:
        paras.append("Your booking is confirmed. I will contact you personally to confirm the exact time.")
    items, totals, grand = _order_parts(cfg, o, rand)
    return build(cfg, f"Payment received, thank you {n}", paras, subject=f"Payment receipt for order {o['number']}",
                 preheader="Your payment has been received.", label="Payment receipt",
                 details=_order_details(o), items=items, totals=totals, grand=grand,
                 button=("Open my order", link), rights=_rights(cfg, o), note=True)


def order_fulfilled(cfg: dict, o: dict, link: str):
    n = first(o["name"])
    paras = [f"Hi {n},", f"Order {o['number']} has been completed."]
    details = [("Order number", o["number"])]
    if o.get("tracking"):
        paras.append("Here are your delivery or tracking details.")
        details.append(("Tracking", o["tracking"]))
    paras.append("If anything is not right, simply reply to this email and I will sort it out.")
    return build(cfg, "Your order is on its way" if o.get("tracking") else "Your order is complete", paras,
                 subject=f"Update on your order {o['number']}", preheader="Your order has been completed.",
                 label="Order update", details=details, button=("View my order", link), note=True)


def enquiry_ack(cfg: dict, name: str, topic: str, message: str):
    paras = [f"Hi {first(name)},", f"Thank you for getting in touch{' about ' + topic if topic else ''}. I have your message and will reply "
             "personally, usually within two working days.", "For your records, this is what you sent me:"]
    return build(cfg, "I have received your message", paras, subject="I have received your enquiry",
                 preheader="I will reply personally.", label="Enquiry received",
                 details=[("Your message", message.strip()[:600])],
                 security="Your details are only used to reply to this enquiry, as set out in our Privacy Policy.")