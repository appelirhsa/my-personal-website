# Portfolio + admin portal (FastAPI, GitHub, AWS Ubuntu)

```
server/main.py        FastAPI app: public site, admin API, GitHub commits, analytics
server/hash_password.py   makes the admin password hash
templates/            Jinja2 pages: home, works, one project, about, contact, 404 (server-rendered for Google and link previews)
admin/index.html      admin portal at /admin (metrics, profile, experience, education, skills, projects, media)
public/assets/        site.css and site.js
public/uploads/       images/ and files/ written by the admin portal (CV PDF lives in files/)
public/secure_pulse.html, dashboard.html   your original SecurePulse pages, unchanged
content/site-data.json   all editable site content
data/analytics.db     visit metrics (created at runtime, git-ignored)
```

## 1. Put it in your existing repo
Do this on a **branch** (for example `new-site`), not `main`, until the cutover: if the repo is published with GitHub Pages,
pushing to `main` would replace your live site. Copy these folders into the repo, keep the old files in `old-site/`,
commit and push the branch. Merge to `main` only when the new site is live on the server.
Pages note: the old `CNAME` file belongs to GitHub Pages; delete it after the DNS switch.

## 2. GitHub token
GitHub > Settings > Developer settings > Fine-grained tokens. Select **only** the website repo,
permission **Contents: Read and write**. Copy the token.

## 3. Server setup (Ubuntu)
```bash
sudo apt update && sudo apt install -y python3-venv nginx git texlive-latex-recommended texlive-fonts-recommended
sudo git clone https://github.com/appelirhsa/my-personal-website.git /var/www/portfolio
sudo chown -R ubuntu:ubuntu /var/www/portfolio          # use your server user
cd /var/www/portfolio
python3 -m venv .venv && .venv/bin/pip install -r server/requirements.txt
cp server/.env.example server/.env && chmod 600 server/.env
.venv/bin/python server/hash_password.py                 # paste the printed line into server/.env
python3 -c "import secrets; print(secrets.token_urlsafe(48))"   # paste as JWT_SECRET
nano server/.env                                         # also fill GITHUB_TOKEN, GITHUB_OWNER, GITHUB_REPO
```

## 4. Run as a service
`/etc/systemd/system/portfolio.service`
```ini
[Unit]
Description=Portfolio (FastAPI)
After=network.target

[Service]
User=ubuntu
WorkingDirectory=/var/www/portfolio
EnvironmentFile=/var/www/portfolio/server/.env
ExecStart=/var/www/portfolio/.venv/bin/uvicorn server.main:app --host 127.0.0.1 --port 8001 --workers 1
Restart=always

[Install]
WantedBy=multi-user.target
```
```bash
sudo systemctl daemon-reload && sudo systemctl enable --now portfolio
curl -s http://127.0.0.1:8001/api/site | head -c 200
```
Port 8001 is used so it cannot clash with the fire-detection dashboard; change it if that is taken.

## 5. Nginx + HTTPS
`/etc/nginx/sites-available/portfolio`
```nginx
server {
    listen 80;
    server_name appelirhsa.co.za www.appelirhsa.co.za;
    client_max_body_size 55m;   # digital downloads can be up to 50 MB

    location / {
        proxy_pass http://127.0.0.1:8001;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```
```bash
sudo ln -s /etc/nginx/sites-available/portfolio /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d appelirhsa.co.za -d www.appelirhsa.co.za
```
Do not delete other `sites-enabled` files: the fire dashboard may depend on them.
Point the domain's A record at the instance's Elastic IP and open ports 80 and 443 in the security group.

## 6. Using it
Open `https://appelirhsa.co.za/admin`, sign in, edit, press **Save & publish**.
Each save is one commit to GitHub (`cms: update site content`) and the live site updates immediately.

## CV (LaTeX)
Admin > **CV (PDF)**: edit the CV-only sections, then press **Save and rebuild CV**.
The server compiles `cv/cv.tex.j2` with `pdflatex` (installed in step 3), writes `public/uploads/files/cv.pdf`, commits it to GitHub,
and the **Download CV** buttons always serve that file. Education, experience and certifications come from their own tabs.
Use `**bold**` in languages and similar lines; special LaTeX characters are escaped for you. **View LaTeX source** shows what was compiled.

## Store
Admin > **Store →** (or `/admin/store`) is a Shopify-style back office: Home, Orders, Products, Customers, Discounts, Enquiries, Settings.
- **Product types:** product (stock, courier or collection), digital download (private file, link after payment), service with a fixed price
  (customer picks a preferred date, you confirm), service by quote (enquiry form, no online payment).
- **Where data lives:** orders, customers, stock and enquiries are in `data/store.db` on the server (back this file and `data/downloads/` up;
  they are never committed to GitHub). The catalogue (products, discount codes, settings) is also committed to `content/store-catalog.json`,
  and is restored from there if `data/` is ever lost. Product photos go to GitHub like other uploads.
- **PayFast:** put `PAYFAST_MERCHANT_ID`, `PAYFAST_MERCHANT_KEY` and your passphrase in `server/.env`. Keep `PAYFAST_SANDBOX=1` and test with
  PayFast sandbox credentials first (https://sandbox.payfast.co.za), including a full test purchase. Then set `PAYFAST_SANDBOX=0` and the live keys.
  In PayFast's dashboard set the same passphrase. Payment confirmations arrive at `https://appelirhsa.co.za/payfast/notify`, which must be reachable
  over HTTPS from the internet. If it fails, use **Mark as paid** on the order after checking your PayFast balance.
- **Manual EFT:** fill in the bank details in Settings. Those orders wait 5 days, then cancel and return stock automatically. Card orders wait 3 hours.
- **Emails (optional):** set the `SMTP_*` values in `server/.env`. Without them nothing is emailed: customers see their private order page, and you see
  orders in the admin (check it daily).
- **Storefront:** the shop is a separate-looking site called **Appelirhsa** at `/shop` (own header, search, categories, banner, footer). Name, tagline, announcement bar and banner are in Store > Settings.
- **Customer accounts:** sign up, log in, forgot password and an account page with orders, at `/account`. Guests can still check out. Password reset **needs email**: set the `SMTP_*` values, otherwise nobody can reset a password.
- **Google and GitHub sign-in:** create an OAuth app with each and put the keys in `server/.env` (`GOOGLE_CLIENT_ID/SECRET`, `GITHUB_CLIENT_ID/SECRET`). The buttons appear only when both values for a provider are set.
  - Google: Google Cloud Console > APIs & Services > Credentials > OAuth client ID (Web). Authorised redirect URI: `https://appelirhsa.co.za/account/oauth/google/callback`.
  - GitHub: Settings > Developer settings > OAuth Apps > New. Callback URL: `https://appelirhsa.co.za/account/oauth/github/callback`.
  - Sign in with Apple is not built yet. It needs a paid Apple Developer account. Tell me when you have one.
  - A social sign-in is only accepted when the provider says the email is verified.
- **Refunds:** do the refund in PayFast or your bank first, then press **Refund** on the order.
- **Before opening:** Settings > fill in your full name, physical address, email, phone (the law requires these on the Terms of Sale), turn **Shop is open** on, and publish at least one product.
  While the shop is closed or empty, no Shop link, shop pages or shop legal links appear on the site.

## Keeping GitHub and the server in sync
Admin saves commit to GitHub and are mirrored on the server's disk, so the server clone drifts behind `main`.
When you push code changes from your laptop, update the server with:
```bash
cd /var/www/portfolio && git fetch origin && git reset --hard origin/main && sudo systemctl restart portfolio
```
`reset --hard` is safe here because every admin change is already committed to GitHub.
Only `server/.env`, `data/` and `.venv/` are untracked and survive it.

## Local test (no GitHub)
```bash
JWT_SECRET=$(python3 -c "import secrets;print(secrets.token_urlsafe(48))") COOKIE_SECURE=0 \
ADMIN_PASSWORD_HASH=<hash> .venv/bin/uvicorn server.main:app --port 8001
```
With no `GITHUB_TOKEN` set, saves are written to local files only.

## Fonts and third-party requests
Geist, Inter, Font Awesome (solid) and Chart.js are all in `public/assets/` and are served by your own server after `git pull`.
Nothing is fetched from Google, Cloudflare or jsDelivr, and the site sets no cookies for visitors.
The only outside host a page can contact is Formspree (the contact form), which the Privacy Policy discloses.
The shop sends customers to PayFast's own page only when they choose to pay by card, and that host is allowed in the Content-Security-Policy `form-action`.
(The CV is built on the server with TeX Live fonts.)

## Legal checklist (South Africa, POPIA)
Pages: `/privacy` (Privacy Policy) and `/terms` (Terms of Use & Legal Notice), plus `/terms-of-sale` and `/shipping-returns` when the shop is open; all are linked in the footer.
Their wording lives in `templates/privacy.html`, `templates/terms.html`, `templates/terms_of_sale.html` and `templates/shipping_returns.html`. If you change it, update `LEGAL_UPDATED` in `server/main.py`.
Things the policy promises that you must actually do:
1. **Contact messages:** delete them (in your email and in your Formspree account) within 12 months.
2. **Server logs:** keep Nginx's default rotation (`/etc/logrotate.d/nginx`, `rotate 14`); do not extend it.
3. **Statistics:** the app deletes rows older than 13 months by itself.
4. **Hosting region:** fill in the "Hosting region" field in Admin > Profile > Search & sharing.
5. **Photos and images:** only publish images you own or are licensed to use, and credit sources where required.
6. **Orders:** the Privacy Policy says order records are kept up to 5 years and enquiries 12 months. Delete or anonymise after that.
   For a POPIA deletion request use Store > Customers > **Erase data** (it anonymises orders, deletes enquiries).
7. **Shop legal basics:** the Terms of Sale and Returns pages describe a 7-day cooling-off (ECTA s44) and the CPA defect rights. Honour them.
   Selling as an individual without VAT registration is assumed; if your turnover passes the VAT threshold (R1 million in 12 months), register and update prices and invoices.
8. **CV:** it is a public download. Do not list other people's phone numbers or emails in it without their permission.
This is a good-faith template, not legal advice: have it reviewed by a lawyer or your institution's legal office, and check the
Information Regulator's guidance (inforegulator.org.za) on whether you must register an information officer.
