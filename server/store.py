"""Store: products, digital downloads, services (fixed price or quote), orders, discounts and PayFast.

Design notes
- Money is always integer cents (ZAR). The browser never sends a price; the server prices every cart itself.
- Orders, stock and enquiries live in SQLite (data/store.db) because they change often.
  The catalogue (products, discounts, settings) is also snapshotted to content/store-catalog.json and committed to
  GitHub, so a lost server can be restored. Customer data and orders are NEVER committed to GitHub.
- Card details never touch this server: card payments happen on PayFast's hosted page.
- Digital files are kept outside the public folder (data/downloads) and served only to paid orders via a secret link.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import smtplib
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, parseaddr
from pathlib import Path
from typing import Literal
from urllib.parse import quote_plus, urlencode

import httpx
import jwt
from fastapi import BackgroundTasks, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel, Field, field_validator
from starlette.concurrency import run_in_threadpool

import mailer

KINDS = ("physical", "digital", "service_fixed", "service_quote")
KIND_LABEL = {"physical": "Product", "digital": "Digital download", "service_fixed": "Service (fixed price)",
              "service_quote": "Service (quote)"}
DIGITAL_EXT = {".pdf", ".zip", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv", ".epub", ".mp3", ".mp4"}
MAX_DIGITAL = 50 * 1024 * 1024
MAX_QTY = 10
PROVIDERS = {
    "google": {"label": "Google", "auth": "https://accounts.google.com/o/oauth2/v2/auth", "token": "https://oauth2.googleapis.com/token",
               "scope": "openid email profile"},
    "github": {"label": "GitHub", "auth": "https://github.com/login/oauth/authorize", "token": "https://github.com/login/oauth/access_token",
               "scope": "read:user user:email"},
}


def provider_creds(name: str) -> tuple[str, str]:
    return os.environ.get(f"{name.upper()}_CLIENT_ID", ""), os.environ.get(f"{name.upper()}_CLIENT_SECRET", "")

DEFAULT_SETTINGS = {
    "enabled": True,
    "store_name": "Appelirhsa",
    "tagline": "Products and services you can trust",
    "announcement": "",
    "banner_title": "Quality products and expert services",
    "banner_text": "Shop physical products, instant digital downloads and professional services, all in one place.",
    "banner_image": "",
    "intro": "Products and services, made and delivered personally.",
    "seller_name": "", "seller_address": "", "seller_email": "", "seller_phone": "",
    "shipping_flat_cents": 9900,
    "free_shipping_over_cents": 0,
    "allow_collection": True,
    "collection_note": "Collection by arrangement after your order is confirmed.",
    "eft_instructions": "",
    "notify_email": "",
    "mail_signoff": "Aphiwe",
    "mail_title": "Founder",
    "mail_note": "",
    "download_limit": 5,
    "return_days": 7,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS products(
  id TEXT PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '', price_cents INTEGER, compare_at_cents INTEGER,
  images TEXT NOT NULL DEFAULT '[]', category TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'draft',
  stock INTEGER, digital_file TEXT NOT NULL DEFAULT '', sku TEXT NOT NULL DEFAULT '', featured INTEGER NOT NULL DEFAULT 0,
  duration TEXT NOT NULL DEFAULT '', created TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS discounts(
  code TEXT PRIMARY KEY, type TEXT NOT NULL, value INTEGER NOT NULL, min_cents INTEGER NOT NULL DEFAULT 0,
  max_uses INTEGER, uses INTEGER NOT NULL DEFAULT 0, expires TEXT, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT, number TEXT UNIQUE, token TEXT NOT NULL,
  payment_status TEXT NOT NULL DEFAULT 'pending', fulfilment TEXT NOT NULL DEFAULT 'unfulfilled',
  payment_method TEXT NOT NULL, name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
  shipping_method TEXT NOT NULL DEFAULT 'none', address TEXT NOT NULL DEFAULT '{}',
  preferred_date TEXT NOT NULL DEFAULT '', preferred_time TEXT NOT NULL DEFAULT '',
  customer_note TEXT NOT NULL DEFAULT '', admin_note TEXT NOT NULL DEFAULT '', tracking TEXT NOT NULL DEFAULT '',
  subtotal_cents INTEGER NOT NULL, discount_code TEXT NOT NULL DEFAULT '', discount_cents INTEGER NOT NULL DEFAULT 0,
  shipping_cents INTEGER NOT NULL DEFAULT 0, total_cents INTEGER NOT NULL, pf_payment_id TEXT NOT NULL DEFAULT '',
  terms_accepted_at TEXT NOT NULL, created TEXT NOT NULL, paid_at TEXT);
CREATE TABLE IF NOT EXISTS order_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  product_id TEXT NOT NULL, title TEXT NOT NULL, kind TEXT NOT NULL, qty INTEGER NOT NULL, unit_cents INTEGER NOT NULL,
  digital_file TEXT NOT NULL DEFAULT '', download_token TEXT, downloads INTEGER NOT NULL DEFAULT 0);
CREATE UNIQUE INDEX IF NOT EXISTS ix_dl ON order_items(download_token) WHERE download_token IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_oi ON order_items(order_id);
CREATE INDEX IF NOT EXISTS ix_orders_email ON orders(lower(email));
CREATE TABLE IF NOT EXISTS enquiries(
  id INTEGER PRIMARY KEY AUTOINCREMENT, product_id TEXT NOT NULL DEFAULT '', product_title TEXT NOT NULL DEFAULT '',
  name TEXT NOT NULL, email TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '', message TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'new', admin_note TEXT NOT NULL DEFAULT '', created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS customers(
  id INTEGER PRIMARY KEY AUTOINCREMENT, email TEXT NOT NULL UNIQUE COLLATE NOCASE, name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
  pw_hash TEXT NOT NULL, pw_version INTEGER NOT NULL DEFAULT 1, created TEXT NOT NULL, last_login TEXT);
CREATE TABLE IF NOT EXISTS identities(
  provider TEXT NOT NULL, subject TEXT NOT NULL, customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  created TEXT NOT NULL, PRIMARY KEY(provider, subject));
CREATE TABLE IF NOT EXISTS pw_resets(
  token_hash TEXT PRIMARY KEY, customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE, expires TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
"""

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[A-Za-z]{2,}$")
CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean(v: str, n: int) -> str:
    return CTRL_RE.sub("", (v or "")).strip()[:n]


def rand(cents: int | None) -> str:
    if cents is None:
        return ""
    return "R" + f"{cents / 100:,.2f}".replace(",", " ")


class Store:
    """All store state and logic. One instance is created by register()."""

    def __init__(self, data_dir: Path, root: Path, site_url: str, save_file, client_ip, contact_email):
        self.root, self.site_url = root, site_url
        mailer.SITE_URL = site_url.rstrip("/")
        self.db_path = data_dir / "store.db"
        self.downloads = data_dir / "downloads"
        self.downloads.mkdir(parents=True, exist_ok=True)
        self.catalog_file = root / "content" / "store-catalog.json"
        self.save_file, self.client_ip, self.contact_email = save_file, client_ip, contact_email
        self.rate: dict[str, list[float]] = {}
        self._settings_cache: tuple[float, dict] | None = None
        self.pf_id = os.environ.get("PAYFAST_MERCHANT_ID", "")
        self.pf_key = os.environ.get("PAYFAST_MERCHANT_KEY", "")
        self.pf_pass = os.environ.get("PAYFAST_PASSPHRASE", "")
        self.pf_sandbox = os.environ.get("PAYFAST_SANDBOX", "1") == "1"
        with self.ro() as c:
            c.executescript(SCHEMA)
            cols = {r[1] for r in c.execute("PRAGMA table_info(orders)")}
            if "customer_id" not in cols:
                c.execute("ALTER TABLE orders ADD COLUMN customer_id INTEGER")
            ccols = {r[1] for r in c.execute("PRAGMA table_info(customers)")}
            if "email_verified" not in ccols:
                c.execute("ALTER TABLE customers ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
        self.import_catalog_if_empty()

    # ---- database ------------------------------------------------------------------------------------------
    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, timeout=15, isolation_level=None)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA foreign_keys=ON")
        return c

    @contextmanager
    def ro(self):
        c = self._conn()
        try:
            yield c
        finally:
            c.close()

    @contextmanager
    def tx(self):
        c = self._conn()
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.execute("COMMIT")
        except BaseException:
            if c.in_transaction:
                c.execute("ROLLBACK")
            raise
        finally:
            c.close()

    # ---- settings ------------------------------------------------------------------------------------------
    def settings(self) -> dict:
        if self._settings_cache and time.time() - self._settings_cache[0] < 20:
            return self._settings_cache[1]
        with self.ro() as c:
            saved = {r["key"]: json.loads(r["value"]) for r in c.execute("SELECT key, value FROM settings")}
        merged = {**DEFAULT_SETTINGS, **{k: v for k, v in saved.items() if k in DEFAULT_SETTINGS}}
        if not merged["seller_email"]:
            merged["seller_email"] = self.contact_email()
        self._settings_cache = (time.time(), merged)
        return merged

    def payfast_ready(self) -> bool:
        return bool(self.pf_id and self.pf_key)

    def public_settings(self) -> dict:
        s = self.settings()
        keys = ("enabled", "store_name", "tagline", "announcement", "banner_title", "banner_text", "banner_image", "intro", "seller_name", "seller_address", "seller_email", "seller_phone",
                "allow_collection", "collection_note", "return_days", "free_shipping_over_cents", "shipping_flat_cents")
        out = {k: s[k] for k in keys}
        out["social"] = [{"id": k, "label": v["label"]} for k, v in PROVIDERS.items() if all(provider_creds(k))]
        out["payfast"] = self.payfast_ready()
        out["eft"] = bool(s["eft_instructions"].strip())
        return out

    # ---- catalogue snapshot (GitHub) -----------------------------------------------------------------------
    def snapshot_bytes(self) -> bytes:
        with self.ro() as c:
            data = {
                "products": [dict(r) for r in c.execute("SELECT * FROM products ORDER BY created")],
                "discounts": [dict(r) for r in c.execute("SELECT code,type,value,min_cents,max_uses,expires,active FROM discounts")],
                "settings": {k: v for k, v in self.settings().items()},
            }
        return json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8")

    async def snapshot(self) -> None:
        self._settings_cache = None
        await self.save_file(self.catalog_file, self.snapshot_bytes(), "store: update catalogue")

    def import_catalog_if_empty(self) -> None:
        if not self.catalog_file.exists():
            return
        with self.tx() as c:
            if c.execute("SELECT COUNT(*) FROM products").fetchone()[0]:
                return
            try:
                data = json.loads(self.catalog_file.read_text(encoding="utf-8"))
            except Exception:
                return
            for p in data.get("products", []):
                c.execute("INSERT OR IGNORE INTO products(id,kind,title,summary,description,price_cents,compare_at_cents,images,"
                          "category,status,stock,digital_file,sku,featured,duration,created,updated) VALUES "
                          "(:id,:kind,:title,:summary,:description,:price_cents,:compare_at_cents,:images,:category,:status,"
                          ":stock,:digital_file,:sku,:featured,:duration,:created,:updated)", p)
            for d in data.get("discounts", []):
                c.execute("INSERT OR IGNORE INTO discounts(code,type,value,min_cents,max_uses,expires,active) "
                          "VALUES(:code,:type,:value,:min_cents,:max_uses,:expires,:active)", d)
            for k, v in data.get("settings", {}).items():
                if k in DEFAULT_SETTINGS:
                    c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, json.dumps(v)))

    # ---- rate limiting ------------------------------------------------------------------------------------
    def limit(self, request: Request, bucket: str, n: int, per: int = 3600) -> None:
        key = f"{bucket}:{self.client_ip(request)}"
        t = time.time()
        hits = [x for x in self.rate.get(key, []) if t - x < per]
        if len(hits) >= n:
            raise HTTPException(429, "Too many attempts. Please try again later.")
        hits.append(t)
        self.rate[key] = hits

    # ---- products ------------------------------------------------------------------------------------------
    @staticmethod
    def product_dict(r: sqlite3.Row) -> dict:
        d = dict(r)
        d["images"] = json.loads(d["images"] or "[]")
        d["featured"] = bool(d["featured"])
        d["has_file"] = bool(d["digital_file"])
        d["kind_label"] = KIND_LABEL[d["kind"]]
        return d

    def active_products(self, category: str = "", q: str = "", sort: str = "", limit: int = 96) -> list[dict]:
        sql, args = "SELECT * FROM products WHERE status='active'", []
        if category:
            sql += " AND category=?"
            args.append(category)
        if q:
            like = "%" + q.replace("%", "").replace("_", "") + "%"
            sql += " AND (title LIKE ? OR summary LIKE ? OR category LIKE ? OR description LIKE ?)"
            args += [like] * 4
        order = {"price_asc": "COALESCE(price_cents, 1e12) ASC", "price_desc": "COALESCE(price_cents, -1) DESC",
                 "new": "created DESC"}.get(sort, "featured DESC, created DESC")
        with self.ro() as c:
            rows = c.execute(sql + f" ORDER BY {order} LIMIT {int(limit)}", args).fetchall()
        return [self.product_dict(r) for r in rows]

    def categories(self) -> list[str]:
        with self.ro() as c:
            return [r[0] for r in c.execute("SELECT DISTINCT category FROM products WHERE status='active' AND category!='' ORDER BY 1")]

    def active_product(self, pid: str) -> dict | None:
        with self.ro() as c:
            r = c.execute("SELECT * FROM products WHERE id=? AND status='active'", (pid,)).fetchone()
        return self.product_dict(r) if r else None

    # ---- pricing -------------------------------------------------------------------------------------------
    def find_discount(self, c, code: str, subtotal: int) -> tuple[dict | None, str]:
        code = clean(code, 40).upper()
        if not code:
            return None, ""
        d = c.execute("SELECT * FROM discounts WHERE code=?", (code,)).fetchone()
        if not d or not d["active"]:
            return None, "That discount code is not valid."
        if d["expires"] and d["expires"] < date.today().isoformat():
            return None, "That discount code has expired."
        if d["max_uses"] is not None and d["uses"] >= d["max_uses"]:
            return None, "That discount code has been fully used."
        if subtotal < d["min_cents"]:
            return None, f"This code needs a minimum order of {rand(d['min_cents'])}."
        return dict(d), ""

    def price_cart(self, c, items: list, code: str = "", shipping: str = "delivery") -> dict:
        """Server-side pricing. Returns lines, totals and a list of problems (empty list = good to order)."""
        s = self.settings()
        lines, errors, merged = [], [], {}
        for it in items[:30]:
            pid = clean(str(it.get("id", "")), 80)
            try:
                qty = int(it.get("qty", 1))
            except (TypeError, ValueError):
                qty = 1
            merged[pid] = merged.get(pid, 0) + max(1, qty)
        for pid, qty in merged.items():
            p = c.execute("SELECT * FROM products WHERE id=? AND status='active'", (pid,)).fetchone()
            if not p:
                errors.append("An item in your cart is no longer available.")
                continue
            if p["kind"] == "service_quote" or p["price_cents"] is None:
                errors.append(f"{p['title']} is quote-only. Please send an enquiry instead.")
                continue
            if p["kind"] != "physical":
                qty = 1
            qty = min(qty, MAX_QTY)
            if p["stock"] is not None and qty > p["stock"]:
                errors.append(f"Only {p['stock']} of {p['title']} left in stock." if p["stock"] else f"{p['title']} is sold out.")
                qty = max(0, p["stock"])
                if not qty:
                    continue
            imgs = json.loads(p["images"] or "[]")
            lines.append({"id": p["id"], "title": p["title"], "kind": p["kind"], "qty": qty, "unit_cents": p["price_cents"],
                          "line_cents": p["price_cents"] * qty, "image": imgs[0] if imgs else "", "digital_file": p["digital_file"],
                          "stock": p["stock"]})
        subtotal = sum(x["line_cents"] for x in lines)
        discount, discount_cents, dmsg = None, 0, ""
        if code:
            discount, dmsg = self.find_discount(c, code, subtotal)
            if discount:
                discount_cents = min(subtotal, subtotal * discount["value"] // 100 if discount["type"] == "percent" else discount["value"])
        needs_shipping = any(x["kind"] == "physical" for x in lines)
        method = "none"
        ship = 0
        if needs_shipping:
            method = "collect" if (shipping == "collect" and s["allow_collection"]) else "delivery"
            if method == "delivery":
                free = s["free_shipping_over_cents"]
                ship = 0 if (free and subtotal - discount_cents >= free) else s["shipping_flat_cents"]
        return {"lines": lines, "subtotal_cents": subtotal, "discount_code": discount["code"] if discount else "",
                "discount_cents": discount_cents, "discount_message": dmsg, "shipping_cents": ship,
                "shipping_method": method, "needs_shipping": needs_shipping,
                "has_booking": any(x["kind"] == "service_fixed" for x in lines),
                "total_cents": subtotal - discount_cents + ship, "errors": errors}

    # ---- orders --------------------------------------------------------------------------------------------
    def expire_stale(self) -> None:
        """Cancel unpaid orders after a while and put their stock back."""
        cut_pf = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cut_eft = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.tx() as c:
            rows = c.execute("SELECT id FROM orders WHERE payment_status='pending' AND "
                             "((payment_method='payfast' AND created<?) OR (payment_method!='payfast' AND created<?))",
                             (cut_pf, cut_eft)).fetchall()
            for r in rows:
                self._cancel(c, r["id"])

    def _cancel(self, c, oid: int) -> None:
        o = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
        self._restock(c, oid)
        if o["discount_code"]:
            c.execute("UPDATE discounts SET uses=MAX(0,uses-1) WHERE code=?", (o["discount_code"],))
        c.execute("UPDATE orders SET payment_status='cancelled' WHERE id=?", (oid,))

    @staticmethod
    def _restock(c, oid: int) -> None:
        for it in c.execute("SELECT product_id, qty, kind FROM order_items WHERE order_id=?", (oid,)).fetchall():
            if it["kind"] == "physical":
                c.execute("UPDATE products SET stock=stock+? WHERE id=? AND stock IS NOT NULL", (it["qty"], it["product_id"]))

    def create_order(self, body: "CheckoutIn", customer_id: int | None = None) -> dict:
        s = self.settings()
        if not s["enabled"]:
            raise HTTPException(503, "The store is closed right now.")
        if body.payment == "payfast" and not self.payfast_ready():
            raise HTTPException(422, "Card payment is not available yet.")
        if body.payment == "eft" and not s["eft_instructions"].strip():
            raise HTTPException(422, "EFT payment is not available.")
        self.expire_stale()
        with self.tx() as c:
            cart = self.price_cart(c, body.items, body.discount, body.shipping)
            if cart["errors"] or not cart["lines"]:
                raise HTTPException(422, " ".join(cart["errors"]) or "Your cart is empty.")
            if body.discount and not cart["discount_code"]:
                raise HTTPException(422, cart["discount_message"] or "That discount code is not valid.")
            addr = {}
            if cart["shipping_method"] == "delivery":
                addr = {k: clean(getattr(body.address, k), 120) for k in ("line1", "line2", "suburb", "city", "province", "postcode")}
                if not (addr["line1"] and addr["city"] and addr["postcode"]):
                    raise HTTPException(422, "Please enter your full delivery address.")
            pdate = ""
            if cart["has_booking"]:
                try:
                    d = date.fromisoformat(body.preferred_date)
                except ValueError:
                    raise HTTPException(422, "Please choose a preferred date for your booking.")
                if d < date.today() or d > date.today() + timedelta(days=365):
                    raise HTTPException(422, "Please choose a preferred date within the next year.")
                pdate = d.isoformat()
            total = cart["total_cents"]
            method = "free" if total == 0 else body.payment
            for ln in cart["lines"]:
                if ln["kind"] == "physical" and ln["stock"] is not None:
                    n = c.execute("UPDATE products SET stock=stock-? WHERE id=? AND stock>=?", (ln["qty"], ln["id"], ln["qty"])).rowcount
                    if not n:
                        raise HTTPException(409, f"{ln['title']} just sold out.")
            token = secrets.token_urlsafe(24)
            cur = c.execute(
                "INSERT INTO orders(number,token,payment_method,name,email,phone,shipping_method,address,preferred_date,preferred_time,"
                "customer_note,subtotal_cents,discount_code,discount_cents,shipping_cents,total_cents,terms_accepted_at,created,customer_id) "
                "VALUES('',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (token, method, clean(body.name, 100), body.email.lower(), clean(body.phone, 30), cart["shipping_method"],
                 json.dumps(addr), pdate, clean(body.preferred_time, 60), clean(body.notes, 1000), cart["subtotal_cents"],
                 cart["discount_code"], cart["discount_cents"], cart["shipping_cents"], total, now(), now(), customer_id))
            oid = cur.lastrowid
            number = f"ORD-{1000 + oid}"
            c.execute("UPDATE orders SET number=? WHERE id=?", (number, oid))
            for ln in cart["lines"]:
                dl = secrets.token_urlsafe(24) if (ln["kind"] == "digital" and ln["digital_file"]) else None
                c.execute("INSERT INTO order_items(order_id,product_id,title,kind,qty,unit_cents,digital_file,download_token) "
                          "VALUES(?,?,?,?,?,?,?,?)", (oid, ln["id"], ln["title"], ln["kind"], ln["qty"], ln["unit_cents"],
                                                      ln["digital_file"], dl))
            if cart["discount_code"]:
                c.execute("UPDATE discounts SET uses=uses+1 WHERE code=?", (cart["discount_code"],))
            if total == 0:
                self._mark_paid(c, oid, "free", "")
        return {"id": oid, "number": number, "token": token, "total_cents": total, "method": method}

    def _mark_paid(self, c, oid: int, how: str, ref: str) -> bool:
        o = c.execute("SELECT payment_status FROM orders WHERE id=?", (oid,)).fetchone()
        if not o or o["payment_status"] not in ("pending",):
            return False
        kinds = {r["kind"] for r in c.execute("SELECT kind FROM order_items WHERE order_id=?", (oid,))}
        auto_done = kinds <= {"digital"}
        c.execute("UPDATE orders SET payment_status='paid', paid_at=?, pf_payment_id=?, fulfilment=? WHERE id=?",
                  (now(), ref, "fulfilled" if auto_done else "unfulfilled", oid))
        return True

    def order_full(self, c, where: str, arg) -> dict | None:
        o = c.execute(f"SELECT * FROM orders WHERE {where}", (arg,)).fetchone()
        if not o:
            return None
        d = dict(o)
        d["address"] = json.loads(d["address"] or "{}")
        d["items"] = [dict(r) for r in c.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (d["id"],))]
        return d

    # ---- PayFast -------------------------------------------------------------------------------------------
    @staticmethod
    def pf_signature(fields: list[tuple[str, str]], passphrase: str) -> str:
        parts = [f"{k}={quote_plus(str(v).strip()).replace('~', '%7E')}" for k, v in fields if str(v).strip() != ""]
        if passphrase:
            parts.append("passphrase=" + quote_plus(passphrase.strip()).replace("~", "%7E"))
        return hashlib.md5("&".join(parts).encode()).hexdigest()

    def pf_url(self, path: str) -> str:
        host = "sandbox.payfast.co.za" if self.pf_sandbox else "www.payfast.co.za"
        return f"https://{host}{path}"

    def pf_form(self, o: dict) -> dict:
        first, _, last = o["name"].partition(" ")
        base = f"{self.site_url}/order/{o['number']}?t={o['token']}"
        fields = [("merchant_id", self.pf_id), ("merchant_key", self.pf_key), ("return_url", base),
                  ("cancel_url", base + "&cancelled=1"), ("notify_url", f"{self.site_url}/payfast/notify"),
                  ("name_first", first[:100]), ("name_last", last[:100]), ("email_address", o["email"]),
                  ("m_payment_id", o["number"]), ("amount", f"{o['total_cents'] / 100:.2f}"),
                  ("item_name", f"Order {o['number']}")]
        fields.append(("signature", self.pf_signature(fields, self.pf_pass)))
        return {"action": self.pf_url("/eng/process"), "fields": fields, "sandbox": self.pf_sandbox}

    async def handle_itn(self, request: Request, background: BackgroundTasks) -> None:
        form = await request.form()
        items = [(k, str(v)) for k, v in form.multi_items()]
        got = dict(items)
        sig = got.get("signature", "")
        signed = [(k, v) for k, v in items if k != "signature"]
        if not hmac.compare_digest(self.pf_signature(signed, self.pf_pass), sig):
            raise HTTPException(400, "bad signature")
        # Ask PayFast to confirm it really sent this notification.
        body = "&".join(f"{k}={quote_plus(v)}" for k, v in items)
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.post(self.pf_url("/eng/query/validate"), content=body,
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
        if r.text.strip() != "VALID":
            raise HTTPException(400, "not validated")
        with self.tx() as c:
            o = self.order_full(c, "number=?", got.get("m_payment_id", ""))
            if not o:
                raise HTTPException(404, "unknown order")
            try:
                gross = round(float(got.get("amount_gross", "0")) * 100)
            except ValueError:
                gross = -1
            if gross != o["total_cents"]:
                raise HTTPException(400, "amount mismatch")
            changed = got.get("payment_status") == "COMPLETE" and self._mark_paid(c, o["id"], "payfast", got.get("pf_payment_id", ""))
        if changed:
            background.add_task(self.notify_paid, o["id"])

    # ---- customer accounts ---------------------------------------------------------------------------------
    @staticmethod
    def hash_pw(pw: str) -> str:
        salt = os.urandom(16)
        return salt.hex() + ":" + hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32).hex()

    @staticmethod
    def check_pw(pw: str, stored: str) -> bool:
        try:
            salt_hex, hash_hex = stored.split(":")
            calc = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
            return hmac.compare_digest(calc.hex(), hash_hex)
        except Exception:
            return False

    DUMMY_HASH = "00" * 16 + ":" + "00" * 32  # burns the same time when the email doesn't exist

    def cust_token(self, cid: int, version: int) -> str:
        exp = datetime.now(timezone.utc) + timedelta(days=30)
        # "aud" makes this token useless as an admin session (the admin check accepts no audience).
        return jwt.encode({"sub": str(cid), "pv": version, "aud": "customer", "exp": exp}, os.environ["JWT_SECRET"], algorithm="HS256")

    def customer_from(self, request: Request) -> dict | None:
        tok = request.cookies.get("cust")
        if not tok:
            return None
        try:
            d = jwt.decode(tok, os.environ["JWT_SECRET"], algorithms=["HS256"], audience="customer")
        except jwt.PyJWTError:
            return None
        with self.ro() as c:
            r = c.execute("SELECT id,email,name,phone,pw_version,(pw_hash!='!') AS has_password FROM customers WHERE id=?", (int(d["sub"]),)).fetchone()
        if not r or r["pw_version"] != d.get("pv"):
            return None
        return dict(r)

    def social_login(self, provider: str, subject: str, email: str, name: str) -> tuple[int, int]:
        """Find or create the customer for a verified social identity. Returns (customer id, session version)."""
        with self.tx() as c:
            row = c.execute("SELECT customer_id FROM identities WHERE provider=? AND subject=?", (provider, subject)).fetchone()
            if row:
                cid = row["customer_id"]
            else:
                cu = c.execute("SELECT * FROM customers WHERE email=?", (email,)).fetchone()
                if cu:
                    cid = cu["id"]
                    if not cu["email_verified"]:
                        # Someone may have registered this address by password without proving they own it.
                        # Now the real owner has proven it, so lock out any password set before that.
                        c.execute("UPDATE customers SET pw_hash='!', pw_version=pw_version+1, email_verified=1 WHERE id=?", (cid,))
                else:
                    cid = c.execute("INSERT INTO customers(email,name,pw_hash,email_verified,created) VALUES(?,?,'!',1,?)",
                                    (email.lower(), clean(name, 100) or email.split("@")[0], now())).lastrowid
                c.execute("INSERT INTO identities VALUES(?,?,?,?)", (provider, subject, cid, now()))
            c.execute("UPDATE customers SET last_login=? WHERE id=?", (now(), cid))
            v = c.execute("SELECT pw_version FROM customers WHERE id=?", (cid,)).fetchone()["pw_version"]
        return cid, v

    # ---- email (optional; configure SMTP_* in .env) --------------------------------------------------------
    def send_mail(self, to: str, subject: str, body: str, html: str | None = None, reply_to: str | None = None) -> None:
        host = os.environ.get("SMTP_HOST", "")
        if host == "console":  # local testing only: print instead of sending
            print(f"--- email to {to}: {subject}\n{body}\n{'[html version attached]' if html else ''}---", flush=True)
            return
        sender = os.environ.get("SMTP_FROM", "") or os.environ.get("SMTP_USER", "")
        if not (host and sender and to):
            return
        try:
            msg = EmailMessage()
            name, addr = parseaddr(sender)
            msg["From"] = formataddr((name or self.settings().get("store_name", "Appelirhsa"), addr or sender))
            msg["To"], msg["Subject"] = to, subject
            if reply_to:
                msg["Reply-To"] = reply_to
            msg.set_content(body)
            if html:
                logo = self.root / "public" / "images" / "email-logo.png"
                if mailer.LOGO_SRC in html and logo.is_file():
                    msg.add_alternative(html, subtype="html")
                    msg.get_payload()[1].add_related(logo.read_bytes(), "image", "png", cid=f"<{mailer.LOGO_CID}>",
                                                     disposition="inline", filename="appelirhsa-logo.png")
                else:  # logo file missing: fall back to the hosted copy
                    msg.add_alternative(html.replace(mailer.LOGO_SRC, f"{mailer.SITE_URL}/images/email-logo.png"), subtype="html")
            port = int(os.environ.get("SMTP_PORT", "587"))
            if port == 465:
                srv = smtplib.SMTP_SSL(host, port, timeout=15)
            else:
                srv = smtplib.SMTP(host, port, timeout=15)
                srv.starttls()
            if os.environ.get("SMTP_USER"):
                srv.login(os.environ["SMTP_USER"], os.environ.get("SMTP_PASS", ""))
            srv.send_message(msg)
            srv.quit()
        except Exception as ex:  # never let email trouble break an order
            print("store: email failed:", type(ex).__name__)

    def mail(self, to: str, built: tuple[str, str, str]) -> None:
        """Send one of the personalised emails from mailer.py, with replies going to the seller."""
        cfg = self.settings()
        subject, text, html = built
        self.send_mail(to, subject, text, html, reply_to=cfg.get("seller_email") or cfg.get("notify_email") or None)

    def order_link(self, o: dict) -> str:
        return f"{self.site_url}/order/{o['number']}?t={o['token']}"

    def notify_placed(self, oid: int) -> None:
        with self.ro() as c:
            o = self.order_full(c, "id=?", oid)
        cfg = self.settings()
        self.mail(o["email"], mailer.order_placed(cfg, o, self.order_link(o), rand))
        lines = "\n".join(f"  {i['qty']} x {i['title']}  {rand(i['unit_cents'] * i['qty'])}" for i in o["items"])
        to = cfg["notify_email"] or cfg["seller_email"]
        self.send_mail(to, f"New order {o['number']} ({rand(o['total_cents'])})",
                       f"{o['name']} <{o['email']}>\n{lines}\n\nTotal: {rand(o['total_cents'])}\nPayment: {o['payment_method']}\n"
                       f"Open: {self.site_url}/admin/store#/orders\n", reply_to=o["email"])

    def notify_paid(self, oid: int) -> None:
        with self.ro() as c:
            o = self.order_full(c, "id=?", oid)
        cfg = self.settings()
        self.mail(o["email"], mailer.order_paid(cfg, o, self.order_link(o), rand))
        to = cfg["notify_email"] or cfg["seller_email"]
        self.send_mail(to, f"Order {o['number']} paid ({rand(o['total_cents'])})",
                       f"{o['name']} paid. Open the admin to fulfil it: {self.site_url}/admin/store#/orders\n", reply_to=o["email"])

    def notify_fulfilled(self, oid: int) -> None:
        with self.ro() as c:
            o = self.order_full(c, "id=?", oid)
        if o and o["fulfilment"] == "fulfilled":
            self.mail(o["email"], mailer.order_fulfilled(self.settings(), o, self.order_link(o)))


# ---------------------------------------------------------------------------------------------- request models
class Address(BaseModel):
    line1: str = Field("", max_length=120)
    line2: str = Field("", max_length=120)
    suburb: str = Field("", max_length=120)
    city: str = Field("", max_length=120)
    province: str = Field("", max_length=120)
    postcode: str = Field("", max_length=12)


class CartIn(BaseModel):
    items: list[dict] = Field(default_factory=list, max_length=30)
    discount: str = Field("", max_length=40)
    shipping: Literal["delivery", "collect"] = "delivery"


class CheckoutIn(CartIn):
    name: str = Field(min_length=2, max_length=100)
    email: str = Field(max_length=254)
    phone: str = Field("", max_length=30)
    address: Address = Field(default_factory=Address)
    preferred_date: str = Field("", max_length=10)
    preferred_time: str = Field("", max_length=60)
    notes: str = Field("", max_length=1000)
    payment: Literal["payfast", "eft"] = "payfast"
    accept_terms: bool = False
    website: str = Field("", max_length=200)  # honeypot: real people leave it empty

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if not EMAIL_RE.match(v):
            raise ValueError("Enter a valid email address")
        return v


class EnquiryIn(BaseModel):
    product_id: str = Field("", max_length=80)
    name: str = Field(min_length=2, max_length=100)
    email: str = Field(max_length=254)
    phone: str = Field("", max_length=30)
    message: str = Field(min_length=5, max_length=3000)
    consent: bool = False
    website: str = Field("", max_length=200)

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if not EMAIL_RE.match(v):
            raise ValueError("Enter a valid email address")
        return v


def _safe_image(u: str) -> str:
    u = u.strip()
    if not (u.startswith("/uploads/images/") or u.startswith("https://")) or len(u) > 500 or any(ch in u for ch in '"<>\\ '):
        raise ValueError("Images must be uploaded files or https links")
    return u


class ProductIn(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=80)
    kind: Literal["physical", "digital", "service_fixed", "service_quote"]
    title: str = Field(min_length=1, max_length=140)
    summary: str = Field("", max_length=300)
    description: str = Field("", max_length=20000)
    price_cents: int | None = Field(None, ge=0, le=100_000_000)
    compare_at_cents: int | None = Field(None, ge=0, le=100_000_000)
    images: list[str] = Field(default_factory=list, max_length=10)
    category: str = Field("", max_length=60)
    status: Literal["draft", "active", "archived"] = "draft"
    stock: int | None = Field(None, ge=0, le=1_000_000)
    digital_file: str = Field("", max_length=200, pattern=r"^[A-Za-z0-9._-]*$")
    sku: str = Field("", max_length=60)
    featured: bool = False
    duration: str = Field("", max_length=60)

    @field_validator("images")
    @classmethod
    def _imgs(cls, v: list[str]) -> list[str]:
        return [_safe_image(x) for x in v]


class DiscountIn(BaseModel):
    code: str = Field(pattern=r"^[A-Z0-9_-]{3,40}$")
    type: Literal["percent", "fixed"]
    value: int = Field(ge=1, le=100_000_000)
    min_cents: int = Field(0, ge=0, le=100_000_000)
    max_uses: int | None = Field(None, ge=1)
    expires: str | None = Field(None, max_length=10)
    active: bool = True

    @field_validator("value")
    @classmethod
    def _pct(cls, v, info):
        if info.data.get("type") == "percent" and v > 100:
            raise ValueError("A percentage can't be over 100")
        return v


class SettingsIn(BaseModel):
    enabled: bool = True
    store_name: str = Field("Appelirhsa", max_length=60)
    tagline: str = Field("", max_length=120)
    announcement: str = Field("", max_length=160)
    banner_title: str = Field("", max_length=100)
    banner_text: str = Field("", max_length=300)
    banner_image: str = Field("", max_length=500)

    @field_validator("banner_image")
    @classmethod
    def _banner(cls, v: str) -> str:
        return _safe_image(v) if v.strip() else ""
    intro: str = Field("", max_length=300)
    seller_name: str = Field("", max_length=120)
    seller_address: str = Field("", max_length=300)
    seller_email: str = Field("", max_length=254)
    seller_phone: str = Field("", max_length=40)
    shipping_flat_cents: int = Field(0, ge=0, le=10_000_000)
    free_shipping_over_cents: int = Field(0, ge=0, le=100_000_000)
    allow_collection: bool = True
    collection_note: str = Field("", max_length=300)
    eft_instructions: str = Field("", max_length=1000)
    notify_email: str = Field("", max_length=254)
    mail_signoff: str = Field("Aphiwe", max_length=60)
    mail_title: str = Field("Founder", max_length=80)
    mail_note: str = Field("", max_length=300)
    download_limit: int = Field(5, ge=1, le=100)
    return_days: int = Field(7, ge=7, le=60)


class SignupIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: str = Field(max_length=254)
    password: str = Field(min_length=10, max_length=200)
    accept_terms: bool = False

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        v = v.strip()
        if not EMAIL_RE.match(v):
            raise ValueError("Enter a valid email address")
        return v


class LoginIn(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)


class ForgotIn(BaseModel):
    email: str = Field(max_length=254)


class ResetIn(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    password: str = Field(min_length=10, max_length=200)


class ProfileIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    phone: str = Field("", max_length=30)


class PasswordIn(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(min_length=10, max_length=200)


class DeleteAccountIn(BaseModel):
    password: str = Field(max_length=200)


class ActionIn(BaseModel):
    action: Literal["mark_paid", "fulfil", "unfulfil", "cancel", "refund"]
    restock: bool = False
    tracking: str = Field("", max_length=300)


class NoteIn(BaseModel):
    admin_note: str = Field("", max_length=2000)
    tracking: str | None = Field(None, max_length=300)


class EnquiryUpdate(BaseModel):
    status: Literal["new", "replied", "closed"]
    admin_note: str = Field("", max_length=2000)


# ---------------------------------------------------------------------------------------------- routes
def register(app, *, require_admin, save_file, render, root: Path, data_dir: Path, site_url: str, client_ip,
             contact_email, templates) -> Store:
    st = Store(data_dir, root, site_url, save_file, client_ip, contact_email)
    admin = [Depends(require_admin)]
    env = templates.env
    secure_cookie = os.environ.get("COOKIE_SECURE", "1") == "1"

    def srender(request: Request, tpl: str, **ctx):
        ctx.setdefault("store", st.public_settings())
        ctx["me"] = st.customer_from(request)
        ctx["cats"] = st.categories()
        ctx["shop_page"] = True
        return render(request, tpl, **ctx)

    def need_csrf(request: Request) -> None:
        if request.headers.get("x-requested-with") != "shop":
            raise HTTPException(403, "Bad request")
    env.filters["rand"] = rand
    env.globals["store_on"] = lambda: bool(st.settings()["enabled"])
    env.globals["store_cfg"] = st.public_settings

    # ------------------------------------------------------------------ public pages
    @app.get("/shop")
    def shop(request: Request, category: str = "", q: str = "", sort: str = ""):
        cfg = st.settings()
        if not cfg["enabled"]:
            raise HTTPException(404, "Not found")
        category, q = clean(category, 60), clean(q, 80)
        browsing = bool(category or q or sort)
        products = st.active_products(category, q, sort)
        extra = {}
        if not browsing:
            allp = st.active_products()
            extra = {"featured": [p for p in allp if p["featured"]][:8], "newest": sorted(allp, key=lambda p: p["created"], reverse=True)[:8],
                     "deals": [p for p in allp if p["compare_at_cents"]][:4]}
        return srender(request, "shop.html", page_title=f"{cfg['store_name']}: {cfg['tagline']}" if not browsing else f"{q or category or 'All products'} | {cfg['store_name']}",
                       page_desc=cfg["banner_text"] or cfg["intro"], nav="shop", products=products, category=category, q=q, sort=sort,
                       browsing=browsing, **extra)

    @app.get("/shop/{pid}")
    def product_page(request: Request, pid: str):
        p = st.active_product(pid) if st.settings()["enabled"] else None
        if not p:
            raise HTTPException(404, "Not found")
        return srender(request, "product.html", page_title=f"{p['title']} | {st.settings()['store_name']}", page_desc=p["summary"],
                      nav="shop", p=p, store=st.public_settings(), og_image=(p["images"] or [""])[0], og_type="product")

    @app.get("/cart")
    def cart_page(request: Request):
        return srender(request, "cart.html", page_title="Cart", nav="shop", store=st.public_settings(), track_page=False)

    @app.get("/checkout")
    def checkout_page(request: Request):
        return srender(request, "checkout.html", page_title="Checkout", nav="shop", store=st.public_settings(), track_page=False)

    @app.get("/terms-of-sale")
    def terms_of_sale(request: Request):
        return srender(request, "terms_of_sale.html", page_title="Terms of Sale", store=st.public_settings())

    @app.get("/shipping-returns")
    def shipping_returns(request: Request):
        return srender(request, "shipping_returns.html", page_title="Shipping, Delivery and Returns", store=st.public_settings())

    @app.get("/order/{number}")
    def order_page(request: Request, number: str, t: str = "", cancelled: int = 0):
        with st.ro() as c:
            o = st.order_full(c, "number=?", number)
        if not o or not hmac.compare_digest(o["token"], t):
            raise HTTPException(404, "Order not found")
        pf = st.pf_form(o) if (o["payment_status"] == "pending" and o["payment_method"] == "payfast" and st.payfast_ready()) else None
        resp = srender(request, "order.html", page_title=f"Order {o['number']}", o=o, pf=pf, store=st.public_settings(),
                      eft=st.settings()["eft_instructions"], limit=st.settings()["download_limit"], cancelled=bool(cancelled),
                      track_page=False)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/download/{token}")
    def download(token: str):
        with st.tx() as c:
            r = c.execute("SELECT i.*, o.payment_status FROM order_items i JOIN orders o ON o.id=i.order_id "
                          "WHERE i.download_token=?", (token,)).fetchone()
            if not r or r["payment_status"] != "paid":
                raise HTTPException(404, "Download not found")
            if r["downloads"] >= st.settings()["download_limit"]:
                raise HTTPException(410, "This download link has reached its limit. Please contact us.")
            path = (st.downloads / r["digital_file"]).resolve()
            if st.downloads.resolve() not in path.parents or not path.is_file():
                raise HTTPException(404, "File missing. Please contact us.")
            c.execute("UPDATE order_items SET downloads=downloads+1 WHERE id=?", (r["id"],))
        nice = re.sub(r"^[0-9a-f]{8}-", "", r["digital_file"])
        return FileResponse(path, filename=nice, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex"})

    # ------------------------------------------------------------------ public API
    @app.post("/api/store/cart")
    def api_cart(body: CartIn):
        with st.ro() as c:
            cart = st.price_cart(c, body.items, body.discount, body.shipping)
        for ln in cart["lines"]:
            ln.pop("digital_file", None)
        return cart

    @app.post("/api/store/checkout")
    def api_checkout(body: CheckoutIn, request: Request, background: BackgroundTasks):
        if body.website:
            return {"ok": True, "url": "/shop"}  # bot: pretend it worked
        st.limit(request, "checkout", 12)
        if not body.accept_terms:
            raise HTTPException(422, "Please accept the Terms of Sale and Privacy Policy.")
        me = st.customer_from(request)
        o = st.create_order(body, me["id"] if me else None)
        background.add_task(st.notify_placed, o["id"])
        url = f"/order/{o['number']}?t={o['token']}" + ("&pay=1" if o["method"] == "payfast" else "")
        return {"ok": True, "url": url}

    @app.post("/api/store/enquiry")
    def api_enquiry(body: EnquiryIn, request: Request, background: BackgroundTasks):
        if body.website:
            return {"ok": True}
        st.limit(request, "enquiry", 6)
        if not body.consent:
            raise HTTPException(422, "Please tick the box to agree to us using your details to reply.")
        title = ""
        with st.tx() as c:
            if body.product_id:
                r = c.execute("SELECT title FROM products WHERE id=?", (body.product_id,)).fetchone()
                title = r["title"] if r else ""
            c.execute("INSERT INTO enquiries(product_id,product_title,name,email,phone,message,created) VALUES(?,?,?,?,?,?,?)",
                      (clean(body.product_id, 80), title, clean(body.name, 100), body.email.lower(), clean(body.phone, 30),
                       clean(body.message, 3000), now()))
        to = st.settings()["notify_email"] or st.settings()["seller_email"]
        background.add_task(st.send_mail, to, f"New enquiry: {title or 'general'}",
                            f"{clean(body.name, 100)} <{body.email}> {clean(body.phone, 30)}\n\n{clean(body.message, 3000)}",
                            None, body.email)
        background.add_task(st.mail, body.email, mailer.enquiry_ack(st.settings(), clean(body.name, 100), title, clean(body.message, 3000)))
        return {"ok": True}

    @app.post("/payfast/notify")
    async def payfast_notify(request: Request, background: BackgroundTasks):
        if not st.payfast_ready():
            raise HTTPException(404, "Not found")
        await st.handle_itn(request, background)
        return PlainTextResponse("OK")

    # ------------------------------------------------------------------ admin API
    def count(c, sql, *a):
        return c.execute(sql, a).fetchone()[0]

    @app.get("/api/admin/store/summary", dependencies=admin)
    def a_summary():
        st.expire_stale()
        today = date.today()
        with st.ro() as c:
            def sales(days):
                since = (today - timedelta(days=days - 1)).isoformat()
                return count(c, "SELECT COALESCE(SUM(total_cents),0) FROM orders WHERE payment_status='paid' AND substr(paid_at,1,10)>=?", since)
            series = {r["d"]: r["t"] for r in c.execute(
                "SELECT substr(paid_at,1,10) d, SUM(total_cents) t FROM orders WHERE payment_status='paid' AND substr(paid_at,1,10)>=? GROUP BY d",
                ((today - timedelta(days=13)).isoformat(),))}
            daily = [{"d": (today - timedelta(days=i)).isoformat(), "t": series.get((today - timedelta(days=i)).isoformat(), 0)}
                     for i in range(13, -1, -1)]
            low = [dict(r) for r in c.execute("SELECT id,title,stock FROM products WHERE status='active' AND stock IS NOT NULL AND stock<=3 ORDER BY stock")]
            return {"today": sales(1), "week": sales(7), "month": sales(30),
                    "to_fulfil": count(c, "SELECT COUNT(*) FROM orders WHERE payment_status='paid' AND fulfilment='unfulfilled'"),
                    "awaiting_payment": count(c, "SELECT COUNT(*) FROM orders WHERE payment_status='pending'"),
                    "new_enquiries": count(c, "SELECT COUNT(*) FROM enquiries WHERE status='new'"),
                    "orders_30d": count(c, "SELECT COUNT(*) FROM orders WHERE payment_status='paid' AND substr(paid_at,1,10)>=?",
                                        (today - timedelta(days=29)).isoformat()),
                    "daily": daily, "low_stock": low, "payfast": st.payfast_ready(), "sandbox": st.pf_sandbox,
                    "products": count(c, "SELECT COUNT(*) FROM products WHERE status='active'")}

    @app.get("/api/admin/store/products", dependencies=admin)
    def a_products(q: str = "", status: str = ""):
        sql, args = "SELECT * FROM products WHERE 1=1", []
        if q:
            sql += " AND (title LIKE ? OR sku LIKE ? OR category LIKE ?)"
            args += [f"%{q}%"] * 3
        if status in ("draft", "active", "archived"):
            sql += " AND status=?"
            args.append(status)
        with st.ro() as c:
            return [st.product_dict(r) for r in c.execute(sql + " ORDER BY updated DESC", args)]

    @app.get("/api/admin/store/products/{pid}", dependencies=admin)
    def a_product(pid: str):
        with st.ro() as c:
            r = c.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        if not r:
            raise HTTPException(404, "Product not found")
        return st.product_dict(r)

    def check_product(p: ProductIn) -> None:
        if p.kind != "service_quote" and p.status == "active" and p.price_cents is None:
            raise HTTPException(422, "Add a price before publishing, or choose 'Service (quote)'.")
        if p.kind == "digital" and p.status == "active" and not p.digital_file:
            raise HTTPException(422, "Upload the file customers will download before publishing.")
        if p.compare_at_cents is not None and p.price_cents is not None and p.compare_at_cents <= p.price_cents:
            raise HTTPException(422, "'Compare at' price must be higher than the price.")

    def write_product(p: ProductIn, create: bool) -> None:
        check_product(p)
        stock = p.stock if p.kind == "physical" else None
        row = {**p.model_dump(), "images": json.dumps(p.images), "featured": int(p.featured), "stock": stock,
               "digital_file": p.digital_file if p.kind == "digital" else "", "updated": now()}
        with st.tx() as c:
            exists = c.execute("SELECT 1 FROM products WHERE id=?", (p.id,)).fetchone()
            if create and exists:
                raise HTTPException(409, "A product with that URL name already exists.")
            if not create and not exists:
                raise HTTPException(404, "Product not found")
            if create:
                c.execute("INSERT INTO products(id,kind,title,summary,description,price_cents,compare_at_cents,images,category,status,"
                          "stock,digital_file,sku,featured,duration,created,updated) VALUES(:id,:kind,:title,:summary,:description,"
                          ":price_cents,:compare_at_cents,:images,:category,:status,:stock,:digital_file,:sku,:featured,:duration,"
                          ":updated,:updated)", row)
            else:
                c.execute("UPDATE products SET kind=:kind,title=:title,summary=:summary,description=:description,price_cents=:price_cents,"
                          "compare_at_cents=:compare_at_cents,images=:images,category=:category,status=:status,stock=:stock,"
                          "digital_file=:digital_file,sku=:sku,featured=:featured,duration=:duration,updated=:updated WHERE id=:id", row)

    @app.post("/api/admin/store/products", dependencies=admin)
    async def a_product_create(p: ProductIn):
        write_product(p, True)
        await st.snapshot()
        return {"ok": True, "id": p.id}

    @app.put("/api/admin/store/products/{pid}", dependencies=admin)
    async def a_product_update(pid: str, p: ProductIn):
        if pid != p.id:
            raise HTTPException(422, "The URL name can't be changed after creating a product.")
        write_product(p, False)
        await st.snapshot()
        return {"ok": True}

    @app.delete("/api/admin/store/products/{pid}", dependencies=admin)
    async def a_product_delete(pid: str):
        with st.tx() as c:
            if count(c, "SELECT COUNT(*) FROM order_items WHERE product_id=?", pid):
                raise HTTPException(409, "This product has orders, so it can't be deleted. Archive it instead.")
            c.execute("DELETE FROM products WHERE id=?", (pid,))
        await st.snapshot()
        return {"ok": True}

    @app.post("/api/admin/store/digital-upload", dependencies=admin)
    async def a_digital_upload(file: UploadFile = File(...)):
        stem, ext = os.path.splitext(os.path.basename(file.filename or ""))
        ext = ext.lower()
        if ext not in DIGITAL_EXT:
            raise HTTPException(415, f"File type {ext or '(none)'} is not allowed")
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-.")[:60] or "file"
        name = f"{secrets.token_hex(4)}-{stem}{ext}"
        target, size = st.downloads / name, 0
        with open(target, "wb") as f:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_DIGITAL:
                    f.close()
                    target.unlink(missing_ok=True)
                    raise HTTPException(413, "File is larger than 50 MB")
                f.write(chunk)
        return {"ok": True, "file": name, "size": size}

    @app.get("/api/admin/store/orders", dependencies=admin)
    def a_orders(q: str = "", payment: str = "", fulfilment: str = "", email: str = ""):
        st.expire_stale()
        sql, args = "SELECT id,number,payment_status,fulfilment,payment_method,name,email,total_cents,created FROM orders WHERE 1=1", []
        if q:
            sql += " AND (number LIKE ? OR name LIKE ? OR email LIKE ?)"
            args += [f"%{q}%"] * 3
        if payment in ("pending", "paid", "refunded", "cancelled"):
            sql += " AND payment_status=?"
            args.append(payment)
        if fulfilment in ("unfulfilled", "fulfilled"):
            sql += " AND fulfilment=? AND payment_status='paid'"
            args.append(fulfilment)
        if email:
            sql += " AND lower(email)=?"
            args.append(email.lower())
        with st.ro() as c:
            rows = [dict(r) for r in c.execute(sql + " ORDER BY id DESC LIMIT 300", args)]
            for r in rows:
                r["items"] = count(c, "SELECT COALESCE(SUM(qty),0) FROM order_items WHERE order_id=?", r["id"])
        return rows

    @app.get("/api/admin/store/orders/{oid}", dependencies=admin)
    def a_order(oid: int):
        with st.ro() as c:
            o = st.order_full(c, "id=?", oid)
            if not o:
                raise HTTPException(404, "Order not found")
            o["other_orders"] = count(c, "SELECT COUNT(*) FROM orders WHERE lower(email)=? AND id!=?", o["email"].lower(), oid)
        o.pop("token")
        o["link"] = f"{site_url}/order/{o['number']}"
        return o

    @app.put("/api/admin/store/orders/{oid}", dependencies=admin)
    def a_order_note(oid: int, body: NoteIn):
        with st.tx() as c:
            c.execute("UPDATE orders SET admin_note=? WHERE id=?", (clean(body.admin_note, 2000), oid))
            if body.tracking is not None:
                c.execute("UPDATE orders SET tracking=? WHERE id=?", (clean(body.tracking, 300), oid))
        return {"ok": True}

    @app.post("/api/admin/store/orders/{oid}/action", dependencies=admin)
    def a_order_action(oid: int, body: ActionIn, background: BackgroundTasks):
        paid_now = fulfilled_now = False
        with st.tx() as c:
            o = c.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
            if not o:
                raise HTTPException(404, "Order not found")
            ps = o["payment_status"]
            if body.action == "mark_paid":
                if not st._mark_paid(c, oid, "manual", o["pf_payment_id"]):
                    raise HTTPException(409, "Only unpaid orders can be marked as paid.")
                paid_now = True
            elif body.action == "cancel":
                if ps != "pending":
                    raise HTTPException(409, "Only unpaid orders can be cancelled. Use refund for paid orders.")
                st._cancel(c, oid)
            elif body.action == "refund":
                if ps != "paid":
                    raise HTTPException(409, "Only paid orders can be refunded.")
                c.execute("UPDATE orders SET payment_status='refunded' WHERE id=?", (oid,))
                if body.restock:
                    st._restock(c, oid)
            elif body.action in ("fulfil", "unfulfil"):
                if ps != "paid":
                    raise HTTPException(409, "Only paid orders can be fulfilled.")
                c.execute("UPDATE orders SET fulfilment=? WHERE id=?", ("fulfilled" if body.action == "fulfil" else "unfulfilled", oid))
                if body.action == "fulfil" and body.tracking:
                    c.execute("UPDATE orders SET tracking=? WHERE id=?", (clean(body.tracking, 300), oid))
                fulfilled_now = body.action == "fulfil"
        if paid_now:
            background.add_task(st.notify_paid, oid)
        if fulfilled_now:
            background.add_task(st.notify_fulfilled, oid)
        return {"ok": True}

    @app.get("/api/admin/store/customers", dependencies=admin)
    def a_customers(q: str = ""):
        sql = ("SELECT lower(email) email, MAX(name) name, MAX(phone) phone, COUNT(*) orders, "
               "COALESCE(SUM(CASE WHEN payment_status='paid' THEN total_cents END),0) spent, MAX(created) last_order "
               "FROM orders WHERE 1=1")
        args = []
        if q:
            sql += " AND (name LIKE ? OR email LIKE ?)"
            args = [f"%{q}%"] * 2
        with st.ro() as c:
            return [dict(r) for r in c.execute(sql + " GROUP BY lower(email) ORDER BY last_order DESC LIMIT 300", args)]

    @app.delete("/api/admin/store/customers", dependencies=admin)
    def a_customer_erase(email: str):
        """POPIA: erase a person's data on request. Orders are anonymised, not deleted, so totals and stock history survive."""
        with st.tx() as c:
            n = c.execute("UPDATE orders SET name='Erased', email='erased-'||id||'@invalid', phone='', address='{}', customer_note='' "
                          "WHERE lower(email)=? AND payment_status IN ('paid','refunded','cancelled')", (email.lower(),)).rowcount
            c.execute("DELETE FROM enquiries WHERE lower(email)=?", (email.lower(),))
            c.execute("DELETE FROM customers WHERE lower(email)=?", (email.lower(),))
        return {"ok": True, "orders_anonymised": n}

    @app.get("/api/admin/store/discounts", dependencies=admin)
    def a_discounts():
        with st.ro() as c:
            return [dict(r) for r in c.execute("SELECT * FROM discounts ORDER BY code")]

    @app.put("/api/admin/store/discounts", dependencies=admin)
    async def a_discount_save(d: DiscountIn):
        with st.tx() as c:
            c.execute("INSERT INTO discounts(code,type,value,min_cents,max_uses,expires,active) VALUES(?,?,?,?,?,?,?) "
                      "ON CONFLICT(code) DO UPDATE SET type=excluded.type,value=excluded.value,min_cents=excluded.min_cents,"
                      "max_uses=excluded.max_uses,expires=excluded.expires,active=excluded.active",
                      (d.code, d.type, d.value, d.min_cents, d.max_uses, d.expires or None, int(d.active)))
        await st.snapshot()
        return {"ok": True}

    @app.delete("/api/admin/store/discounts/{code}", dependencies=admin)
    async def a_discount_delete(code: str):
        with st.tx() as c:
            c.execute("DELETE FROM discounts WHERE code=?", (code.upper(),))
        await st.snapshot()
        return {"ok": True}

    @app.get("/api/admin/store/enquiries", dependencies=admin)
    def a_enquiries(status: str = ""):
        with st.ro() as c:
            if status in ("new", "replied", "closed"):
                rows = c.execute("SELECT * FROM enquiries WHERE status=? ORDER BY id DESC LIMIT 300", (status,))
            else:
                rows = c.execute("SELECT * FROM enquiries ORDER BY id DESC LIMIT 300")
            return [dict(r) for r in rows]

    @app.put("/api/admin/store/enquiries/{eid}", dependencies=admin)
    def a_enquiry_update(eid: int, body: EnquiryUpdate):
        with st.tx() as c:
            c.execute("UPDATE enquiries SET status=?, admin_note=? WHERE id=?", (body.status, clean(body.admin_note, 2000), eid))
        return {"ok": True}

    @app.get("/api/admin/store/settings", dependencies=admin)
    def a_settings():
        st._settings_cache = None
        return {**st.settings(), "_payfast": st.payfast_ready(), "_testmode": bool(st.pf_sandbox),
                "_smtp": bool(os.environ.get("SMTP_HOST"))}

    @app.put("/api/admin/store/settings", dependencies=admin)
    async def a_settings_save(body: SettingsIn):
        with st.tx() as c:
            for k, v in body.model_dump().items():
                c.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (k, json.dumps(v)))
        await st.snapshot()
        return {"ok": True}

    # ------------------------------------------------------------------ customer accounts
    def set_session(resp, cid: int, version: int):
        resp.set_cookie("cust", st.cust_token(cid, version), httponly=True, secure=secure_cookie, samesite="lax",
                        max_age=30 * 86400, path="/")

    def shop_open() -> None:
        if not st.settings()["enabled"]:
            raise HTTPException(404, "Not found")

    def safe_next(n: str) -> str:
        return n if n.startswith("/") and not n.startswith("//") and "\\" not in n and len(n) < 200 else ""

    @app.get("/account/login")
    def page_login(request: Request, next: str = "", e: str = ""):
        shop_open()
        if st.customer_from(request):
            return RedirectResponse("/account", 303)
        return srender(request, "account_login.html", page_title="Log in", track_page=False, next=safe_next(next),
                       err={"cancelled": "Sign-in was cancelled.", "unverified": "Your provider didn't give us a verified email address, so we can't sign you in with it.",
                            "failed": "Sign-in didn't work. Please try again or use your email and password."}.get(e, ""))

    @app.get("/account/signup")
    def page_signup(request: Request):
        shop_open()
        if st.customer_from(request):
            return RedirectResponse("/account", 303)
        return srender(request, "account_signup.html", page_title="Create account", track_page=False)

    @app.get("/account/forgot")
    def page_forgot(request: Request):
        shop_open()
        return srender(request, "account_forgot.html", page_title="Reset password", track_page=False)

    @app.get("/account/reset")
    def page_reset(request: Request, token: str = ""):
        shop_open()
        resp = srender(request, "account_reset.html", page_title="Choose a new password", track_page=False, token=token)
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/account")
    def page_account(request: Request):
        shop_open()
        me = st.customer_from(request)
        if not me:
            return RedirectResponse("/account/login?next=/account", 303)
        with st.ro() as c:
            orders = [dict(r) for r in c.execute("SELECT number,token,payment_status,fulfilment,total_cents,created FROM orders "
                                                 "WHERE customer_id=? ORDER BY id DESC LIMIT 100", (me["id"],))]
            linked = [r[0] for r in c.execute("SELECT provider FROM identities WHERE customer_id=?", (me["id"],))]
        resp = srender(request, "account.html", page_title="My account", track_page=False, orders=orders, linked=linked)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/api/shop/signup")
    def api_signup(body: SignupIn, request: Request, background: BackgroundTasks):
        need_csrf(request)
        shop_open()
        st.limit(request, "signup", 8)
        if not body.accept_terms:
            raise HTTPException(422, "Please accept the Terms of Sale and Privacy Policy.")
        if body.password.lower() == body.email.lower():
            raise HTTPException(422, "Choose a password that isn't your email address.")
        h = st.hash_pw(body.password)
        with st.tx() as c:
            if c.execute("SELECT 1 FROM customers WHERE email=?", (body.email,)).fetchone():
                raise HTTPException(409, "That email already has an account. Try logging in or resetting your password.")
            cur = c.execute("INSERT INTO customers(email,name,pw_hash,created,last_login) VALUES(?,?,?,?,?)",
                            (body.email.lower(), clean(body.name, 100), h, now(), now()))
            cid = cur.lastrowid
        background.add_task(st.mail, body.email, mailer.welcome(st.settings(), clean(body.name, 100), site_url))
        resp = JSONResponse({"ok": True, "url": "/account"})
        set_session(resp, cid, 1)
        return resp

    @app.post("/api/shop/login")
    def api_login(body: LoginIn, request: Request):
        need_csrf(request)
        st.limit(request, "login", 10, 900)
        st.limit(request, "login:" + body.email.lower(), 6, 900)
        with st.ro() as c:
            r = c.execute("SELECT * FROM customers WHERE email=?", (body.email.strip(),)).fetchone()
        ok = st.check_pw(body.password, r["pw_hash"] if r else st.DUMMY_HASH)
        if not (r and ok):
            raise HTTPException(401, "Email or password is incorrect.")
        with st.tx() as c:
            c.execute("UPDATE customers SET last_login=? WHERE id=?", (now(), r["id"]))
        resp = JSONResponse({"ok": True})
        set_session(resp, r["id"], r["pw_version"])
        return resp

    @app.post("/api/shop/logout")
    def api_logout(request: Request):
        need_csrf(request)
        resp = JSONResponse({"ok": True})
        resp.delete_cookie("cust", path="/")
        return resp

    @app.post("/api/shop/forgot")
    def api_forgot(body: ForgotIn, request: Request, background: BackgroundTasks):
        need_csrf(request)
        st.limit(request, "forgot", 5)
        st.limit(request, "forgot:" + body.email.lower(), 3)
        with st.tx() as c:
            r = c.execute("SELECT id,name FROM customers WHERE email=?", (body.email.strip(),)).fetchone()
            if r:
                raw = secrets.token_urlsafe(32)
                c.execute("DELETE FROM pw_resets WHERE customer_id=?", (r["id"],))
                c.execute("INSERT INTO pw_resets VALUES(?,?,?,0)", (hashlib.sha256(raw.encode()).hexdigest(), r["id"],
                          (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")))
                background.add_task(st.mail, body.email.strip(), mailer.reset(st.settings(), r["name"], f"{site_url}/account/reset?token={raw}"))
        # Same answer whether or not the email exists, so nobody can probe for accounts.
        return {"ok": True}

    @app.post("/api/shop/reset")
    def api_reset(body: ResetIn, request: Request):
        need_csrf(request)
        st.limit(request, "reset", 10)
        th = hashlib.sha256(body.token.encode()).hexdigest()
        with st.tx() as c:
            r = c.execute("SELECT * FROM pw_resets WHERE token_hash=? AND used=0", (th,)).fetchone()
            if not r or r["expires"] < now():
                raise HTTPException(400, "This reset link is invalid or has expired. Please request a new one.")
            c.execute("UPDATE pw_resets SET used=1 WHERE token_hash=?", (th,))
            c.execute("UPDATE customers SET pw_hash=?, pw_version=pw_version+1, email_verified=1 WHERE id=?", (st.hash_pw(body.password), r["customer_id"]))
            cu = c.execute("SELECT id, pw_version FROM customers WHERE id=?", (r["customer_id"],)).fetchone()
        resp = JSONResponse({"ok": True, "url": "/account"})
        set_session(resp, cu["id"], cu["pw_version"])
        return resp

    @app.post("/api/shop/profile")
    def api_profile(body: ProfileIn, request: Request):
        need_csrf(request)
        me = st.customer_from(request)
        if not me:
            raise HTTPException(401, "Please log in.")
        with st.tx() as c:
            c.execute("UPDATE customers SET name=?, phone=? WHERE id=?", (clean(body.name, 100), clean(body.phone, 30), me["id"]))
        return {"ok": True}

    @app.post("/api/shop/password")
    def api_password(body: PasswordIn, request: Request):
        need_csrf(request)
        me = st.customer_from(request)
        if not me:
            raise HTTPException(401, "Please log in.")
        st.limit(request, "chgpw", 10, 900)
        with st.tx() as c:
            r = c.execute("SELECT * FROM customers WHERE id=?", (me["id"],)).fetchone()
            if r["pw_hash"] == "!":
                raise HTTPException(409, "This account signs in with Google or GitHub. Use 'Forgot password' to add a password.")
            if not st.check_pw(body.current, r["pw_hash"]):
                raise HTTPException(403, "Your current password is incorrect.")
            c.execute("UPDATE customers SET pw_hash=?, pw_version=pw_version+1 WHERE id=?", (st.hash_pw(body.new), me["id"]))
            v = r["pw_version"] + 1
        resp = JSONResponse({"ok": True})
        set_session(resp, me["id"], v)
        return resp

    @app.post("/api/shop/delete-account")
    def api_delete_account(body: DeleteAccountIn, request: Request):
        """POPIA: customers can erase their own account. Orders are anonymised, unpaid orders cancelled."""
        need_csrf(request)
        me = st.customer_from(request)
        if not me:
            raise HTTPException(401, "Please log in.")
        st.limit(request, "delacct", 5, 900)
        with st.tx() as c:
            r = c.execute("SELECT * FROM customers WHERE id=?", (me["id"],)).fetchone()
            if r["pw_hash"] == "!":
                if body.password != "DELETE":
                    raise HTTPException(403, "Type DELETE to confirm.")
            elif not st.check_pw(body.password, r["pw_hash"]):
                raise HTTPException(403, "Your password is incorrect.")
            for o in c.execute("SELECT id FROM orders WHERE customer_id=? AND payment_status='pending'", (me["id"],)).fetchall():
                st._cancel(c, o["id"])
            c.execute("UPDATE orders SET name='Erased', email='erased-'||id||'@invalid', phone='', address='{}', customer_note='' "
                      "WHERE lower(email)=? OR customer_id=?", (me["email"].lower(), me["id"]))
            c.execute("DELETE FROM enquiries WHERE lower(email)=?", (me["email"].lower(),))
            c.execute("DELETE FROM customers WHERE id=?", (me["id"],))
        resp = JSONResponse({"ok": True, "url": "/shop"})
        resp.delete_cookie("cust", path="/")
        return resp

    # ------------------------------------------------------------------ social sign-in (Google, GitHub)
    def provider_or_404(name: str) -> dict:
        p = PROVIDERS.get(name)
        if not p or not all(provider_creds(name)) or not st.settings()["enabled"]:
            raise HTTPException(404, "Not found")
        return p

    @app.get("/account/oauth/{provider}/start")
    def oauth_start(provider: str, request: Request, next: str = ""):
        p = provider_or_404(provider)
        st.limit(request, "oauthstart", 30)
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        params = {"client_id": provider_creds(provider)[0], "redirect_uri": f"{site_url}/account/oauth/{provider}/callback",
                  "response_type": "code", "scope": p["scope"], "state": state}
        if provider == "google":
            params["code_challenge"] = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
            params["code_challenge_method"] = "S256"
            params["prompt"] = "select_account"
        cookie = jwt.encode({"st": state, "vf": verifier, "nx": safe_next(next), "p": provider, "aud": "oauth",
                             "exp": datetime.now(timezone.utc) + timedelta(minutes=10)}, os.environ["JWT_SECRET"], algorithm="HS256")
        resp = RedirectResponse(p["auth"] + "?" + urlencode(params), 302)
        resp.set_cookie("oauth", cookie, httponly=True, secure=secure_cookie, samesite="lax", max_age=600, path="/account/oauth")
        return resp

    @app.get("/account/oauth/{provider}/callback")
    async def oauth_callback(provider: str, request: Request, code: str = "", state: str = "", error: str = ""):
        p = provider_or_404(provider)
        fail = lambda why: _clear(RedirectResponse(f"/account/login?e={why}", 303))  # noqa: E731

        def _clear(resp):
            resp.delete_cookie("oauth", path="/account/oauth")
            return resp
        try:
            ck = jwt.decode(request.cookies.get("oauth", ""), os.environ["JWT_SECRET"], algorithms=["HS256"], audience="oauth")
        except jwt.PyJWTError:
            return fail("failed")
        if ck.get("p") != provider or not state or not hmac.compare_digest(state, ck["st"]):
            return fail("failed")
        if error or not code:
            return fail("cancelled")
        cid_, secret = provider_creds(provider)
        data = {"client_id": cid_, "client_secret": secret, "code": code, "redirect_uri": f"{site_url}/account/oauth/{provider}/callback"}
        if provider == "google":
            data.update(grant_type="authorization_code", code_verifier=ck["vf"])
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                tr = await client.post(p["token"], data=data, headers={"Accept": "application/json"})
                access = tr.json().get("access_token")
                if tr.status_code != 200 or not access:
                    return fail("failed")
                auth = {"Authorization": f"Bearer {access}", "Accept": "application/json"}
                if provider == "google":
                    u = (await client.get("https://openidconnect.googleapis.com/v1/userinfo", headers=auth)).json()
                    subject, email, name, verified = str(u.get("sub", "")), u.get("email", ""), u.get("name", ""), bool(u.get("email_verified"))
                else:
                    u = (await client.get("https://api.github.com/user", headers=auth)).json()
                    emails = (await client.get("https://api.github.com/user/emails", headers=auth)).json()
                    subject, name = str(u.get("id", "")), u.get("name") or u.get("login", "")
                    good = [e for e in emails if isinstance(e, dict) and e.get("verified")] if isinstance(emails, list) else []
                    best = next((e for e in good if e.get("primary")), good[0] if good else None)
                    email, verified = (best["email"] if best else ""), bool(best)
        except Exception:
            return fail("failed")
        if not subject or not EMAIL_RE.match(email or ""):
            return fail("unverified")
        if not verified:
            return fail("unverified")
        cid, version = await run_in_threadpool(st.social_login, provider, subject, email.lower(), name)
        resp = _clear(RedirectResponse(ck.get("nx") or "/account", 303))
        set_session(resp, cid, version)
        return resp

    return st
