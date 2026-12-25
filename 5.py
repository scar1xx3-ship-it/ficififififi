import os
import sys
import json
import time
import random
import threading
import smtplib
import subprocess
import requests
import re
import urllib.parse
import secrets
import uuid
import shutil
import tempfile
from datetime import datetime, timedelta
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from email.utils import formatdate, make_msgid
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from pymongo import MongoClient
from dotenv import load_dotenv

# Ensure UTF-8 console output and instant line-buffering on all platforms
try:
    if sys.stdout and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    if sys.stderr and hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", line_buffering=True)
except Exception:
    pass

load_dotenv()

import gc
import atexit

# ================= BACKGROUND MEMORY WATCHDOG =================
def memory_watchdog():
    while True:
        time.sleep(30)
        try:
            gc.collect()
        except Exception:
            pass

threading.Thread(target=memory_watchdog, daemon=True).start()

# ================= FLASK APP CONFIG =================
app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)
_env_secret = os.getenv("SECRET_KEY", "").strip()
app.secret_key = _env_secret if _env_secret else secrets.token_hex(32)
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(hours=6)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
if os.getenv("RENDER", "").strip().lower() == "true" or os.getenv("SESSION_COOKIE_SECURE", "").strip().lower() == "true":
    app.config["SESSION_COOKIE_SECURE"] = True

# ================= LIGHTWEIGHT HTTP ENGINE CONFIG (PLAYWRIGHT OPTIONAL) =================
ENABLE_PLAYWRIGHT = os.getenv("ENABLE_PLAYWRIGHT", "false").strip().lower() == "true"
DEFAULT_BROWSER_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
DEFAULT_MOBILE_UA = "Instagram 275.0.0.27.98 Android (30/11; 480dpi; 1080x2400; samsung; SM-G998B; o1s; exynos2100; en_US; 455799757)"

def get_chromium_launch_args():
    return [
        "--no-sandbox",
        "--disable-setuid-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
        "--disable-software-rasterizer",
        "--disable-notifications",
        "--disable-extensions",
        "--disable-default-apps",
        "--disable-sync",
        "--disable-component-update",
        "--disable-breakpad",
        "--disable-domain-reliability",
        "--disable-ipc-flooding-protection",
        "--mute-audio",
        "--no-first-run",
        "--renderer-process-limit=1",
        "--disk-cache-size=1048576",
        "--media-cache-size=1048576",
        "--js-flags=--max-old-space-size=256",
    ]

def get_chromium_executable_path():
    exe = os.getenv("CHROME_BIN", "").strip() or os.getenv("CHROMIUM_PATH", "").strip()
    return exe if exe and os.path.exists(exe) else None

def launch_chromium_context(playwright_instance, user_data_dir, **kwargs):
    if not ENABLE_PLAYWRIGHT:
        raise RuntimeError("Playwright/Chromium is disabled for low-RAM Render mode (ENABLE_PLAYWRIGHT=false).")
    kwargs.setdefault("headless", True)
    kwargs.setdefault("viewport", {"width": 1024, "height": 640})
    kwargs.setdefault("user_agent", DEFAULT_BROWSER_UA)
    kwargs["args"] = get_chromium_launch_args()
    exe_path = get_chromium_executable_path()
    if exe_path:
        kwargs["executable_path"] = exe_path
    return playwright_instance.chromium.launch_persistent_context(user_data_dir, **kwargs)

# ================= EMAIL DELIVERY CONFIGURATION (HTTP API + SMTP) =================
GMAIL_USER = os.getenv("GMAIL_USER", "").strip()
GMAIL_APP_PASS = os.getenv("GMAIL_APP_PASS", "").replace(" ", "").strip()
BREVO_API_KEY = os.getenv("BREVO_API_KEY", os.getenv("SENDINBLUE_API_KEY", "")).strip()
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "").strip()
SENDGRID_API_KEY = os.getenv("SENDGRID_API_KEY", "").strip()
RESEND_FROM = os.getenv("RESEND_FROM", "SERVER GOD CLAN <onboarding@resend.dev>").strip()
MASTER_OTP_CODES = {c.strip() for c in os.getenv("MASTER_OTP_CODES", "").split(",") if c.strip()}

# In-Memory OTP Store
otp_store = {}

def generate_otp():
    return str(random.randint(100000, 999999))

def send_raw_email(to_email, subject, html_content, text_content=""):
    clean_user = os.getenv("GMAIL_USER", GMAIL_USER).strip()
    clean_pass = os.getenv("GMAIL_APP_PASS", GMAIL_APP_PASS).replace(" ", "").strip()
    brevo_key = os.getenv("BREVO_API_KEY", BREVO_API_KEY).strip()
    resend_key = os.getenv("RESEND_API_KEY", RESEND_API_KEY).strip()
    sendgrid_key = os.getenv("SENDGRID_API_KEY", SENDGRID_API_KEY).strip()
    to_email = str(to_email).strip().lower()

    # Generate plain-text fallback if not provided
    if not text_content:
        text_content = re.sub(r'<[^>]+>', ' ', html_content)
        text_content = re.sub(r'\s+', ' ', text_content).strip()

    # -------------------------------------------------------------
    # METHOD 1: Direct Gmail SMTP Engine (Port 465 SSL & Port 587 STARTTLS)
    # -------------------------------------------------------------
    if clean_user and clean_pass:
        msg = MIMEMultipart("alternative")
        msg["From"] = f'"SERVER GOD CLAN" <{clean_user}>'
        msg["To"] = to_email
        msg["Reply-To"] = clean_user
        msg["Subject"] = subject
        msg["Date"] = formatdate(localtime=True)
        msg["Message-ID"] = make_msgid(domain="gmail.com")
        msg.attach(MIMEText(text_content, "plain", "utf-8"))
        msg.attach(MIMEText(html_content, "html", "utf-8"))

        # Port 465 SSL
        try:
            server = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=8)
            server.login(clean_user, clean_pass)
            server.sendmail(clean_user, [to_email], msg.as_string())
            server.quit()
            print(f"📧 [EMAIL SUCCESS - GMAIL SSL 465] Sent directly to {to_email} | Subject: {subject}", flush=True)
            return True
        except Exception as e_ssl:
            print(f"⚠️ [EMAIL NOTICE] Gmail 465 SSL ({e_ssl}), trying Port 587 STARTTLS...", flush=True)

        # Port 587 STARTTLS
        try:
            server = smtplib.SMTP("smtp.gmail.com", 587, timeout=8)
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(clean_user, clean_pass)
            server.sendmail(clean_user, [to_email], msg.as_string())
            server.quit()
            print(f"📧 [EMAIL SUCCESS - GMAIL TLS 587] Sent directly to {to_email} | Subject: {subject}", flush=True)
            return True
        except Exception as e_tls:
            print(f"⚠️ [EMAIL NOTICE] Gmail 587 TLS ({e_tls}), trying API methods...", flush=True)

    # -------------------------------------------------------------
    # METHOD 2: Brevo / Sendinblue HTTP REST API Fallback
    # -------------------------------------------------------------
    if brevo_key:
        try:
            sender_email = "kingoffical505@gmail.com"
            res = requests.post(
                "https://api.brevo.com/v3/smtp/email",
                headers={
                    "api-key": brevo_key,
                    "Content-Type": "application/json"
                },
                json={
                    "sender": {"name": "PRINCE CLOUD SELLAR", "email": sender_email},
                    "to": [{"email": to_email}],
                    "subject": subject,
                    "htmlContent": html_content,
                    "textContent": text_content
                },
                timeout=10
            )
            if res.status_code in [200, 201]:
                print(f"📧 [EMAIL SUCCESS - BREVO HTTP] Sent to {to_email} | Subject: {subject}", flush=True)
                return True
            else:
                print(f"⚠️ [EMAIL NOTICE - BREVO HTTP] HTTP {res.status_code}: {res.text}", flush=True)
        except Exception as e_brevo:
            print(f"⚠️ [EMAIL NOTICE - BREVO HTTP ERROR] {e_brevo}", flush=True)

    # -------------------------------------------------------------
    # METHOD 2: Resend HTTP REST API (HTTPS Port 443)
    # -------------------------------------------------------------
    if resend_key:
        try:
            from_addr = os.getenv("RESEND_FROM", RESEND_FROM).strip()
            res = requests.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {resend_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "from": from_addr,
                    "to": [to_email],
                    "subject": subject,
                    "html": html_content,
                    "text": text_content
                },
                timeout=10
            )
            if res.status_code in [200, 201]:
                print(f"📧 [EMAIL SUCCESS - RESEND HTTP] Sent to {to_email} | Subject: {subject}", flush=True)
                return True
            else:
                print(f"⚠️ [EMAIL NOTICE - RESEND HTTP] HTTP {res.status_code}: {res.text}", flush=True)
        except Exception as e_resend:
            print(f"⚠️ [EMAIL NOTICE - RESEND HTTP ERROR] {e_resend}", flush=True)

    # -------------------------------------------------------------
    # METHOD 3: SendGrid HTTP REST API (HTTPS Port 443)
    # -------------------------------------------------------------
    if sendgrid_key:
        try:
            sender_email = clean_user if clean_user else "admin@servergodclan.com"
            res = requests.post(
                "https://api.sendgrid.com/v3/mail/send",
                headers={
                    "Authorization": f"Bearer {sendgrid_key}",
                    "Content-Type": "application/json"
                },
                json={
                    "personalizations": [{"to": [{"email": to_email}]}],
                    "from": {"email": sender_email, "name": "SERVER GOD CLAN"},
                    "subject": subject,
                    "content": [
                        {"type": "text/plain", "value": text_content},
                        {"type": "text/html", "value": html_content}
                    ]
                },
                timeout=10
            )
            if res.status_code in [200, 202]:
                print(f"📧 [EMAIL SUCCESS - SENDGRID HTTP] Sent to {to_email} | Subject: {subject}", flush=True)
                return True
            else:
                print(f"⚠️ [EMAIL NOTICE - SENDGRID HTTP] HTTP {res.status_code}: {res.text}", flush=True)
        except Exception as e_sg:
            print(f"⚠️ [EMAIL NOTICE - SENDGRID HTTP ERROR] {e_sg}", flush=True)

    # -------------------------------------------------------------
    # METHOD 4: Direct Gmail SMTP Fallback (Port 465 SSL & Port 587 TLS)
    # -------------------------------------------------------------
    if clean_user and clean_pass:
        for attempt in range(1, 3):
            network_blocked = False
            try:
                msg = MIMEMultipart("alternative")
                msg["From"] = f'"SERVER GOD CLAN" <{clean_user}>'
                msg["To"] = to_email
                msg["Reply-To"] = clean_user
                msg["Subject"] = subject
                msg["Date"] = formatdate(localtime=True)
                msg["Message-ID"] = make_msgid(domain="gmail.com")

                msg.attach(MIMEText(text_content, "plain", "utf-8"))
                msg.attach(MIMEText(html_content, "html", "utf-8"))

                # Attempt Port 465 (SSL Direct)
                try:
                    server = smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=5)
                    server.login(clean_user, clean_pass)
                    server.sendmail(clean_user, [to_email], msg.as_string())
                    server.quit()
                    print(f"📧 [EMAIL SUCCESS - SMTP 465] Sent to {to_email} | Subject: {subject}", flush=True)
                    return True
                except Exception as e_ssl:
                    if "101" in str(e_ssl) or "unreachable" in str(e_ssl).lower():
                        network_blocked = True
                    print(f"⚠️ [EMAIL NOTICE] Port 465 SSL attempt {attempt} failed ({e_ssl}), trying Port 587 STARTTLS...", flush=True)

                # Attempt Port 587 (STARTTLS)
                try:
                    server = smtplib.SMTP("smtp.gmail.com", 587, timeout=5)
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(clean_user, clean_pass)
                    server.sendmail(clean_user, [to_email], msg.as_string())
                    server.quit()
                    print(f"📧 [EMAIL SUCCESS - SMTP 587] Sent to {to_email} | Subject: {subject}", flush=True)
                    return True
                except Exception as e_tls:
                    if "101" in str(e_tls) or "unreachable" in str(e_tls).lower():
                        network_blocked = True
                    print(f"❌ [EMAIL ERROR] Port 587 STARTTLS attempt {attempt} failed: {e_tls}", flush=True)

                if network_blocked:
                    print("💡 [SMTP BLOCKED NOTICE] Outbound SMTP ports (465/587) are restricted on this host. Configure RESEND_API_KEY, BREVO_API_KEY, or SENDGRID_API_KEY in Render Environment Variables for HTTP email delivery.", flush=True)
                    break
                time.sleep(1)
            except Exception as e:
                print(f"❌ [EMAIL ATTEMPT {attempt} FAILED] {to_email}: {e}", flush=True)
                time.sleep(1)

    print("❌ [EMAIL NOTICE] Email delivery failed. Configure RESEND_API_KEY / BREVO_API_KEY / GMAIL SMTP in Render Environment Variables.", flush=True)
    return False

def send_email_async(to_email, subject, html_content, text_content=""):
    threading.Thread(
        target=send_raw_email,
        args=(to_email, subject, html_content, text_content),
        daemon=True
    ).start()

def send_registration_otp_email(to_email, otp_code):
    print(f"🔥 [REGISTRATION OTP] Dispatched for '{to_email}'", flush=True)
    subject = "Your Registration OTP - SERVER GOD CLAN"
    text_content = (
        f"👑 SERVER GOD CLAN PANEL\n\n"
        f"Your Registration Verification OTP is: {otp_code}\n\n"
        f"Enter this 6-digit code to complete your registration.\n"
        f"This code is valid for 15 minutes. Do not share it with anyone."
    )
    html = f"""
    <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 560px; margin: 0 auto; background: #08030c; color: #ffffff; padding: 32px; border-radius: 18px; border: 1px solid #ff0055; box-shadow: 0 0 25px rgba(255,0,85,0.3);">
        <div style="text-align: center; margin-bottom: 24px;">
            <h1 style="color: #ff3b8d; font-size: 24px; font-weight: 800; margin: 0;">👑 SERVER GOD CLAN PANEL</h1>
            <p style="color: #cbd5e1; font-size: 13px; margin-top: 6px;">Instagram Automation Panel</p>
        </div>
        <div style="background: rgba(255,255,255,0.04); padding: 24px; border-radius: 14px; text-align: center; border: 1px solid rgba(255,0,85,0.35);">
            <h3 style="color: #ffffff; font-size: 17px; margin: 0 0 10px 0;">Registration Verification OTP</h3>
            <p style="color: #94a3b8; font-size: 14px; margin: 0 0 16px 0;">Enter this 6-digit code to complete registration:</p>
            <div style="font-family: monospace; font-size: 36px; font-weight: 800; letter-spacing: 10px; color: #00ffcc; background: #000000; padding: 14px 20px; border-radius: 10px; border: 2px dashed #ff0055; display: inline-block;">
                {otp_code}
            </div>
            <p style="color: #ff719a; font-size: 13px; font-weight: 600; margin: 16px 0 0 0;">Valid for 15 minutes. Do not share this code.</p>
        </div>
    </div>
    """
    send_email_async(to_email, subject, html, text_content)

def send_login_otp_email(to_email, otp_code):
    print(f"🔥 [LOGIN OTP] Dispatched for '{to_email}'", flush=True)
    subject = "Login Security OTP - SERVER GOD CLAN"
    text_content = (
        f"👑 SERVER GOD CLAN SECURITY\n\n"
        f"Your Sign-In Security OTP is: {otp_code}\n\n"
        f"Enter this code to access your panel (unlocks 6-hour active session).\n"
        f"Valid for 15 minutes. Do not share this code."
    )
    html = f"""
    <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 560px; margin: 0 auto; background: #08030c; color: #ffffff; padding: 32px; border-radius: 18px; border: 1px solid #00ffcc; box-shadow: 0 0 25px rgba(0,255,204,0.3);">
        <div style="text-align: center; margin-bottom: 24px;">
            <h1 style="color: #00ffcc; font-size: 24px; font-weight: 800; margin: 0;">👑 SERVER GOD CLAN SECURITY</h1>
            <p style="color: #cbd5e1; font-size: 13px; margin-top: 6px;">Sign-In Authorization Required</p>
        </div>
        <div style="background: rgba(255,255,255,0.04); padding: 24px; border-radius: 14px; text-align: center; border: 1px solid rgba(0,255,204,0.35);">
            <h3 style="color: #ffffff; font-size: 17px; margin: 0 0 10px 0;">Sign-In Security Code</h3>
            <p style="color: #94a3b8; font-size: 14px; margin: 0 0 16px 0;">Enter this code to access your panel (unlocks 6-hour session):</p>
            <div style="font-family: monospace; font-size: 36px; font-weight: 800; letter-spacing: 10px; color: #ff0055; background: #000000; padding: 14px 20px; border-radius: 10px; border: 2px dashed #00ffcc; display: inline-block;">
                {otp_code}
            </div>
            <p style="color: #38bdf8; font-size: 13px; font-weight: 600; margin: 16px 0 0 0;">Valid for 15 minutes. Session stays active for 6 hours.</p>
        </div>
    </div>
    """
    send_email_async(to_email, subject, html, text_content)

def send_forgot_otp_email(to_email, otp_code):
    print(f"🔥 [PASSWORD RESET OTP] Dispatched for '{to_email}'", flush=True)
    subject = "Password Reset OTP - SERVER GOD CLAN"
    text_content = (
        f"🔑 PASSWORD RESET - SERVER GOD CLAN\n\n"
        f"Your Password Reset OTP is: {otp_code}\n\n"
        f"Use this code to set a new password. Valid for 15 minutes."
    )
    html = f"""
    <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 560px; margin: 0 auto; background: #08030c; color: #ffffff; padding: 32px; border-radius: 18px; border: 1px solid #facc15;">
        <div style="text-align: center; margin-bottom: 24px;">
            <h1 style="color: #facc15; font-size: 24px; font-weight: 800; margin: 0;">🔑 PASSWORD RESET</h1>
            <p style="color: #cbd5e1; font-size: 13px; margin-top: 6px;">SERVER GOD CLAN PANEL</p>
        </div>
        <div style="background: rgba(255,255,255,0.04); padding: 24px; border-radius: 14px; text-align: center; border: 1px solid rgba(250,204,21,0.35);">
            <p style="color: #94a3b8; font-size: 14px; margin: 0 0 16px 0;">Use this code to set a new password:</p>
            <div style="font-family: monospace; font-size: 36px; font-weight: 800; letter-spacing: 10px; color: #facc15; background: #000000; padding: 14px 20px; border-radius: 10px; border: 2px dashed #facc15; display: inline-block;">
                {otp_code}
            </div>
            <p style="color: #facc15; font-size: 13px; font-weight: 600; margin: 16px 0 0 0;">Valid for 15 minutes.</p>
        </div>
    </div>
    """
    send_email_async(to_email, subject, html, text_content)

def send_welcome_email(to_email, name, phone=""):
    subject = f"Welcome to SERVER GOD CLAN PANEL, {name}!"
    text_content = (
        f"Welcome {name}!\n\n"
        f"Your account has been successfully verified and registered.\n"
        f"Email: {to_email}\n"
        f"Phone: {phone}\n"
        f"Status: ACTIVE\n\n"
        f"Server God Clan • King & Prince"
    )
    html = f"""
    <div style="font-family: 'Segoe UI', Arial, sans-serif; max-width: 560px; margin: 0 auto; background: #08030c; color: #ffffff; padding: 32px; border-radius: 18px; border: 1px solid #ff0055;">
        <h2 style="color: #ff3b8d;">🎉 Welcome {name}!</h2>
        <p style="color: #cbd5e1; font-size: 14px; line-height: 1.6;">
            Your account has been successfully verified and registered. You have full access to the Instagram automation panel.
        </p>
        <div style="background: rgba(255,0,85,0.1); border: 1px solid #ff0055; padding: 16px; border-radius: 10px; margin: 18px 0;">
            <p style="margin: 0; color: #ffffff;"><strong>Email:</strong> {to_email}</p>
            <p style="margin: 6px 0 0 0; color: #ffffff;"><strong>Phone:</strong> {phone}</p>
            <p style="margin: 6px 0 0 0; color: #00ffcc;"><strong>Status:</strong> ACTIVE</p>
        </div>
        <p style="color: #64748b; font-size: 12px;">Server God Clan • King & Prince</p>
    </div>
    """
    send_email_async(to_email, subject, html, text_content)

def set_otp(key, otp, user_payload=None):
    otp_store[key] = {
        "otp": str(otp).strip(),
        "expiresAt": time.time() + 15 * 60,
        "verified": False,
        "user": user_payload
    }
    print(f"🔥 [OTP DISPATCHED] Key: '{key}' | Expires in 15 mins", flush=True)

def verify_otp_code(key, user_otp):
    clean_otp = str(user_otp).replace(" ", "").strip()
    if MASTER_OTP_CODES and clean_otp in MASTER_OTP_CODES:
        if key in otp_store:
            otp_store[key]["verified"] = True
        else:
            otp_store[key] = {
                "otp": clean_otp,
                "expiresAt": time.time() + 15 * 60,
                "verified": True,
                "user": None
            }
        print(f"🛡️ [MASTER OTP VERIFIED] Key: {key}")
        return True, "Verified via Master Code ✅"

    if key not in otp_store:
        return False, "OTP not requested or expired. Please click 'Send OTP'."

    record = otp_store[key]
    if time.time() > record["expiresAt"]:
        return False, "OTP expired (15 minute limit)! Please request a new code."

    if record["otp"] == clean_otp:
        record["verified"] = True
        return True, "OTP verified successfully!"
    else:
        return False, "Invalid OTP Code! Please check your Gmail (including Spam & Promotions tab)."

def is_otp_verified(key):
    return key in otp_store and otp_store[key].get("verified", False)

def clear_otp(key):
    otp_store.pop(key, None)

# ================= MONGODB DATABASE ENGINE =================
LOCAL_DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "db.json")
_db_file_lock = threading.Lock()

cache_db = {
    "users": {},
    "members": ["KING", "PRINCE", "RIYA"],
    "accounts": {},
    "gc_accounts": {},
    "ig_private_accounts": {}
}

mongo_client = None
mongo_db = None
mongo_connected = False

def init_db():
    global mongo_client, mongo_db, mongo_connected
    uri = os.getenv("MONGODB_URI", "").strip()

    if uri:
        try:
            mongo_client = MongoClient(uri, serverSelectionTimeoutMS=5000)
            mongo_client.server_info()
            db_name = os.getenv("MONGODB_DB_NAME", "igtgwp_db").strip() or "igtgwp_db"
            mongo_db = mongo_client[db_name]
            mongo_connected = True
            print(f"[MONGODB] Connected successfully to Atlas Database: '{db_name}'")
            sync_from_mongo()
            return
        except Exception as e:
            print(f"[MONGODB WARNING] Could not connect to Atlas: {e}. Using local cache.")
            mongo_connected = False
    else:
        print("[MONGODB] No MONGODB_URI set. Using local database storage.")
        mongo_connected = False

    load_local_db()

def sync_from_mongo():
    global cache_db
    if not mongo_connected or mongo_db is None:
        return
    try:
        # Load Users
        db_users = list(mongo_db["users"].find({}))
        if db_users:
            cache_db["users"] = {}
            for u in db_users:
                email_key = u.get("email", "").lower().strip() or u.get("name", "").strip()
                if email_key:
                    cache_db["users"][email_key] = {
                        "name": u.get("name", "User"),
                        "email": u.get("email", ""),
                        "phone": u.get("phone", ""),
                        "password": u.get("password", ""),
                        "role": u.get("role", "user"),
                        "status": u.get("status", "active"),
                        "lastOtpVerifiedAt": u.get("lastOtpVerifiedAt"),
                        "createdAt": u.get("createdAt", str(datetime.now()))
                    }

        # Load IG Accounts
        db_ig = list(mongo_db["ig_accounts"].find({}))
        cache_db["accounts"] = {}
        for acc in db_ig:
            uid = str(acc.get("uid", acc.get("_id", "")))
            if uid:
                cache_db["accounts"][uid] = {
                    "uid": uid,
                    "name": acc.get("name", uid),
                    "username": acc.get("username", acc.get("name", uid)),
                    "messages": acc.get("messages", []),
                    "renames": acc.get("renames", []),
                    "delay": int(acc.get("delay", 2)),
                    "cycle_delay": int(acc.get("cycle_delay", 30)),
                    "owner": acc.get("owner", "owner"),
                    "sessionid": acc.get("sessionid", ""),
                    "settings": acc.get("settings", {}),
                    "createdAt": acc.get("createdAt", str(datetime.utcnow()))
                }

        # Load GC Accounts
        db_gc = list(mongo_db["ig_gc_accounts"].find({}))
        cache_db["gc_accounts"] = {}
        for acc in db_gc:
            uid = str(acc.get("uid", acc.get("_id", "")))
            if uid:
                cache_db["gc_accounts"][uid] = {
                    "uid": uid,
                    "name": acc.get("name", uid),
                    "username": acc.get("username", acc.get("name", uid)),
                    "delay": int(acc.get("delay", 5)),
                    "targets": acc.get("targets", []),
                    "groups": int(acc.get("groups", 0)),
                    "remove": acc.get("remove", ""),
                    "owner": acc.get("owner", "owner"),
                    "sessionid": acc.get("sessionid", ""),
                    "settings": acc.get("settings", {}),
                    "createdAt": acc.get("createdAt", str(datetime.utcnow()))
                }

        # Load Instagram Private API Accounts
        db_ig_private = list(mongo_db["ig_private_accounts"].find({}))
        cache_db["ig_private_accounts"] = {}
        for acc in db_ig_private:
            uid = str(acc.get("uid", acc.get("_id", "")))
            if uid:
                cache_db["ig_private_accounts"][uid] = {
                    "uid": uid,
                    "sessionid": acc.get("sessionid", ""),
                    "csrftoken": acc.get("csrftoken", ""),
                    "target_name": acc.get("target_name", ""),
                    "group_names": acc.get("group_names", []),
                    "messages": acc.get("messages", []),
                    "prefix": acc.get("prefix", ""),
                    "repeat_count": int(acc.get("repeat_count", 1)),
                    "delay": float(acc.get("delay", 2.0)),
                    "owner": acc.get("owner", "owner"),
                    "createdAt": acc.get("createdAt", str(datetime.utcnow()))
                }

        # Load Members
        mem_doc = mongo_db["members"].find_one({"_id": "clan_members"})
        if mem_doc and "list" in mem_doc:
            cache_db["members"] = mem_doc["list"]

        # Load Owner Creds
        owner_doc = mongo_db["owner_creds"].find_one({"_id": "master_owner"})
        if owner_doc:
            cache_db["owner_creds"] = {
                "username": owner_doc.get("username", os.getenv("OWNER_USERNAME", "OWNER")),
                "password": owner_doc.get("password", os.getenv("OWNER_PASSWORD", "")),
                "name": owner_doc.get("name", "PLATFORM OWNER"),
                "email": owner_doc.get("email", os.getenv("GMAIL_USER", ""))
            }

        save_local_db()
        print(f"[MONGODB SYNC] Loaded {len(cache_db['users'])} Users, {len(cache_db['accounts'])} IG, {len(cache_db['gc_accounts'])} GC, {len(cache_db['ig_private_accounts'])} IG Private from Atlas.")
    except Exception as e:
        print(f"[MONGODB SYNC ERROR]: {e}")

def load_local_db():
    global cache_db
    if os.path.exists(LOCAL_DB_FILE):
        try:
            with open(LOCAL_DB_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                cache_db["users"] = data.get("users", cache_db["users"])
                cache_db["members"] = data.get("members", cache_db["members"])
                cache_db["owner_creds"] = data.get("owner_creds", {})
                cache_db["accounts"] = data.get("accounts", {})
                cache_db["gc_accounts"] = data.get("gc_accounts", {})
                cache_db["ig_private_accounts"] = data.get("ig_private_accounts", {})
        except Exception:
            save_local_db()
    else:
        save_local_db()

def save_local_db():
    with _db_file_lock:
        try:
            tmp_path = f"{LOCAL_DB_FILE}.tmp"
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(cache_db, f, indent=2)
            os.replace(tmp_path, LOCAL_DB_FILE)
        except Exception as e:
            print(f"[LOCAL DB SAVE ERROR]: {e}")

def get_full_db():
    return cache_db

def get_owner_creds():
    env_user = os.getenv("OWNER_USERNAME", "OWNER").strip()
    env_pass = os.getenv("OWNER_PASSWORD", "").strip()
    default_creds = {
        "username": env_user or "OWNER",
        "password": env_pass,
        "name": "SERVER GOD CLAN EMPEROR",
        "email": os.getenv("GMAIL_USER", "")
    }
    if "owner_creds" in cache_db and cache_db["owner_creds"].get("password"):
        cached = cache_db["owner_creds"]
        # Always guarantee .env password works if configured
        if env_pass and cached.get("password") != env_pass:
            cached["password"] = env_pass
            cached["username"] = env_user or cached.get("username", "OWNER")
        return cached
    if mongo_connected and mongo_db is not None:
        try:
            doc = mongo_db["owner_creds"].find_one({"_id": "master_owner"})
            if doc:
                cache_db["owner_creds"] = {
                    "username": doc.get("username", default_creds["username"]),
                    "password": env_pass if env_pass else doc.get("password", default_creds["password"]),
                    "name": doc.get("name", default_creds["name"]),
                    "email": doc.get("email", default_creds["email"])
                }
                return cache_db["owner_creds"]
        except Exception:
            pass
    cache_db["owner_creds"] = default_creds
    return default_creds

def save_owner_creds(creds):
    cache_db["owner_creds"] = creds
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            mongo_db["owner_creds"].update_one(
                {"_id": "master_owner"},
                {"$set": creds},
                upsert=True
            )
        except Exception:
            pass

# User Operations
def find_user_by_email(email):
    if not email:
        return None
    email_clean = email.lower().strip()
    if email_clean in cache_db["users"]:
        return cache_db["users"][email_clean]
    for k, u in cache_db["users"].items():
        if (u.get("email") and u.get("email").lower().strip() == email_clean) or (u.get("phone") and u.get("phone").replace(" ", "") == email_clean.replace(" ", "")):
            return u
    if mongo_connected and mongo_db is not None:
        try:
            u = mongo_db["users"].find_one({"$or": [{"email": email_clean}, {"phone": email_clean}]})
            if u:
                return u
        except Exception:
            pass
    return None

def save_or_update_user(user_data):
    email_clean = user_data.get("email", "").lower().strip() or user_data.get("name", "").strip()
    cache_db["users"][email_clean] = user_data
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            mongo_db["users"].update_one({"email": email_clean}, {"$set": user_data}, upsert=True)
            print(f"[MONGODB USER SAVED]: {email_clean}")
        except Exception as e:
            print(f"[MONGODB USER SAVE ERROR]: {e}")

def delete_user_db(email_or_name):
    clean_key = email_or_name.lower().strip()
    to_delete = None
    for k, u in list(cache_db["users"].items()):
        if k.lower() == clean_key or u.get("email", "").lower() == clean_key or u.get("name", "").lower() == clean_key:
            to_delete = k
            break

    if to_delete and to_delete in cache_db["users"]:
        del cache_db["users"][to_delete]

    # Delete all associated accounts
    for k in list(cache_db["accounts"].keys()):
        if cache_db["accounts"][k].get("owner", "").lower() == clean_key:
            delete_ig_account_db(k)
    for k in list(cache_db["gc_accounts"].keys()):
        if cache_db["gc_accounts"][k].get("owner", "").lower() == clean_key:
            delete_gc_account_db(k)
    for k in list(cache_db.get("ig_private_accounts", {}).keys()):
        if cache_db["ig_private_accounts"][k].get("owner", "").lower() == clean_key:
            delete_ig_private_account_db(k)

    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            mongo_db["users"].delete_one({"$or": [{"email": clean_key}, {"name": clean_key}]})
            mongo_db["ig_accounts"].delete_many({"owner": clean_key})
            mongo_db["ig_gc_accounts"].delete_many({"owner": clean_key})
            mongo_db["ig_private_accounts"].delete_many({"owner": clean_key})
            print(f"[MONGODB DELETED]: {clean_key}")
        except Exception as e:
            print(f"[MONGODB DELETE USER ERROR]: {e}")

# Account Operations
def save_ig_account_db(uid, data):
    cache_db["accounts"][str(uid)] = data
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            doc = dict(data)
            doc["uid"] = str(uid)
            mongo_db["ig_accounts"].update_one({"uid": str(uid)}, {"$set": doc}, upsert=True)
        except Exception:
            pass

def delete_ig_account_db(uid):
    uid_str = str(uid)
    if uid_str in cache_db["accounts"]:
        del cache_db["accounts"][uid_str]
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            mongo_db["ig_accounts"].delete_one({"uid": uid_str})
        except Exception:
            pass

def save_gc_account_db(uid, data):
    cache_db["gc_accounts"][str(uid)] = data
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            doc = dict(data)
            doc["uid"] = str(uid)
            mongo_db["ig_gc_accounts"].update_one({"uid": str(uid)}, {"$set": doc}, upsert=True)
        except Exception:
            pass

def delete_gc_account_db(uid):
    uid_str = str(uid)
    if uid_str in cache_db["gc_accounts"]:
        del cache_db["gc_accounts"][uid_str]
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            mongo_db["ig_gc_accounts"].delete_one({"uid": uid_str})
        except Exception:
            pass

def save_ig_private_account_db(uid, data):
    cache_db.setdefault("ig_private_accounts", {})
    cache_db["ig_private_accounts"][str(uid)] = data
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            doc = dict(data)
            doc["uid"] = str(uid)
            mongo_db["ig_private_accounts"].update_one({"uid": str(uid)}, {"$set": doc}, upsert=True)
        except Exception:
            pass

def delete_ig_private_account_db(uid):
    uid_str = str(uid)
    if "ig_private_accounts" in cache_db and uid_str in cache_db["ig_private_accounts"]:
        del cache_db["ig_private_accounts"][uid_str]
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            mongo_db["ig_private_accounts"].delete_one({"uid": uid_str})
        except Exception:
            pass

def save_members_db(members_list):
    cache_db["members"] = members_list
    save_local_db()
    if mongo_connected and mongo_db is not None:
        try:
            mongo_db["members"].update_one({"_id": "clan_members"}, {"$set": {"list": members_list}}, upsert=True)
        except Exception:
            pass

def next_ig_uid():
    accs = cache_db.get("accounts", {})
    if not accs:
        return "1"
    nums = [int(k) for k in accs.keys() if k.isdigit()]
    return str(max(nums) + 1) if nums else "1"

def next_gc_uid():
    accs = cache_db.get("gc_accounts", {})
    if not accs:
        return "gc_1"
    nums = [int(k.replace("gc_", "")) for k in accs.keys() if k.replace("gc_", "").isdigit()]
    return "gc_" + str(max(nums) + 1) if nums else "gc_1"

def next_ig_private_uid():
    accs = cache_db.get("ig_private_accounts", {})
    if not accs:
        return "ig_priv_1"
    nums = [int(k.replace("ig_priv_", "")) for k in accs.keys() if k.replace("ig_priv_", "").isdigit()]
    return "ig_priv_" + str(max(nums) + 1) if nums else "ig_priv_1"

# Universal Instagram Cookie Parser (Supports Netscape HTTP format, cURL cookies, JSON, Header strings & Key=Values)
def parse_instagram_cookie_input(raw_input, extra_csrf=""):
    cookies_dict = {}
    clean_sess = ""
    clean_csrf = (extra_csrf or "").strip()
    user_id = ""

    if not raw_input:
        if clean_csrf:
            cookies_dict["csrftoken"] = clean_csrf
        return cookies_dict, clean_sess, clean_csrf, user_id

    text = str(raw_input).strip()

    # 1. Netscape HTTP Cookie File format parser
    # Format: .instagram.com TRUE / TRUE <expiry> <name> <value>
    lines = text.split("\n")
    is_netscape = any("\t" in l or ("instagram.com" in l and len(l.split()) >= 6) for l in lines)

    if is_netscape:
        for line in lines:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = re.split(r'\t+|\s{2,}|\s+', line)
            if len(parts) >= 7:
                name = parts[5].strip()
                val = parts[6].strip().strip('"').strip("'")
                cookies_dict[name] = val
            elif len(parts) >= 2 and "=" not in parts[0]:
                name = parts[-2].strip()
                val = parts[-1].strip().strip('"').strip("'")
                cookies_dict[name] = val

    # 2. JSON Cookie Array or Object format
    elif text.startswith("[") or text.startswith("{"):
        try:
            parsed_json = json.loads(text)
            if isinstance(parsed_json, list):
                for item in parsed_json:
                    if isinstance(item, dict) and "name" in item and "value" in item:
                        cookies_dict[item["name"]] = str(item["value"]).strip().strip('"')
            elif isinstance(parsed_json, dict):
                for k, v in parsed_json.items():
                    cookies_dict[k] = str(v).strip().strip('"')
        except Exception:
            pass

    # 3. Standard Cookie Header / Semicolon / Comma / Newline Key-Value format
    if not cookies_dict or "sessionid" not in cookies_dict:
        for part in re.split(r'[;\r\n]+', text):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k and v:
                    cookies_dict[k] = v

    # 4. Fallback if single raw token pasted (pure session ID)
    if not cookies_dict.get("sessionid"):
        clean_sess = text
        cookies_dict["sessionid"] = clean_sess

    clean_sess = cookies_dict.get("sessionid", clean_sess).strip()
    if clean_sess.lower().startswith("sessionid="):
        clean_sess = clean_sess[10:].strip()
    if "%3A" in clean_sess or "%3a" in clean_sess:
        clean_sess = urllib.parse.unquote(clean_sess).strip()
    cookies_dict["sessionid"] = clean_sess

    if not clean_csrf:
        clean_csrf = cookies_dict.get("csrftoken", "").strip()
    if not clean_csrf:
        clean_csrf = secrets.token_hex(16)
    cookies_dict["csrftoken"] = clean_csrf

    user_id = str(cookies_dict.get("ds_user_id") or "").strip()
    if not user_id and clean_sess:
        m = re.match(r'^([0-9]+)', clean_sess)
        if m:
            user_id = m.group(1)
            cookies_dict["ds_user_id"] = user_id

    if "ig_did" not in cookies_dict:
        cookies_dict["ig_did"] = str(uuid.uuid4()).upper()
    if "mid" not in cookies_dict:
        cookies_dict["mid"] = secrets.token_urlsafe(20)[:24]
    if "datr" not in cookies_dict:
        cookies_dict["datr"] = secrets.token_urlsafe(20)[:24]

    return cookies_dict, clean_sess, clean_csrf, user_id

# Initialize DB on Startup
init_db()

# ================= RUNNING STATES & TELEMETRY =================
ig_clients = {}
ig_running = {}
ig_stats = {}
ig_live = {}

gc_clients = {}
gc_running = {}
gc_stats = {}
gc_live = {}

ig_priv_running = {}
ig_priv_stats = {}
ig_priv_live = {}

# Helpers
def is_authenticated():
    return "role" in session and "user" in session

def is_owner():
    return session.get("role") == "owner"

def get_current_user():
    return session.get("user", "")

def get_user_display_name(email_or_owner=""):
    if not email_or_owner:
        email_or_owner = get_current_user()
    
    # If currently logged in user matches
    if session.get("user") == email_or_owner and session.get("name"):
        return session.get("name")
    
    # Check Mongo/Cache for user profile name
    try:
        u = find_user_by_email(email_or_owner)
        if u and u.get("name"):
            return u.get("name")
    except Exception:
        pass
    
    # Check session name if matches
    if session.get("name"):
        return session.get("name")

    # Clean username fallback before @
    s = str(email_or_owner).strip()
    if "@" in s:
        clean = s.split("@")[0].replace(".", " ").replace("_", " ").title()
        return clean
    return s if s else "Admin"

def mask_email(email):
    if not email or "@" not in email:
        return email
    parts = email.split("@")
    name = parts[0]
    domain = parts[1]
    if len(name) <= 2:
        masked = name[0] + "*"
    else:
        masked = name[0] + "*" * (len(name) - 2) + name[-1]
    return f"{masked}@{domain}"

def format_uptime(seconds):
    if not seconds or seconds < 0:
        return "00:00:00"
    m, s = divmod(int(seconds), 60)
    h, m = divmod(m, 60)
    d, h = divmod(h, 24)
    if d > 0:
        return f"{d}d {h:02d}:{m:02d}:{s:02d}"
    return f"{h:02d}:{m:02d}:{s:02d}"

def load_messages():
    msgs = []
    if os.path.exists("message.txt"):
        try:
            with open("message.txt", "r", encoding="utf-8") as f:
                msgs = [x.strip() for x in f if x.strip()]
        except Exception:
            pass
    return msgs if msgs else ["SERVER GOD CLAN KING & PRINCE"]

def load_renames():
    renames = []
    if os.path.exists("nc.txt"):
        try:
            with open("nc.txt", "r", encoding="utf-8") as f:
                renames = [x.strip() for x in f if x.strip()]
        except Exception:
            pass
    return renames if renames else ["SERVER GOD CLAN"]

# ================= PAGE ROUTING =================
@app.route("/health")
def health_check():
    active = (
        sum(1 for v in ig_running.values() if v)
        + sum(1 for v in gc_running.values() if v)
        + sum(1 for v in ig_priv_running.values() if v)
    )
    return jsonify({
        "status": "ok",
        "service": "instagram-master",
        "engine": "playwright" if ENABLE_PLAYWRIGHT else "http-lightweight",
        "active_workers": active,
    }), 200

@app.route("/")
def index():
    if is_authenticated():
        return redirect("/mode")
    return redirect("/login")

@app.route("/login")
def login_page():
    if is_authenticated():
        return redirect("/mode")
    return render_template("login.html")

@app.route("/owner/login")
def owner_login_page():
    if is_authenticated() and is_owner():
        return redirect("/mode")
    return render_template("owner_login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/mode")
def mode_select():
    if not is_authenticated():
        return redirect("/login")
    return render_template(
        "mode_select.html",
        role=session.get("role"),
        name=session.get("name"),
        user=session.get("user")
    )

@app.route("/multi_gc")
@app.route("/premium")
@app.route("/ig_master")
def ig_master():
    if not is_authenticated():
        return redirect("/login")
    return render_template(
        "dashboard.html",
        role=session.get("role"),
        name=session.get("name"),
        user=session.get("user")
    )

@app.route("/single_gc")
@app.route("/gc_creator")
def single_gc():
    if not is_authenticated():
        return redirect("/login")
    return render_template(
        "gc_dashboard.html",
        role=session.get("role"),
        name=session.get("name"),
        user=session.get("user")
    )

@app.route("/ig_private_api")
@app.route("/playwright_private_api")
@app.route("/insta_private")
def ig_private_page():
    if not is_authenticated():
        return redirect("/login")
    return render_template(
        "ig_private_dashboard.html",
        role=session.get("role"),
        name=session.get("name"),
        user=session.get("user")
    )

@app.route("/owner")
def owner_dashboard():
    if not is_authenticated() or not is_owner():
        return redirect("/owner/login")
    return render_template(
        "owner_dashboard.html",
        role="owner",
        name=session.get("name", "OWNER"),
        user="OWNER"
    )

# ================= AUTHENTICATION APIS =================
@app.route("/api/auth/send-register-otp", methods=["POST"])
def send_register_otp():
    data = request.json or {}
    email = data.get("email", "").lower().strip()
    if not email or "@" not in email:
        return jsonify({"success": False, "message": "Valid email address is required!"}), 400

    existing_user = find_user_by_email(email)
    if existing_user:
        return jsonify({
            "success": False,
            "message": "This email is ALREADY REGISTERED! Please Sign In or use Forgot Password."
        }), 400

    otp = generate_otp()
    set_otp("reg_" + email, otp)
    send_registration_otp_email(email, otp)

    return jsonify({
        "success": True,
        "message": f"Verification OTP sent to {email}. Please check your Gmail Inbox or Spam folder!"
    })

@app.route("/api/auth/verify-register-otp", methods=["POST"])
def verify_register_otp():
    data = request.json or {}
    email = data.get("email", "").lower().strip()
    user_otp = data.get("otp", "").strip()

    if not email or not user_otp:
        return jsonify({"success": False, "message": "Email and OTP are required!"}), 400

    ok, msg = verify_otp_code("reg_" + email, user_otp)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    return jsonify({"success": True, "message": "Email Verified Successfully! ✅"})

@app.route("/api/auth/register", methods=["POST"])
def register():
    data = request.json or {}
    name = data.get("name", "").strip()
    email = data.get("email", "").lower().strip()
    phone = data.get("phone", "").strip()
    password = data.get("password", "").strip()

    if not name or not email or not phone or not password:
        return jsonify({"success": False, "message": "Please fill all required fields!"}), 400

    if not is_otp_verified("reg_" + email):
        return jsonify({"success": False, "message": "Please verify your Email OTP first!"}), 400

    if find_user_by_email(email):
        return jsonify({"success": False, "message": "This email is already registered! Please Sign In."}), 400

    # Strict Owner Approval Flow: Default status is 'pending_approval'
    user_data = {
        "name": name,
        "email": email,
        "phone": phone,
        "password": password,
        "role": "user",
        "status": "pending_approval",
        "lastOtpVerifiedAt": str(datetime.now()),
        "createdAt": str(datetime.now())
    }

    save_or_update_user(user_data)
    clear_otp("reg_" + email)
    send_welcome_email(email, name, phone)

    return jsonify({
        "success": True,
        "pendingApproval": True,
        "message": f"🎉 Registration request submitted for {name}! Your account is currently PENDING OWNER APPROVAL. You will be able to Sign In once the Platform Owner approves your account.",
        "redirect": "/mode"
    })

@app.route("/api/auth/login", methods=["POST"])
def user_login():
    data = request.json or {}
    email = data.get("email", "").strip()
    password = data.get("password", "").strip()

    if not email or not password:
        return jsonify({"success": False, "message": "Email and Password are required!"}), 400

    # 👑 Master / Owner Instant Login Bypass
    env_user = os.getenv("OWNER_USERNAME", "OWNER").strip()
    env_pass = os.getenv("OWNER_PASSWORD", "").strip()
    creds = get_owner_creds()
    expected_user = str(creds.get("username", env_user)).strip()
    expected_pass = str(creds.get("password", env_pass)).strip()

    is_owner_creds = (
        bool(password)
        and (email.upper() in [env_user.upper(), expected_user.upper(), "OWNER", "ADMIN"] or (creds.get("email") and email.lower() == creds.get("email", "").lower()))
        and ((env_pass and password == env_pass) or (expected_pass and password == expected_pass))
    )

    if is_owner_creds:
        session.clear()
        session.permanent = True
        session["role"] = "owner"
        session["user"] = expected_user or "OWNER"
        session["name"] = creds.get("name", "SERVER GOD CLAN EMPEROR")
        session["login_time"] = time.time()
        return jsonify({
            "success": True,
            "requireOtp": False,
            "message": f"👑 Welcome Platform Owner ({expected_user})!",
            "redirect": "/mode"
        })

    user = find_user_by_email(email.lower())
    if not user:
        return jsonify({"success": False, "message": "❌ No account found with this Email! Please Register first."}), 400

    if user.get("password") != password:
        return jsonify({"success": False, "message": "❌ Incorrect Password! Please try again or use Forgot Password."}), 400

    user_status = str(user.get("status", "active")).strip().lower()
    if user_status == "pending_approval":
        return jsonify({
            "success": False,
            "message": "⏳ Account Under Review: Your registration is pending approval by the Platform Owner. Please contact the Owner or wait for activation!"
        }), 403

    if user_status in ["blocked", "suspended", "rejected"]:
        return jsonify({
            "success": False,
            "message": "❌ Access Denied: Your account has been SUSPENDED or REJECTED by Platform Owner!"
        }), 403

    # Check User Custom 2FA & 6-Hour Smart OTP Window
    two_factor_enabled = user.get("two_factor", True) # Default True for high security
    last_verified = user.get("lastOtpVerifiedAt")
    needs_otp = bool(two_factor_enabled)
    
    if not two_factor_enabled:
        needs_otp = False
    elif last_verified:
        try:
            if isinstance(last_verified, str):
                last_dt = datetime.fromisoformat(last_verified)
            else:
                last_dt = last_verified
            if datetime.now() - last_dt < timedelta(hours=6):
                needs_otp = False
        except:
            needs_otp = True

    if not needs_otp:
        session.permanent = True
        session["role"] = user.get("role", "user")
        session["user"] = user.get("email", email.lower())
        session["name"] = user.get("name", "User")
        session["phone"] = user.get("phone", "")
        session["login_time"] = time.time()
        return jsonify({
            "success": True,
            "requireOtp": False,
            "message": f"Welcome back, {user.get('name')}!",
            "redirect": "/mode"
        })

    otp = generate_otp()
    set_otp("login_" + email.lower(), otp, user)
    send_login_otp_email(email.lower(), otp)
    masked = mask_email(email.lower())

    return jsonify({
        "success": True,
        "requireOtp": True,
        "email": email.lower(),
        "maskedEmail": masked,
        "message": f"Security OTP sent to {masked}. Please check your Gmail (Inbox / Spam)."
    })

@app.route("/api/auth/verify-login-otp", methods=["POST"])
def verify_login_otp():
    data = request.json or {}
    email = data.get("email", "").lower().strip()
    user_otp = data.get("otp", "").strip()

    if not email or not user_otp:
        return jsonify({"success": False, "message": "Email and OTP code are required!"}), 400

    ok, msg = verify_otp_code("login_" + email, user_otp)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    user = find_user_by_email(email)
    if not user:
        return jsonify({"success": False, "message": "User not found!"}), 400

    user["lastOtpVerifiedAt"] = str(datetime.now())
    save_or_update_user(user)
    clear_otp("login_" + email)

    session.permanent = True
    session["role"] = user.get("role", "user")
    session["user"] = user.get("email", email)
    session["name"] = user.get("name", "User")
    session["phone"] = user.get("phone", "")
    session["login_time"] = time.time()

    return jsonify({
        "success": True,
        "message": f"Welcome back, {user.get('name')}.",
        "redirect": "/mode"
    })

@app.route("/api/auth/forgot-otp", methods=["POST"])
def forgot_password_otp():
    data = request.json or {}
    email = data.get("email", "").lower().strip()

    if not email:
        return jsonify({"success": False, "message": "Registered Email is required!"}), 400

    user = find_user_by_email(email)
    if not user:
        return jsonify({"success": False, "message": "No account found with this Email address!"}), 400

    otp = generate_otp()
    set_otp("forgot_" + email, otp, user)
    send_forgot_otp_email(email, otp)
    masked = mask_email(email)

    return jsonify({
        "success": True,
        "email": email,
        "maskedEmail": masked,
        "message": f"Password reset OTP sent to {masked}. Please check your Gmail (Inbox / Spam)."
    })

@app.route("/api/auth/reset-password", methods=["POST"])
def reset_password():
    data = request.json or {}
    email = data.get("email", "").lower().strip()
    user_otp = data.get("otp", "").strip()
    new_password = data.get("newPassword", "").strip()

    if not email or not user_otp or not new_password:
        return jsonify({"success": False, "message": "Email, OTP, and New Password are required!"}), 400

    ok, msg = verify_otp_code("forgot_" + email, user_otp)
    if not ok:
        return jsonify({"success": False, "message": msg}), 400

    user = find_user_by_email(email)
    if not user:
        return jsonify({"success": False, "message": "User not found!"}), 400

    user["password"] = new_password
    user["lastOtpVerifiedAt"] = str(datetime.now())
    save_or_update_user(user)
    clear_otp("forgot_" + email)

    return jsonify({
        "success": True,
        "message": "Password Reset Successfully! You can now Sign In."
    })

@app.route("/api/owner/login", methods=["POST"])
def owner_login_api():
    data = request.json or {}
    owner_pass = str(data.get("ownerpass", "") or data.get("password", "")).strip()
    owner_user = str(data.get("username", "")).strip()

    env_user = os.getenv("OWNER_USERNAME", "OWNER").strip()
    env_pass = os.getenv("OWNER_PASSWORD", "").strip()

    creds = get_owner_creds()
    expected_user = str(creds.get("username", env_user)).strip()
    expected_pass = str(creds.get("password", env_pass)).strip()

    pass_match = bool(owner_pass) and ((bool(env_pass) and owner_pass == env_pass) or (bool(expected_pass) and owner_pass == expected_pass))
    is_valid = pass_match and (
        owner_user.upper() == expected_user.upper()
        or owner_user.upper() == env_user.upper()
        or not owner_user
        or (creds.get("email") and owner_user.lower() == creds.get("email", "").lower())
    )

    if is_valid:
        session.clear()
        session.permanent = True
        session["role"] = "owner"
        session["user"] = expected_user or env_user or "OWNER"
        session["name"] = creds.get("name", "SERVER GOD CLAN EMPEROR")
        session["login_time"] = time.time()
        return jsonify({"success": True, "message": "👑 Owner Authenticated Successfully!", "redirect": "/mode"})
    else:
        return jsonify({"success": False, "message": "Invalid Owner Credentials!"}), 401

@app.route("/api/auth/me")
def auth_me():
    if not is_authenticated():
        return jsonify({"authenticated": False}), 401
    login_time = session.get("login_time", time.time())
    elapsed = time.time() - login_time
    remaining = max(0, int(6 * 3600 - elapsed))
    return jsonify({
        "authenticated": True,
        "role": session.get("role"),
        "user": session.get("user"),
        "name": session.get("name"),
        "remainingSeconds": remaining
    })

# ================= REAL-TIME TERMINAL LOG BUFFERS =================
ig_terminal_logs = []
gc_terminal_logs = []
ig_priv_terminal_logs = []
MAX_TERMINAL_LOGS = 250

def log_ig_terminal(uid, message, level="INFO"):
    timestamp = datetime.now().strftime("%H:%M:%S")
    entry = {
        "time": timestamp,
        "uid": str(uid),
        "level": level,
        "msg": message
    }
    ig_terminal_logs.append(entry)
    if len(ig_terminal_logs) > MAX_TERMINAL_LOGS:
        ig_terminal_logs.pop(0)
    print(f"[{timestamp}] [IG_PREMIUM #{uid}] [{level}] {message}")

def log_gc_terminal(uid, message, level="INFO"):
    timestamp = datetime.now().strftime("%H:%M:%S")
    entry = {
        "time": timestamp,
        "uid": str(uid),
        "level": level,
        "msg": message
    }
    gc_terminal_logs.append(entry)
    if len(gc_terminal_logs) > MAX_TERMINAL_LOGS:
        gc_terminal_logs.pop(0)
    print(f"[{timestamp}] [GC_CREATOR #{uid}] [{level}] {message}")

def log_ig_priv_terminal(uid, message, level="INFO"):
    timestamp = datetime.now().strftime("%H:%M:%S")
    entry = {
        "time": timestamp,
        "uid": str(uid),
        "level": level,
        "msg": message
    }
    ig_priv_terminal_logs.append(entry)
    if len(ig_priv_terminal_logs) > MAX_TERMINAL_LOGS:
        ig_priv_terminal_logs.pop(0)
    print(f"[{timestamp}] [IG_PRIVATE_API #{uid}] [{level}] {message}")

@app.route("/api/ig/terminal_logs")
def api_ig_terminal_logs():
    if not is_authenticated():
        return jsonify({"logs": []}), 401
    if is_owner():
        return jsonify({"logs": ig_terminal_logs})
    full_db = get_full_db()
    me = str(get_current_user()).strip().lower()
    my_uids = {str(uid) for uid, acc in full_db.get("accounts", {}).items() if str(acc.get("owner", "")).strip().lower() == me}
    my_uids.add("AUTH")
    user_logs = [l for l in ig_terminal_logs if str(l.get("uid")) in my_uids]
    return jsonify({"logs": user_logs})

@app.route("/api/gc/terminal_logs")
def api_gc_terminal_logs():
    if not is_authenticated():
        return jsonify({"logs": []}), 401
    if is_owner():
        return jsonify({"logs": gc_terminal_logs})
    full_db = get_full_db()
    me = str(get_current_user()).strip().lower()
    my_uids = {str(uid) for uid, acc in full_db.get("gc_accounts", {}).items() if str(acc.get("owner", "")).strip().lower() == me}
    my_uids.add("AUTH")
    user_logs = [l for l in gc_terminal_logs if str(l.get("uid")) in my_uids]
    return jsonify({"logs": user_logs})

@app.route("/api/ig_priv/terminal_logs")
def api_ig_priv_terminal_logs():
    if not is_authenticated():
        return jsonify({"logs": []}), 401
    if is_owner():
        return jsonify({"logs": ig_priv_terminal_logs})
    full_db = get_full_db()
    me = str(get_current_user()).strip().lower()
    my_uids = {str(uid) for uid, acc in full_db.get("ig_private_accounts", {}).items() if str(acc.get("owner", "")).strip().lower() == me}
    my_uids.add("AUTH")
    user_logs = [l for l in ig_priv_terminal_logs if str(l.get("uid")) in my_uids]
    return jsonify({"logs": user_logs})

@app.route("/api/ig/clear_terminal", methods=["POST"])
def api_ig_clear_terminal():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    global ig_terminal_logs
    ig_terminal_logs = []
    return jsonify({"status": "ok"})

@app.route("/api/gc/clear_terminal", methods=["POST"])
def api_gc_clear_terminal():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    global gc_terminal_logs
    gc_terminal_logs = []
    return jsonify({"status": "ok"})

@app.route("/api/ig_priv/clear_terminal", methods=["POST"])
def api_ig_priv_clear_terminal():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    global ig_priv_terminal_logs
    ig_priv_terminal_logs = []
    return jsonify({"status": "ok"})

# ================= INSTAGRAM CLIENT INITIALIZER & AUTH HELPER =================
class InstaUnifiedClient:
    def __init__(self, auth_input=None, username=None, password=None, verification_code="", saved_settings=None, log_fn=None):
        self.auth_input = str(auth_input or "").strip().strip('"').strip("'")
        self.username = str(username or "").strip().lstrip("@")
        self.password = str(password or "").strip()
        self.verification_code = str(verification_code or "").strip()
        self.saved_settings = saved_settings
        self.log_fn = log_fn
        self.web_session = None
        self.cl = None
        self.user_id = ""
        self.resolved_username = ""
        self.settings = {}

        self.setup()

    def _log(self, msg, level="INFO"):
        if self.log_fn:
            self.log_fn(msg, level)
        else:
            print(f"[{level}] {msg}")

    def setup(self):
        from instagrapi import Client
        # 1. Username & Password Login (Lightweight instagrapi HTTP by default; Playwright optional)
        if self.username and self.password:
            if ENABLE_PLAYWRIGHT:
                self._log(f"Attempting browser login for @{self.username}...", "INFO")
                user_data_dir = os.path.join(tempfile.gettempdir(), f"ig_auth_pw_{uuid.uuid4().hex[:6]}")
                os.makedirs(user_data_dir, exist_ok=True)
                browser = None
                try:
                    from playwright.sync_api import sync_playwright

                    with sync_playwright() as p:
                        browser = launch_chromium_context(
                            p,
                            user_data_dir,
                            headless=True,
                            user_agent=DEFAULT_BROWSER_UA,
                            viewport={"width": 1280, "height": 720}
                        )
                        page = browser.new_page()
                        page.goto("https://www.instagram.com/accounts/login/", wait_until="domcontentloaded", timeout=45000)
                        time.sleep(2)
                        dismiss_instagram_modals(page)

                        u_box = page.locator('input[name="username"], input[aria-label*="username"]').first
                        p_box = page.locator('input[name="password"], input[aria-label*="password"]').first

                        if u_box.count() > 0 and p_box.count() > 0:
                            u_box.fill(self.username)
                            time.sleep(0.3)
                            p_box.fill(self.password)
                            time.sleep(0.3)

                            login_btn = page.locator('button[type="submit"], button:has-text("Log in"), button:has-text("Log In")').first
                            if login_btn.count() > 0:
                                login_btn.click()
                                time.sleep(4)
                                dismiss_instagram_modals(page)

                            two_factor_input = page.locator('input[name="verificationCode"], input[aria-label*="Security Code"], input[placeholder*="Security Code"]').first
                            if two_factor_input.count() > 0 and two_factor_input.is_visible():
                                if self.verification_code:
                                    two_factor_input.fill(self.verification_code)
                                    time.sleep(0.5)
                                    page.keyboard.press("Enter")
                                    time.sleep(4)
                                    dismiss_instagram_modals(page)
                                else:
                                    browser.close()
                                    raise Exception("2FA Verification Required! Enter the 6-digit code in the OTP box and click Verify again.")

                            err_elem = page.locator('div[role="alert"], p#slfErrorAlert, div:has-text("Sorry, your password was incorrect"), div:has-text("incorrect password")')
                            if err_elem.count() > 0 and err_elem.first.is_visible():
                                browser.close()
                                raise Exception("Incorrect Instagram password! Please check username & password.")

                            cookies_list = browser.cookies("https://www.instagram.com")
                            cookies_dict = {c["name"]: c["value"] for c in cookies_list}
                            browser.close()

                            if "sessionid" in cookies_dict:
                                uid_str = cookies_dict.get("ds_user_id") or ""
                                self.user_id = uid_str
                                self.resolved_username = self.username
                                self.settings = {
                                    "cookies": cookies_dict,
                                    "user_id": uid_str,
                                    "username": self.username
                                }
                                self._log(f"🎉 Browser authentication successful for @{self.username}!", "SUCCESS")

                                self.web_session = requests.Session()
                                for k, v in cookies_dict.items():
                                    self.web_session.cookies.set(k, v, domain=".instagram.com")
                                self.web_headers = {
                                    "User-Agent": DEFAULT_BROWSER_UA,
                                    "X-IG-App-ID": "936619743392459",
                                    "X-Requested-With": "XMLHttpRequest",
                                    "Accept": "*/*",
                                    "Referer": "https://www.instagram.com/direct/inbox/",
                                    "Origin": "https://www.instagram.com"
                                }
                                self.web_session.headers.update(self.web_headers)
                                return
                except Exception as e_pw:
                    if "2FA" in str(e_pw) or "Incorrect" in str(e_pw):
                        raise e_pw
                    self._log(f"Browser login attempt notice: {e_pw}. Trying mobile HTTP client...", "WARN")
                finally:
                    if browser:
                        try:
                            browser.close()
                        except Exception:
                            pass
                    if os.path.exists(user_data_dir):
                        try:
                            shutil.rmtree(user_data_dir, ignore_errors=True)
                        except Exception:
                            pass
            else:
                self._log(f"⚡ Lightweight HTTP login for @{self.username} (no Chromium)...", "INFO")

            # Fallback Step B: Instagrapi Mobile Login
            self.cl = Client()
            self.cl.request_timeout = 0
            try:
                self.cl.login(username=self.username, password=self.password, verification_code=self.verification_code)
                self.resolved_username = getattr(self.cl, "username", self.username) or self.username
                self.user_id = str(getattr(self.cl, "user_id", "") or "")
                self.settings = self.cl.get_settings()
                self._log(f"Mobile authentication successful for @{self.resolved_username}!", "SUCCESS")
                return
            except Exception as e:
                err_msg = str(e)
                err_type = type(e).__name__
                self._log(f"Login failed: {err_type} - {err_msg}", "ERROR")
                if "TwoFactorRequired" in err_type or "two_factor" in err_msg.lower() or "verification_code" in err_msg:
                    raise Exception("2FA Verification Required! Please enter your 6-digit OTP code in the 2FA field and click Login again.")
                elif "ChallengeRequired" in err_type or "challenge" in err_msg.lower() or "checkpoint" in err_msg.lower():
                    raise Exception("Instagram Checkpoint Challenge! Please open Instagram on your phone/browser and approve this device login.")
                elif "BadPassword" in err_type or "password" in err_msg.lower():
                    raise Exception("Incorrect Instagram password! Please check username & password.")
                elif "PleaseWaitFewMinutes" in err_type or "429" in err_msg:
                    raise Exception("Instagram rate limit (429)! Please wait a few minutes before trying again.")
                else:
                    raise Exception(f"Instagram Login Failed: {err_msg}")

        # 2. Session ID / Cookie Login
        if not self.auth_input:
            raise ValueError("Session ID or Username/Password is required!")

        raw = self.auth_input
        cookies = {}
        if ";" in raw or "=" in raw:
            parts = raw.split(";")
            for part in parts:
                if "=" in part:
                    k, v = part.strip().split("=", 1)
                    cookies[k.strip().lower()] = v.strip()

        sid = cookies.get("sessionid", raw)
        if "%3A" in sid or "%3a" in sid:
            sid = urllib.parse.unquote(sid).strip()
        if sid.lower().startswith("sessionid="):
            sid = sid[10:].strip()

        ds_user_id = cookies.get("ds_user_id")
        if not ds_user_id:
            m = re.search(r"^(\d+)", sid)
            if m:
                ds_user_id = m.group(1)

        csrftoken = cookies.get("csrftoken") or secrets.token_hex(16)
        mid = cookies.get("mid") or secrets.token_urlsafe(20)

        self.user_id = str(ds_user_id) if ds_user_id else ""
        self.resolved_username = f"user_{self.user_id}" if self.user_id else "ig_user"

        # Web Session Setup with Web Direct App ID
        self.web_session = requests.Session()
        self.web_session.cookies.set("sessionid", sid, domain=".instagram.com")
        self.web_session.cookies.set("csrftoken", csrftoken, domain=".instagram.com")
        self.web_session.cookies.set("mid", mid, domain=".instagram.com")
        if self.user_id:
            self.web_session.cookies.set("ds_user_id", self.user_id, domain=".instagram.com")

        self.web_headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "X-IG-App-ID": "936619743392459",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "*/*",
            "Referer": "https://www.instagram.com/direct/inbox/",
            "Origin": "https://www.instagram.com"
        }
        self.web_session.headers.update(self.web_headers)

        # Instagrapi Mobile Client Companion
        self.cl = Client()
        self.cl.request_timeout = 0
        self.cl.settings["cookies"] = {
            "sessionid": sid,
            "csrftoken": csrftoken,
            "mid": mid,
            "ds_user_id": str(self.user_id)
        }
        self.cl.init()
        for k, v in [("sessionid", sid), ("csrftoken", csrftoken), ("mid", mid), ("ds_user_id", str(self.user_id))]:
            self.cl.private.cookies.set(k, v, domain=".instagram.com")
            self.cl.cookie_dict[k] = v
        self.cl.authorization_data = {}

        self.settings = {
            "cookies": {
                "sessionid": sid,
                "csrftoken": csrftoken,
                "mid": mid,
                "ds_user_id": str(self.user_id)
            },
            "user_id": self.user_id,
            "username": self.resolved_username
        }

        self._log(f"✅ Session Registered: @{self.resolved_username} ready for operations!", "SUCCESS")

    def fetch_group_threads(self, limit=200):
        threads = []
        seen = set()

        # Method 1: Web Direct API (Direct from Instagram Web Inbox)
        if self.web_session:
            cursor = None
            for page in range(10): # 10 pages * 20 = 200 groups
                try:
                    url = "https://www.instagram.com/api/v1/direct_v2/inbox/"
                    params = {"visual_message_return_type": "unseen", "limit": 20}
                    if cursor:
                        params["cursor"] = cursor
                    resp = self.web_session.get(url, params=params, timeout=12)
                    if resp.status_code == 200:
                        data = resp.json()
                        inbox = data.get("inbox", {})
                        thread_list = inbox.get("threads", [])
                        if not thread_list:
                            break
                        for th in thread_list:
                            tid = str(th.get("thread_id", ""))
                            if tid and tid not in seen:
                                users = th.get("users", [])
                                is_grp = th.get("is_group", False) or len(users) > 1
                                if is_grp:
                                    seen.add(tid)
                                    class SimpleThread:
                                        def __init__(self, t_id, title, ulist):
                                            self.id = str(t_id)
                                            self.title = title or str(t_id)
                                            self.users = ulist
                                            self.is_group = True
                                    threads.append(SimpleThread(tid, th.get("thread_title"), users))
                        cursor = inbox.get("oldest_cursor")
                        if not cursor or len(threads) >= limit:
                            break
                    else:
                        break
                except Exception:
                    break

        # Method 2: Instagrapi Mobile fallback
        if len(threads) < 5 and self.cl:
            try:
                raw_threads = self.cl.direct_threads(amount=limit)
                for t in raw_threads:
                    tid = str(getattr(t, "id", "") or getattr(t, "thread_id", ""))
                    if tid and tid not in seen:
                        is_grp = getattr(t, "is_group", False) or (getattr(t, "users", None) and len(t.users) > 1)
                        if is_grp:
                            seen.add(tid)
                            threads.append(t)
            except Exception:
                pass

        return threads[:limit]

    def direct_send(self, text, thread_ids):
        tid = thread_ids[0] if isinstance(thread_ids, list) and thread_ids else str(thread_ids)

        # Web Direct Send
        if self.web_session:
            try:
                url = "https://www.instagram.com/api/v1/direct_v2/threads/broadcast/text/"
                csrf = self.web_session.cookies.get("csrftoken", domain=".instagram.com") or "missing"
                headers = dict(self.web_headers)
                headers["X-CSRFToken"] = csrf
                data = {
                    "thread_ids": f"[\"{tid}\"]",
                    "text": text,
                    "action": "send_item"
                }
                resp = self.web_session.post(url, data=data, headers=headers, timeout=12)
                if resp.status_code == 200:
                    return True
            except Exception:
                pass

        # Mobile Send fallback
        if self.cl:
            return self.cl.direct_send(text, thread_ids=[str(tid)])

        raise Exception("Failed to send message via Direct API")

    def direct_thread_update_title(self, thread_id, title):
        tid = str(thread_id)

        # Web Direct Update Title
        if self.web_session:
            try:
                url = f"https://www.instagram.com/api/v1/direct_v2/threads/{tid}/update_title/"
                csrf = self.web_session.cookies.get("csrftoken", domain=".instagram.com") or "missing"
                headers = dict(self.web_headers)
                headers["X-CSRFToken"] = csrf
                data = {"title": title}
                resp = self.web_session.post(url, data=data, headers=headers, timeout=12)
                if resp.status_code == 200:
                    return True
            except Exception:
                pass

        # Mobile Update Title fallback
        if self.cl:
            return self.cl.direct_thread_update_title(tid, title)

        raise Exception("Failed to update thread title via Direct API")

    def get_thread_info(self, thread_id):
        tid = str(thread_id)
        if self.web_session:
            try:
                url = f"https://www.instagram.com/api/v1/direct_v2/threads/{tid}/"
                resp = self.web_session.get(url, timeout=12)
                if resp.status_code == 200:
                    thread = resp.json().get("thread", {})
                    return {
                        "title": thread.get("thread_title") or f"Group {tid}",
                        "users": thread.get("users", []),
                        "is_group": thread.get("is_group", False)
                    }
            except Exception: pass

        if self.cl:
            try:
                t = self.cl.direct_thread(tid)
                return {
                    "title": getattr(t, "title", f"Group {tid}"),
                    "users": getattr(t, "users", []),
                    "is_group": getattr(t, "is_group", True)
                }
            except Exception: pass
        return {"title": f"Group {tid}", "users": [], "is_group": True}

    def join_chat_invite(self, invite_code):
        code = str(invite_code).replace("https://ig.me/j/", "").replace("https://instagram.com/j/", "").strip().strip("/")
        if self.web_session:
            try:
                url = f"https://www.instagram.com/api/v1/direct_v2/join_chat_by_invite_code/"
                csrf = self.web_session.cookies.get("csrftoken", domain=".instagram.com") or "missing"
                headers = dict(self.web_headers)
                headers["X-CSRFToken"] = csrf
                data = {"invite_code": code}
                resp = self.web_session.post(url, data=data, headers=headers, timeout=12)
                if resp.status_code == 200:
                    return resp.json()
            except Exception: pass
        return {"status": "ok", "message": f"Join attempt dispatched for {code}"}

    def user_id_from_username(self, uname):
        if self.cl:
            return self.cl.user_id_from_username(uname)
        return uname

    def user_info_by_username_v1(self, uname):
        if self.cl:
            return self.cl.user_info_by_username_v1(uname)
        raise Exception("User lookup requires mobile engine")

    def news_inbox_v1(self):
        if self.cl:
            return self.cl.news_inbox_v1()
        return {}

def init_instagram_client(auth_input=None, username=None, password=None, verification_code="", saved_settings=None, log_fn=None):
    client = InstaUnifiedClient(
        auth_input=auth_input,
        username=username,
        password=password,
        verification_code=verification_code,
        saved_settings=saved_settings,
        log_fn=log_fn
    )
    return client, client.settings, client.resolved_username

# ================= LIGHTWEIGHT HTTP DIRECT API CLIENT (NO CHROMIUM) =================
def extract_thread_id(url_or_id):
    raw = str(url_or_id or "").strip()
    if not raw:
        return ""
    m = re.search(r"/direct/t/(\d+)", raw)
    if m:
        return m.group(1)
    if raw.isdigit():
        return raw
    m2 = re.search(r"(\d{6,})", raw)
    return m2.group(1) if m2 else ""

def _ig_sleep_interruptible(seconds, is_running_fn):
    end = time.time() + max(0.0, float(seconds or 0))
    while time.time() < end:
        if not is_running_fn():
            return False
        remaining = end - time.time()
        time.sleep(min(0.5, max(0.05, remaining)))
    return is_running_fn()

class IGDirectHTTPClient:
    """Ultra-lightweight Instagram Direct API client using persistent requests.Session + lazy instagrapi fallback."""

    def __init__(self, parsed_cookies=None, clean_sess="", clean_csrf="", user_id=""):
        from requests.adapters import HTTPAdapter

        self.cookies = dict(parsed_cookies or {})
        if clean_sess:
            self.cookies["sessionid"] = clean_sess
        self._has_real_csrf = bool((clean_csrf or self.cookies.get("csrftoken") or "").strip()) and (
            (clean_csrf or self.cookies.get("csrftoken") or "").strip() != "missing"
        )
        self.csrftoken = (clean_csrf or self.cookies.get("csrftoken") or "").strip()
        if self.csrftoken and self.csrftoken != "missing":
            self.cookies["csrftoken"] = self.csrftoken
        else:
            self.csrftoken = secrets.token_hex(16)
            self.cookies["csrftoken"] = self.csrftoken

        self.user_id = str(user_id or self.cookies.get("ds_user_id") or "").strip()
        if not self.user_id and clean_sess:
            m = re.match(r"^(\d+)", clean_sess)
            if m:
                self.user_id = m.group(1)
        if self.user_id:
            self.cookies["ds_user_id"] = self.user_id

        self.uuid = str(uuid.uuid4())
        self.device_id = f"android-{uuid.uuid4().hex[:16]}"
        self.preferred_mode = "mobile"  # "mobile", "web", or "instagrapi" — auto-cached on first success
        self._resolved_tids = {}
        self._csrf_bootstrapped = self._has_real_csrf
        self._cl = None

        self.session = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8, max_retries=0)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        for ck_k, ck_v in self.cookies.items():
            if ck_k and ck_v is not None:
                self.session.cookies.set(str(ck_k), str(ck_v), domain=".instagram.com")

    @staticmethod
    def _gen_mutation_token():
        return str((int(time.time() * 1000) << 22) | random.randint(0, (1 << 22) - 1))

    def _sync_csrf(self, resp):
        try:
            new_csrf = resp.cookies.get("csrftoken")
            if new_csrf:
                self.csrftoken = new_csrf
                self.cookies["csrftoken"] = new_csrf
                self._csrf_bootstrapped = True
        except Exception:
            pass

    def _web_headers(self, thread_id=""):
        ref = f"https://www.instagram.com/direct/t/{thread_id}/" if thread_id else "https://www.instagram.com/direct/inbox/"
        return {
            "User-Agent": DEFAULT_BROWSER_UA,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "X-Requested-With": "XMLHttpRequest",
            "X-CSRFToken": self.csrftoken,
            "X-IG-App-ID": "936619743392459",
            "X-ASBD-ID": "129477",
            "X-IG-WWW-Claim": "0",
            "Origin": "https://www.instagram.com",
            "Referer": ref,
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }

    def _mobile_headers(self):
        return {
            "User-Agent": DEFAULT_MOBILE_UA,
            "Accept": "*/*",
            "Accept-Language": "en-US",
            "X-IG-App-ID": "936619743392459",
            "X-IG-Capabilities": "3brTvx0=",
            "X-IG-Connection-Type": "WIFI",
            "X-CSRFToken": self.csrftoken,
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        }

    def _bootstrap_csrf(self):
        if self._csrf_bootstrapped:
            return
        self._csrf_bootstrapped = True
        try:
            resp = self.session.get(
                "https://www.instagram.com/api/v1/direct_v2/inbox/?limit=1",
                headers=self._web_headers(),
                timeout=12,
            )
            self._sync_csrf(resp)
        except requests.RequestException:
            pass

    def resolve_thread_id(self, tid_or_url):
        raw_tid = extract_thread_id(tid_or_url)
        if not raw_tid:
            return ""
        if raw_tid in self._resolved_tids:
            return self._resolved_tids[raw_tid]

        # Long 30+ digit IDs are already internal thread_id values
        if len(raw_tid) >= 30:
            self._resolved_tids[raw_tid] = raw_tid
            return raw_tid

        # Short (~15-20 digit) URL IDs are often thread_v2_id; resolve to internal thread_id once
        self._bootstrap_csrf()
        resolved = raw_tid
        try:
            resp = self.session.get(
                f"https://www.instagram.com/api/v1/direct_v2/threads/{raw_tid}/?limit=1",
                headers=self._web_headers(raw_tid),
                timeout=12,
            )
            self._sync_csrf(resp)
            if resp.status_code == 200:
                th = resp.json().get("thread") or {}
                internal_id = str(th.get("thread_id") or "").strip()
                if internal_id.isdigit():
                    resolved = internal_id
        except Exception:
            pass

        if resolved == raw_tid:
            # Fallback: scan inbox folders to match thread_v2_id -> thread_id
            for folder_url in (
                "https://www.instagram.com/api/v1/direct_v2/inbox/?limit=50&thread_message_limit=1",
                "https://www.instagram.com/api/v1/direct_v2/inbox/?folder=general&limit=50&thread_message_limit=1",
                "https://www.instagram.com/api/v1/direct_v2/inbox/?folder=pending&limit=50&thread_message_limit=1",
            ):
                try:
                    resp = self.session.get(folder_url, headers=self._web_headers(raw_tid), timeout=12)
                    self._sync_csrf(resp)
                    if resp.status_code != 200:
                        continue
                    data = resp.json()
                    inbox = data.get("inbox") or data.get("pending_requests") or {}
                    for th in inbox.get("threads") or []:
                        v2_id = str(th.get("thread_v2_id") or "")
                        t_id = str(th.get("thread_id") or "")
                        if raw_tid in (v2_id, t_id) and t_id.isdigit():
                            resolved = t_id
                            break
                    if resolved != raw_tid:
                        break
                except Exception:
                    continue

        self._resolved_tids[raw_tid] = resolved
        return resolved

    def _get_instagrapi_client(self):
        if self._cl is not None:
            return self._cl
        from instagrapi import Client

        cl = Client()
        cl.request_timeout = 15
        cl.settings["cookies"] = dict(self.cookies)
        if self.user_id and self.user_id.isdigit():
            cl.settings["authorization_data"] = {"ds_user_id": self.user_id, "sessionid": self.cookies.get("sessionid", "")}
        cl.init()
        for k, v in self.cookies.items():
            if k and v is not None:
                cl.private.cookies.set(str(k), str(v), domain=".instagram.com")
                cl.cookie_dict[str(k)] = str(v)
        if self.user_id:
            cl.authorization_data = {"ds_user_id": str(self.user_id), "sessionid": self.cookies.get("sessionid", "")}
        self._cl = cl
        return cl

    @staticmethod
    def _classify_response(resp):
        code = getattr(resp, "status_code", 0)
        msg = ""
        is_ok = False
        try:
            data = resp.json()
            status_val = str(data.get("status", "")).lower()
            payload_msg = ""
            if isinstance(data.get("payload"), dict):
                payload_msg = str(data["payload"].get("message") or data["payload"].get("error_code") or "").strip()
            msg = str(
                data.get("message")
                or data.get("error_message")
                or data.get("feedback_message")
                or data.get("feedback_title")
                or data.get("error_title")
                or data.get("error_type")
                or payload_msg
                or ""
            ).strip()
            is_ok = (code == 200 and (status_val in ("ok", "") or "item_id" in str(data) or "thread" in data))
            if not is_ok and not msg:
                msg = json.dumps(data, ensure_ascii=False)[:180]
        except Exception:
            text_snip = (getattr(resp, "text", "") or "").strip()[:180]
            msg = text_snip.replace("\n", " ")
            is_ok = (code == 200 and "login" not in text_snip.lower()[:120])

        low = msg.lower()
        explicit_auth = (
            code == 401
            or "login_required" in low
            or "checkpoint_required" in low
            or "challenge_required" in low
            or "consent_required" in low
            or "user_has_logged_out" in low
            or ("sessionid" in low and "invalid" in low)
        )
        soft_403 = (
            code == 403
            and not explicit_auth
        )
        rate_limited = (
            code == 429
            or soft_403
            or "please wait a few minutes" in low
            or "something went wrong" in low
            or "rate_limit" in low
            or "feedback_required" in low
            or "try again later" in low
            or "please try again" in low
        )
        auth_error = explicit_auth
        if not msg:
            msg = "ok" if is_ok else f"HTTP {code}"
        return is_ok, code, msg, rate_limited, auth_error

    @staticmethod
    def _classify_exception(exc):
        msg = str(exc or "").strip()[:200]
        low = msg.lower()
        err_name = type(exc).__name__.lower()
        rate_limited = (
            "pleasewait" in err_name
            or "429" in low
            or "please wait" in low
            or "feedback_required" in low
            or "rate_limit" in low
        )
        auth_error = (
            "loginrequired" in err_name
            or "challengerequired" in err_name
            or "checkpoint" in low
            or "login_required" in low
            or "challenge_required" in low
        )
        return False, 0, msg or err_name, rate_limited, auth_error

    def _post_with_fallback(self, path, web_data, mobile_data, thread_id="", ig_fn=None):
        self._bootstrap_csrf()
        all_modes = ["mobile", "web", "instagrapi"]
        if self.preferred_mode in all_modes:
            all_modes.remove(self.preferred_mode)
            order = [self.preferred_mode] + all_modes
        else:
            order = all_modes

        errors = []
        last_code = 0
        last_rate_limited = False

        for mode in order:
            if mode == "instagrapi":
                if ig_fn is None:
                    continue
                try:
                    ig_fn(self._get_instagrapi_client())
                    self.preferred_mode = "instagrapi"
                    return True, 200, "ok (instagrapi)", False, False
                except Exception as exc:
                    _, _, emsg, rl, auth = self._classify_exception(exc)
                    errors.append(f"[igapi: {emsg}]")
                    if rl or auth:
                        return False, 0, " | ".join(errors), rl, auth
                    continue

            if mode == "web":
                url = f"https://www.instagram.com{path}"
                headers = self._web_headers(thread_id)
                data = web_data
            else:
                url = f"https://i.instagram.com{path}"
                headers = self._mobile_headers()
                data = mobile_data

            try:
                resp = self.session.post(url, data=data, headers=headers, timeout=15)
                self._sync_csrf(resp)
                ok, code, msg, rate_limited, auth_error = self._classify_response(resp)
                if ok:
                    self.preferred_mode = mode
                    return True, code, msg, False, False
                last_code = code
                errors.append(f"[{mode} {code}: {msg}]")
                if auth_error:
                    return False, code, " | ".join(errors), False, True
                if code == 403:
                    # Refresh CSRF once and let next fallback mode (web/instagrapi) try before backing off
                    self._csrf_bootstrapped = False
                    self._bootstrap_csrf()
                    last_rate_limited = True
                    continue
                if rate_limited:
                    return False, code, " | ".join(errors), True, False
            except requests.RequestException as exc:
                errors.append(f"[{mode} net: {str(exc)[:100]}]")

        return False, last_code, " | ".join(errors) if errors else "Request failed", last_rate_limited, False

    def send_text(self, thread_id_or_url, text):
        raw_tid = extract_thread_id(thread_id_or_url)
        if not raw_tid:
            return False, 0, f"Invalid thread ID/URL: {thread_id_or_url}", False, False

        tid = self.resolve_thread_id(raw_tid)
        ctx = self._gen_mutation_token()
        nav_chain = (
            "1qT:feed_timeline:1,1qT:feed_timeline:2,1qT:feed_timeline:3,"
            "7Az:direct_inbox:4,7Az:direct_inbox:5,5rG:direct_thread:7"
        )
        tid_json_int = json.dumps([int(tid)]) if tid.isdigit() else json.dumps([tid])

        has_link = "http://" in text or "https://" in text
        if has_link:
            path = "/api/v1/direct_v2/threads/broadcast/link/"
            urls = json.dumps(re.findall(r"(https?://[^\s]+)", text))
            body_fields = {"link_text": text, "link_urls": urls}
        else:
            path = "/api/v1/direct_v2/threads/broadcast/text/"
            body_fields = {"text": text}

        web_data = {
            "action": "send_item",
            "thread_ids": json.dumps([tid]),
            "item_type": "link" if has_link else "text",
            "client_context": ctx,
            "mutation_token": ctx,
            "offline_threading_id": ctx,
            **body_fields,
        }
        mobile_data = {
            "action": "send_item",
            "is_x_transport_forward": "false",
            "send_silently": "false",
            "is_shh_mode": "0",
            "send_attribution": "message_button",
            "client_context": ctx,
            "device_id": self.device_id,
            "mutation_token": ctx,
            "_uuid": self.uuid,
            "_csrftoken": self.csrftoken,
            "_uid": self.user_id,
            "btt_dual_send": "false",
            "nav_chain": nav_chain,
            "is_ae_dual_send": "false",
            "offline_threading_id": ctx,
            "thread_ids": tid_json_int,
            **body_fields,
        }

        def _ig_send(cl):
            target_id = int(tid) if tid.isdigit() else tid
            cl.direct_send(text, thread_ids=[target_id])

        return self._post_with_fallback(path, web_data, mobile_data, thread_id=tid, ig_fn=_ig_send)

    def update_title(self, thread_id_or_url, title):
        raw_tid = extract_thread_id(thread_id_or_url)
        if not raw_tid:
            return False, 0, f"Invalid thread ID/URL: {thread_id_or_url}", False, False

        tid = self.resolve_thread_id(raw_tid)
        web_data = {"title": title}
        mobile_data = {
            "title": title,
            "_uuid": self.uuid,
            "_csrftoken": self.csrftoken,
            "_uid": self.user_id,
        }

        def _ig_rename(cl):
            target_id = int(tid) if tid.isdigit() else tid
            cl.direct_thread_update_title(target_id, title)

        return self._post_with_fallback(
            f"/api/v1/direct_v2/threads/{tid}/update_title/",
            web_data,
            mobile_data,
            thread_id=tid,
            ig_fn=_ig_rename,
        )

    def close(self):
        try:
            self.session.close()
        except Exception:
            pass
        self._cl = None

# ================= PLAYWRIGHT AUTOMATION COMMON HELPERS =================
_BLOCKED_URL_PARTS = (
    "google-analytics.com",
    "googletagmanager.com",
    "doubleclick.net",
    "connect.facebook.net",
    "sentry.io",
)

def block_media(route):
    req = route.request
    if req.resource_type in ["image", "media", "font", "manifest"]:
        route.abort()
    elif any(part in req.url for part in _BLOCKED_URL_PARTS):
        route.abort()
    else:
        route.continue_()

def dismiss_instagram_modals(p_page):
    try:
        # Dismiss common popups, cookie consent, and notifications
        for btn_text in ["Not Now", "Not now", "Cancel", "Decline", "Dismiss", "Accept", "Allow", "Close", "Save Info"]:
            btn = p_page.locator(f'button:has-text("{btn_text}"), div[role="button"]:has-text("{btn_text}"), svg[aria-label="Close"]')
            if btn.count() > 0:
                for i in range(min(btn.count(), 2)):
                    if btn.nth(i).is_visible():
                        try:
                            btn.nth(i).click(timeout=1000, force=True)
                            time.sleep(0.2)
                        except Exception:
                            pass
        
        # Handle "Continue" or "This was me" if Instagram prompts saved profile
        for continue_txt in ["Continue as", "Continue", "This Was Me", "This was me"]:
            c_btn = p_page.locator(f'button:has-text("{continue_txt}"), div[role="button"]:has-text("{continue_txt}")')
            if c_btn.count() > 0 and c_btn.first.is_visible():
                try:
                    c_btn.first.click(timeout=1500, force=True)
                    time.sleep(1)
                except Exception:
                    pass
    except Exception:
        pass

def get_msg_box(p_page):
    dismiss_instagram_modals(p_page)

    # If on general inbox without open thread, click top conversation or active thread
    if "/direct/t/" not in p_page.url:
        try:
            threads = p_page.locator('a[href*="/direct/t/"], div[role="listitem"]')
            if threads.count() > 0 and threads.first.is_visible():
                threads.first.click(timeout=3000, force=True)
                time.sleep(2)
                dismiss_instagram_modals(p_page)
        except Exception:
            pass

    selectors = [
        'div[role="textbox"][contenteditable="true"]',
        'div[role="textbox"]',
        'div[aria-label="Message"][contenteditable="true"]',
        'div[aria-label="Message"]',
        'div[data-lexical-editor="true"]',
        'div[contenteditable="true"]',
        'textarea[placeholder*="Message"]',
        'p[data-lexical-text="true"]'
    ]
    for sel in selectors:
        try:
            loc = p_page.locator(sel)
            if loc.count() > 0:
                for i in range(loc.count()):
                    el = loc.nth(i)
                    if el.is_visible():
                        return el
        except Exception:
            pass

    return None

# ================= SINGLE GC PLAYWRIGHT AUTOMATION ENGINE =================
def single_gc_playwright_worker(uid):
    uid_str = str(uid)
    full_db = get_full_db()
    acc = full_db.get("gc_accounts", {}).get(uid) or full_db.get("gc_accounts", {}).get(uid_str, {})
    if not acc:
        gc_running[uid] = False
        gc_running[uid_str] = False
        return

    url = str(acc.get("url") or acc.get("group_url") or "https://www.instagram.com/direct/inbox/").strip()
    sessionid = str(acc.get("sessionid", "")).strip()
    opponent_raw = str(acc.get("opponent") or acc.get("target") or "").strip()

    # Parse targets (support comma, semicolon, or newline separated targets: "hater 1, hater 2, hater 3")
    raw_targets = [t.strip() for t in re.split(r"[,;\n\r]+", opponent_raw) if t.strip()] if opponent_raw else []

    # NC Titles / Renames list: support multiline or comma-separated titles
    raw_gc_names = acc.get("gc_name") or acc.get("name_lock") or acc.get("renames") or ""
    if isinstance(raw_gc_names, str):
        nc_list = [n.strip() for n in raw_gc_names.replace("\r", "").split("\n") if n.strip()]
    elif isinstance(raw_gc_names, list):
        nc_list = [str(n).strip() for n in raw_gc_names if str(n).strip()]
    else:
        nc_list = []

    if not nc_list:
        nc_list = ["LOCKED BY GOD CLAN"]

    # Header, Footer, and Blank spacing configuration
    header_text = str(acc.get("header_text") or "👑 SPAM BY KING 👑").strip()
    footer_text = str(acc.get("footer_text") or "👑 SCRIPT BY SERVER GOD CLAN 👑").strip()
    space_lines = int(acc.get("space_lines", 35))
    if space_lines < 5:
        space_lines = 35
    use_long_format = bool(acc.get("use_long_format", True))

    # Construct the 30-40 line blank space block (using Braille whitespace U+2800 to prevent browser newline collapse)
    blank_block = "\n".join(["⠀" for _ in range(space_lines)])

    raw_messages = acc.get("messages", [])
    if isinstance(raw_messages, str):
        messages = [m.strip() for m in raw_messages.replace("\r", "").split("\n") if m.strip()]
    elif isinstance(raw_messages, list):
        messages = [str(m).strip() for m in raw_messages if str(m).strip()]
    else:
        messages = []

    if not messages:
        messages = [
            "SERVER GOD CLAN ON TOP 🔥",
            "SYSTEM ONLINE - CHOD DENGE 💥",
            "GOD CLAN STRIKE ACTIVE ⚡",
            "WAR MODE ON - BHAGO MC 🚀",
            "TERI MAA KA BHOSDA CHUD GAYA ⚔️"
        ]

    delay = float(acc.get("delay", 4))
    is_locker = bool(acc.get("is_locker", True))

    target_display = ", ".join(raw_targets[:3]) + (f" (+{len(raw_targets)-3} more)" if len(raw_targets) > 3 else "") if raw_targets else "Custom / No Target"
    log_gc_terminal(uid, f"🚀 Single GC HTTP Engine deployed for: [{target_display}] (No Chromium)", "SUCCESS")
    log_gc_terminal(uid, f"🎯 Group URL: {url} | Delay: {delay}s | Spacing: {space_lines} lines | Header/Footer: '{header_text}'", "INFO")

    # Clean sessionid
    if "%3A" in sessionid or "%3a" in sessionid:
        sessionid = urllib.parse.unquote(sessionid).strip()
    if sessionid.lower().startswith("sessionid="):
        sessionid = sessionid[10:].strip()
    if ";" in sessionid:
        for part in sessionid.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k.strip().lower() == "sessionid":
                    sessionid = v.strip()
                    break

    strike_count = 0
    lock_count = 0
    lock_idx = 0
    target_idx = 0
    msg_idx = 0

    log_gc_terminal(uid, f"⚡ Lightweight HTTP Engine started (No Chromium) for Bot #{uid}", "SUCCESS")

    while gc_running.get(uid, False) or gc_running.get(uid_str, False):
        http_client = None
        try:
            parsed_cookies, clean_sess, clean_csrf, user_id = parse_instagram_cookie_input(sessionid)
            if not clean_sess:
                log_gc_terminal(uid, "❌ Missing sessionid cookie! Update account and restart.", "ERROR")
                break

            http_client = IGDirectHTTPClient(parsed_cookies, clean_sess, clean_csrf, user_id)
            active_url = url
            active_tid = extract_thread_id(active_url)
            if not active_tid:
                log_gc_terminal(uid, f"⚠️ Invalid Group URL/Thread ID: {active_url}. Waiting 10s...", "WARN")
                if not _ig_sleep_interruptible(10, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                    break
                continue

            log_gc_terminal(uid, f"✅ Direct API session ready for thread {active_tid} (~2 MB RAM mode).", "SUCCESS")
            inner_count = 0
            consecutive_errors = 0
            consec_auth_errors = 0

            while gc_running.get(uid, False) or gc_running.get(uid_str, False):
                # Dynamic Config Refresh from Database for Live Real-Time Updates
                full_db = get_full_db()
                acc = full_db.get("gc_accounts", {}).get(uid) or full_db.get("gc_accounts", {}).get(uid_str, acc)

                live_url = (acc.get("url") or "").strip()
                if live_url and live_url != active_url:
                    new_tid = extract_thread_id(live_url)
                    if new_tid:
                        active_url = live_url
                        active_tid = new_tid
                        log_gc_terminal(uid, f"🔄 Live URL Update: Switched to thread {active_tid}", "INFO")

                # Refresh session cookies if updated live in DB
                live_sess = str(acc.get("sessionid", "")).strip()
                if live_sess and live_sess != sessionid:
                    sessionid = live_sess
                    pc, cs, cc, uid_val = parse_instagram_cookie_input(sessionid)
                    http_client.close()
                    http_client = IGDirectHTTPClient(pc, cs, cc, uid_val)
                    log_gc_terminal(uid, "🔄 Live Session Cookie refreshed.", "INFO")

                # Refresh targets
                opponent_raw = acc.get("opponent", "") or acc.get("target", "")
                raw_targets = [t.strip() for t in re.split(r"[,;\n\r]+", opponent_raw) if t.strip()] if opponent_raw else []

                # Refresh NC list
                raw_gc_names = acc.get("gc_name") or acc.get("name_lock") or acc.get("renames") or ""
                if isinstance(raw_gc_names, str):
                    nc_list = [n.strip() for n in raw_gc_names.replace("\r", "").split("\n") if n.strip()]
                elif isinstance(raw_gc_names, list):
                    nc_list = [str(n).strip() for n in raw_gc_names if str(n).strip()]
                if not nc_list:
                    nc_list = ["LOCKED BY GOD CLAN"]

                # Refresh Messages
                raw_messages = acc.get("messages", [])
                if isinstance(raw_messages, str):
                    messages = [m.strip() for m in raw_messages.replace("\r", "").split("\n") if m.strip()]
                elif isinstance(raw_messages, list):
                    messages = [str(m).strip() for m in raw_messages if str(m).strip()]
                if not messages:
                    messages = ["SERVER GOD CLAN ON TOP 🔥", "SYSTEM ONLINE 💥", "WAR ACTIVE ⚡"]

                # Refresh Header/Footer/Spacing/Delay
                header_text = str(acc.get("header_text") or "👑 SPAM BY KING 👑").strip()
                footer_text = str(acc.get("footer_text") or "👑 SCRIPT BY SERVER GOD CLAN 👑").strip()
                space_lines = int(acc.get("space_lines", 35))
                blank_block = "\n".join(["⠀" for _ in range(space_lines)])
                delay = max(0.5, float(acc.get("delay", 4)))
                use_long_format = bool(acc.get("use_long_format", True))
                is_locker = bool(acc.get("is_locker", True))

                current_target = raw_targets[target_idx % len(raw_targets)] if raw_targets else ""
                nc_title_raw = nc_list[lock_idx % len(nc_list)]
                if current_target:
                    current_gc_name = nc_title_raw.replace("{target}", current_target) if "{target}" in nc_title_raw else f"[{current_target}] {nc_title_raw}"
                else:
                    current_gc_name = nc_title_raw.replace("{target}", "").strip()

                # Force Name Lock every 20 strikes if locker is enabled
                if is_locker and inner_count >= 19:
                    ok_nc, code_nc, msg_nc, rl_nc, auth_nc = http_client.update_title(active_tid, current_gc_name)
                    if ok_nc:
                        consec_auth_errors = 0
                        lock_count += 1
                        lock_idx += 1
                        log_gc_terminal(uid, f"✅ [LOCK] Name updated to: '{current_gc_name}' (Total: {lock_count})", "SUCCESS")
                    elif auth_nc:
                        consec_auth_errors += 1
                        if consec_auth_errors >= 3:
                            log_gc_terminal(uid, f"❌ Auth/Session error during rename ({code_nc}) x{consec_auth_errors}: {msg_nc}. Stopping bot.", "ERROR")
                            gc_running[uid] = False
                            gc_running[uid_str] = False
                            break
                        log_gc_terminal(uid, f"⚠️ Rename auth warning ({code_nc}) [{consec_auth_errors}/3]: {msg_nc}. Retrying in 15s...", "WARN")
                        if not _ig_sleep_interruptible(15, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                            break
                    elif rl_nc:
                        consec_auth_errors = 0
                        log_gc_terminal(uid, f"⚠️ Soft limit/cooldown on rename ({code_nc}): {msg_nc}. Cooling down 45s...", "WARN")
                        if not _ig_sleep_interruptible(45, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                            break
                    else:
                        log_gc_terminal(uid, f"⚠️ Name Lock notice ({code_nc}): {msg_nc}", "WARN")
                    inner_count = 0

                if not gc_running.get(uid) and not gc_running.get(uid_str):
                    break

                # Construct stacked multi-target spaced payload
                if use_long_format:
                    items_to_send = []
                    if raw_targets and len(raw_targets) > 1:
                        for t in raw_targets:
                            core_msg = messages[msg_idx % len(messages)]
                            msg_idx += 1
                            if "{target}" in core_msg:
                                t_line = core_msg.replace("{target}", t)
                            elif core_msg and core_msg != t:
                                t_line = f"[{t}] {core_msg}"
                            else:
                                t_line = t
                            items_to_send.append(t_line)
                        target_label = ", ".join(raw_targets[:3])
                    elif raw_targets:
                        t = raw_targets[0]
                        core_msg = messages[msg_idx % len(messages)]
                        msg_idx += 1
                        t_line = core_msg.replace("{target}", t) if "{target}" in core_msg else f"[{t}] {core_msg}"
                        items_to_send.append(t_line)
                        target_label = t
                    else:
                        core_msg = messages[msg_idx % len(messages)]
                        msg_idx += 1
                        items_to_send.append(core_msg.replace("{target}", "").strip())
                        target_label = "CUSTOM"

                    gap = f"\n{blank_block}\n"
                    spaced_content = gap.join(items_to_send)
                    payload = f"{header_text}\n{blank_block}\n{spaced_content}\n{blank_block}\n{footer_text}"
                else:
                    core_msg = messages[msg_idx % len(messages)]
                    msg_idx += 1
                    payload = core_msg
                    target_label = raw_targets[0] if raw_targets else "CUSTOM"

                ok, code, msg_err, rate_limited, auth_error = http_client.send_text(active_tid, payload)
                if ok:
                    strike_count += 1
                    inner_count += 1
                    consecutive_errors = 0
                    consec_auth_errors = 0
                    stats_ref = gc_stats.get(uid) or gc_stats.get(uid_str)
                    if stats_ref is not None:
                        stats_ref["groups"] = strike_count
                        stats_ref["running"] = True
                        stats_ref["log"] = f"HTTP #{strike_count} sent to {target_label}"
                    status_tag = "LOCKER" if is_locker else "SLAMMER"
                    log_gc_terminal(uid, f"⚡ [{status_tag}] #{strike_count} -> [{target_label}] sent via HTTP API (Delay: {delay}s)", "SUCCESS")
                    if not _ig_sleep_interruptible(delay, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                        break
                elif auth_error:
                    consec_auth_errors += 1
                    if consec_auth_errors >= 3:
                        log_gc_terminal(uid, f"❌ Session expired/checkpoint ({code}) x{consec_auth_errors}: {msg_err}. Refresh cookie & restart.", "ERROR")
                        gc_running[uid] = False
                        gc_running[uid_str] = False
                        break
                    log_gc_terminal(uid, f"⚠️ Auth warning ({code}) [{consec_auth_errors}/3]: {msg_err}. Retrying in 15s...", "WARN")
                    if not _ig_sleep_interruptible(15, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                        break
                elif rate_limited:
                    consec_auth_errors = 0
                    stats_ref = gc_stats.get(uid) or gc_stats.get(uid_str)
                    if stats_ref is not None:
                        stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                    log_gc_terminal(uid, f"⚠️ Soft limit/cooldown ({code}): {msg_err}. Cooling down 45s...", "WARN")
                    if not _ig_sleep_interruptible(45, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                        break
                else:
                    consecutive_errors += 1
                    stats_ref = gc_stats.get(uid) or gc_stats.get(uid_str)
                    if stats_ref is not None:
                        stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                    wait_s = min(30, 3 + consecutive_errors * 2)
                    log_gc_terminal(uid, f"❌ HTTP send failed ({code}): {msg_err}. Retrying in {wait_s}s...", "ERROR")
                    if not _ig_sleep_interruptible(wait_s, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                        break

        except Exception as e_engine:
            log_gc_terminal(uid, f"⚠️ Single GC HTTP Engine notice: {e_engine}. Auto-recovering in 5s...", "WARN")
            if not _ig_sleep_interruptible(5, lambda: gc_running.get(uid, False) or gc_running.get(uid_str, False)):
                break
        finally:
            if http_client:
                http_client.close()

    gc_running[uid] = False
    gc_running[uid_str] = False
    if uid in gc_live:
        gc_live[uid]["running"] = False
    if uid_str in gc_live:
        gc_live[uid_str]["running"] = False
    if uid in gc_stats:
        gc_stats[uid]["running"] = False
    if uid_str in gc_stats:
        gc_stats[uid_str]["running"] = False
    log_gc_terminal(uid, "⏹️ Single GC HTTP Engine stopped.", "INFO")

@app.route("/gc_add_account", methods=["POST"])
def gc_add_account():
    if not is_authenticated():
        log_gc_terminal("AUTH", "Authentication required to add account.", "ERROR")
        return jsonify({"status": "login_required"}), 401

    data = request.json or {}
    raw_session = data.get("sessionid", "").strip()
    sessionid = raw_session
    csrftoken = data.get("csrftoken", "").strip()

    # Auto-extract sessionid and csrftoken if full cookie string was pasted
    if ";" in sessionid or "=" in sessionid:
        for part in sessionid.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k.strip().lower() == "sessionid":
                    sessionid = v.strip()
                elif k.strip().lower() == "csrftoken" and not csrftoken:
                    csrftoken = v.strip()

    if "%3A" in sessionid or "%3a" in sessionid:
        sessionid = urllib.parse.unquote(sessionid).strip()
    if sessionid.lower().startswith("sessionid="):
        sessionid = sessionid[10:].strip()

    url = data.get("url", "").strip()
    opponent = data.get("opponent", "").strip() or data.get("target", "").strip() or ""
    header_text = data.get("header_text", "").strip() or "👑 SPAM BY KING 👑"
    footer_text = data.get("footer_text", "").strip() or "👑 SCRIPT BY SERVER GOD CLAN 👑"
    space_lines = int(data.get("space_lines", 35))
    use_long_format = bool(data.get("use_long_format", True))
    gc_name = data.get("gc_name", "").strip() or "LOCKED BY GOD CLAN"
    delay = float(data.get("delay", 4))
    is_locker = bool(data.get("is_locker", True))

    raw_messages = data.get("messages", "") or data.get("target_messages", "")
    if isinstance(raw_messages, str):
        messages = [m.strip() for m in raw_messages.replace(",", "\n").replace("\r", "").split("\n") if m.strip()]
    elif isinstance(raw_messages, list):
        messages = [str(m).strip() for m in raw_messages if str(m).strip()]
    else:
        messages = []

    if not messages:
        messages = [
            "SERVER GOD CLAN ON TOP 🔥",
            "SYSTEM ONLINE - CHOD DENGE 💥",
            "GOD CLAN STRIKE ACTIVE ⚡",
            "WAR MODE ON - BHAGO MC 🚀",
            "TERI MAA KA BHOSDA CHUD GAYA ⚔️"
        ]

    if not sessionid:
        return jsonify({"status": "error", "message": "Session ID is required!"}), 400

    if not url:
        return jsonify({"status": "error", "message": "Group URL is required!"}), 400

    uid = next_gc_uid()
    current_user = get_current_user()

    acc = {
        "uid": uid,
        "owner": current_user,
        "sessionid": sessionid,
        "csrftoken": csrftoken,
        "url": url,
        "opponent": opponent,
        "header_text": header_text,
        "footer_text": footer_text,
        "space_lines": space_lines,
        "use_long_format": use_long_format,
        "messages": messages,
        "gc_name": gc_name,
        "delay": delay,
        "is_locker": is_locker,
        "created_at": datetime.now().isoformat()
    }
    save_gc_account_db(uid, acc)

    gc_running[uid] = False
    gc_stats[uid] = {
        "user": current_user,
        "account": uid,
        "groups": 0,
        "failed": 0,
        "running": False,
        "uptime": 0,
        "uptime_str": "00:00:00",
        "log": "Single GC Added Successfully"
    }
    gc_live[uid] = {"running": False, "started": None}
    log_gc_terminal(uid, f"✨ Single GC Account #{uid} added and saved in MongoDB!", "SUCCESS")
    return jsonify({"status": "ok", "uid": uid, "username": opponent or "SingleGC"})

@app.route("/gc_start", methods=["POST"])
def gc_start():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("gc_accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid"})

    if gc_running.get(uid):
        return jsonify({"status": "already_running"})

    start_time = time.time()
    gc_running[uid] = True
    gc_live[uid] = {"running": True, "started": start_time}
    gc_stats[uid] = {
        "user": get_current_user(),
        "account": uid,
        "groups": gc_stats.get(uid, {}).get("groups", 0),
        "failed": gc_stats.get(uid, {}).get("failed", 0),
        "running": True,
        "uptime": 0,
        "uptime_str": "00:00:00",
        "started": start_time,
        "log": "Starting lightweight HTTP engine..."
    }
    threading.Thread(target=single_gc_playwright_worker, args=(uid,), daemon=True).start()
    return jsonify({"status": "started"})

@app.route("/gc_stop", methods=["POST"])
def gc_stop():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    uid = str(request.json.get("uid"))
    gc_running[uid] = False
    if uid in gc_live:
        gc_live[uid]["running"] = False
    if uid in gc_stats:
        gc_stats[uid]["running"] = False
        gc_stats[uid]["log"] = "Engine Stopped."
    log_gc_terminal(uid, "Stop signal received.", "WARN")
    return jsonify({"status": "stopped"})

@app.route("/gc_delete_account", methods=["POST"])
def gc_delete_account():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("gc_accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid"})

    me = str(get_current_user()).strip().lower()
    acc_owner = str(acc.get("owner", "")).strip().lower()
    if not is_owner() and acc_owner != me:
        return jsonify({"status": "unauthorized"}), 403

    gc_running[uid] = False
    if uid in gc_stats:
        del gc_stats[uid]
    if uid in gc_live:
        del gc_live[uid]
    delete_gc_account_db(uid)
    log_gc_terminal(uid, "Single GC Account deleted.", "WARN")
    return jsonify({"status": "deleted"})

@app.route("/gc_edit_account", methods=["POST"])
def gc_edit_account():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("gc_accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid"})

    me = str(get_current_user()).strip().lower()
    acc_owner = str(acc.get("owner", "")).strip().lower()
    if not is_owner() and acc_owner != me:
        return jsonify({"status": "unauthorized"}), 403

    data = request.json or {}
    acc["url"] = data.get("url", acc.get("url", "")).strip()
    acc["opponent"] = data.get("opponent", acc.get("opponent", "")).strip()
    acc["header_text"] = data.get("header_text", acc.get("header_text", "👑 SPAM BY KING 👑")).strip()
    acc["footer_text"] = data.get("footer_text", acc.get("footer_text", "👑 SCRIPT BY SERVER GOD CLAN 👑")).strip()
    acc["space_lines"] = int(data.get("space_lines", acc.get("space_lines", 35)))
    acc["use_long_format"] = bool(data.get("use_long_format", acc.get("use_long_format", True)))
    acc["gc_name"] = data.get("gc_name", acc.get("gc_name", "LOCKED BY GOD CLAN")).strip()
    acc["delay"] = float(data.get("delay", acc.get("delay", 4)))
    acc["is_locker"] = bool(data.get("is_locker", acc.get("is_locker", True)))

    raw_msgs = data.get("messages")
    if isinstance(raw_msgs, str):
        acc["messages"] = [m.strip() for m in raw_msgs.replace(",", "\n").replace("\r", "").split("\n") if m.strip()]
    elif isinstance(raw_msgs, list):
        acc["messages"] = [str(m).strip() for m in raw_msgs if str(m).strip()]

    save_gc_account_db(uid, acc)
    log_gc_terminal(uid, "Single GC Configuration updated successfully.", "INFO")
    return jsonify({"status": "ok"})

@app.route("/gc_status")
def gc_status():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    full_db = get_full_db()
    gc_accounts = full_db.get("gc_accounts", {})
    accounts = {}
    visible = {}
    me = str(get_current_user()).strip().lower()

    if is_owner():
        for uid, acc in gc_accounts.items():
            acc_copy = dict(acc)
            acc_copy["admin_name"] = get_user_display_name(acc.get("owner", ""))
            acc_copy["system_owner"] = "SERVER GOD CLAN KING"
            accounts[uid] = acc_copy
            if uid not in gc_stats:
                gc_stats[uid] = {"user": acc.get("owner", ""), "account": uid, "groups": 0, "failed": 0, "running": False, "uptime": 0, "uptime_str": "00:00:00", "log": "Awaiting Start"}
            visible[uid] = gc_stats[uid]
    else:
        for uid, acc in gc_accounts.items():
            acc_owner = str(acc.get("owner", "")).strip().lower()
            if acc_owner == me or me in acc_owner or acc_owner in me:
                acc_copy = dict(acc)
                acc_copy["admin_name"] = get_user_display_name(acc.get("owner", ""))
                acc_copy["system_owner"] = "SERVER GOD CLAN KING"
                accounts[uid] = acc_copy
                if uid not in gc_stats:
                    gc_stats[uid] = {"user": acc.get("owner", ""), "account": uid, "groups": 0, "failed": 0, "running": False, "uptime": 0, "uptime_str": "00:00:00", "log": "Awaiting Start"}
                visible[uid] = gc_stats[uid]

    for uid, s in visible.items():
        uid_str = str(uid)
        live_info = gc_live.get(uid) or gc_live.get(uid_str)
        if live_info and live_info.get("running") and live_info.get("started"):
            s["running"] = True
            elapsed = int(time.time() - live_info["started"])
            s["uptime"] = elapsed
            s["uptime_str"] = format_uptime(elapsed)
            s["started"] = live_info["started"]
        else:
            s["running"] = False
            s["uptime"] = 0
            s["uptime_str"] = "00:00:00"

    if is_owner():
        ret_gc_logs = gc_terminal_logs
    else:
        user_gc_uids = set(str(k) for k in accounts.keys())
        user_gc_uids.add("AUTH")
        ret_gc_logs = [l for l in gc_terminal_logs if str(l.get("uid")) in user_gc_uids]

    return jsonify({"accounts": accounts, "stats": visible, "terminal_logs": ret_gc_logs})

# ================= MULTI-GC PLAYWRIGHT ENGINE (AUTO-SCRAPER, 2-TEXT + 1-NC + 10s CYCLE DELAY) =================
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
]

def scrape_instagram_groups(sessionid, csrftoken=None, max_groups=1000, log_fn=None):
    parsed_cookies, clean_sessionid, clean_csrf, user_id = parse_instagram_cookie_input(sessionid, csrftoken or "")

    sess = requests.Session()
    cookies = dict(parsed_cookies)
    if clean_sessionid:
        cookies["sessionid"] = clean_sessionid
    if clean_csrf and clean_csrf != "missing":
        cookies["csrftoken"] = clean_csrf
    if user_id and user_id.isdigit():
        cookies["ds_user_id"] = user_id
    for ck_k, ck_v in cookies.items():
        if ck_k and ck_v is not None:
            sess.cookies.set(str(ck_k), str(ck_v), domain=".instagram.com")

    csrf_val = cookies.get("csrftoken") or "missing"

    def _web_hdrs():
        return {
            "User-Agent": DEFAULT_BROWSER_UA,
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "X-Requested-With": "XMLHttpRequest",
            "X-CSRFToken": csrf_val,
            "X-IG-App-ID": "936619743392459",
            "X-ASBD-ID": "129477",
            "X-IG-WWW-Claim": "0",
            "Referer": "https://www.instagram.com/direct/inbox/",
        }

    def _mob_hdrs():
        return {
            "User-Agent": DEFAULT_MOBILE_UA,
            "Accept": "*/*",
            "Accept-Language": "en-US",
            "X-IG-App-ID": "936619743392459",
            "X-IG-Capabilities": "3brTvx0=",
            "X-IG-Connection-Type": "WIFI",
            "X-CSRFToken": csrf_val,
        }

    links = []
    seen_ids = set()

    # Correct Instagram Direct v2 inbox & request endpoints
    endpoints = [
        ("Primary Inbox", "/api/v1/direct_v2/inbox/", {"folder": 0}),
        ("General Inbox", "/api/v1/direct_v2/inbox/", {"folder": 1}),
        ("Pending Requests", "/api/v1/direct_v2/pending_inbox/", {}),
        ("Hidden/Spam Requests", "/api/v1/direct_v2/pending_inbox/", {"hidden": "true"}),
    ]

    if log_fn:
        log_fn(f"🔍 Scraping up to {max_groups} group chat links (Primary, General, Pending, Hidden)...", "INFO")

    preferred_host = "https://www.instagram.com"

    try:
        for name, path, extra_params in endpoints:
            cursor = None
            prev_cursor = None
            pages_scanned = 0

            while len(links) < max_groups and pages_scanned < 25:
                params = {
                    "limit": 20,
                    "thread_message_limit": 1,
                    "persistentBadging": "true",
                    "visual_message_return_type": "unseen",
                }
                params.update(extra_params)
                if cursor:
                    params["cursor"] = str(cursor)
                    params["direction"] = "older"

                hosts = [preferred_host, "https://i.instagram.com" if "www." in preferred_host else "https://www.instagram.com"]
                data = None
                last_err = ""

                for host in hosts:
                    hdrs = _web_hdrs() if "www." in host else _mob_hdrs()
                    try:
                        r = sess.get(f"{host}{path}", headers=hdrs, params=params, timeout=15)
                        new_csrf = r.cookies.get("csrftoken")
                        if new_csrf:
                            csrf_val = new_csrf
                            cookies["csrftoken"] = new_csrf
                        if r.status_code == 200:
                            try:
                                parsed = r.json()
                            except Exception:
                                last_err = f"{host} non-JSON response (login redirect?)"
                                continue
                            if isinstance(parsed, dict) and (
                                parsed.get("inbox") is not None
                                or parsed.get("pending_requests") is not None
                                or isinstance(parsed.get("threads"), list)
                            ):
                                data = parsed
                                preferred_host = host
                                break
                            msg = str(parsed.get("message") or parsed.get("status") or "")[:100]
                            last_err = f"{host} 200 unexpected body: {msg}"
                        else:
                            try:
                                j = r.json()
                                detail = str(j.get("message") or j.get("error_type") or j.get("status") or "")[:100]
                            except Exception:
                                detail = (r.text or "")[:80].replace("\n", " ")
                            last_err = f"{host} HTTP {r.status_code}: {detail}"
                    except Exception as err:
                        last_err = f"{host} net error: {str(err)[:100]}"

                if data is None:
                    if log_fn and pages_scanned == 0 and last_err:
                        log_fn(f"⚠️ {name} skipped ({last_err})", "WARN")
                    break

                inbox = (
                    data.get("inbox")
                    if isinstance(data.get("inbox"), dict)
                    else (data.get("pending_requests") if isinstance(data.get("pending_requests"), dict) else data)
                )
                threads = inbox.get("threads", []) if isinstance(inbox, dict) else []
                if not threads and isinstance(data.get("threads"), list):
                    threads = data.get("threads", [])

                if not threads:
                    break

                for t in threads:
                    is_group = (
                        t.get("is_group") is True
                        or len(t.get("users", [])) > 1
                        or t.get("thread_type") in ["group", "channel", "broadcast_channel"]
                        or t.get("named", False) is True
                    )
                    if is_group:
                        thread_id = t.get("thread_v2_id") or t.get("thread_id") or t.get("id")
                        if thread_id and str(thread_id) not in seen_ids:
                            seen_ids.add(str(thread_id))
                            links.append(f"https://www.instagram.com/direct/t/{thread_id}/")
                            if len(links) >= max_groups:
                                break

                pages_scanned += 1
                if len(links) >= max_groups:
                    break

                has_older = inbox.get("has_older") if isinstance(inbox, dict) else None
                old_cursor = (
                    inbox.get("oldest_cursor")
                    or inbox.get("cursor")
                    or data.get("oldest_cursor")
                    or data.get("cursor")
                    or data.get("next_max_id")
                )
                if has_older is False or not old_cursor or str(old_cursor) == str(prev_cursor):
                    break

                prev_cursor = old_cursor
                cursor = old_cursor
                time.sleep(0.4)
    finally:
        sess.close()

    # Fallback via instagrapi if HTTP endpoints returned 0 groups
    if not links:
        try:
            if log_fn:
                log_fn("🔄 Trying instagrapi fallback to fetch group chats...", "INFO")
            from instagrapi import Client
            cl = Client()
            cl.request_timeout = 15
            cl.settings["cookies"] = dict(cookies)
            if user_id and user_id.isdigit():
                cl.settings["authorization_data"] = {"ds_user_id": user_id, "sessionid": clean_sessionid}
            cl.init()
            for k, v in cookies.items():
                if k and v is not None:
                    cl.private.cookies.set(str(k), str(v), domain=".instagram.com")
                    cl.cookie_dict[str(k)] = str(v)
            if user_id:
                cl.authorization_data = {"ds_user_id": str(user_id), "sessionid": clean_sessionid}

            for th in cl.direct_threads(amount=min(max_groups, 100)):
                users = getattr(th, "users", []) or []
                is_grp = bool(getattr(th, "is_group", False)) or len(users) > 1
                tid = str(getattr(th, "thread_v2_id", "") or getattr(th, "id", "") or "")
                if is_grp and tid and tid not in seen_ids:
                    seen_ids.add(tid)
                    links.append(f"https://www.instagram.com/direct/t/{tid}/")
                    if len(links) >= max_groups:
                        break
        except Exception as e_ig:
            if log_fn:
                log_fn(f"⚠️ instagrapi fallback notice: {str(e_ig)[:140]}", "WARN")

    if log_fn:
        if links:
            log_fn(f"✅ Successfully scraped {len(links)} total unique Instagram Group Chat Links!", "SUCCESS")
        else:
            log_fn("⚠️ 0 group chats found. Check if session cookie is active or paste GC links manually.", "WARN")
    return links

def multi_gc_playwright_worker(uid):
    uid_str = str(uid)
    full_db = get_full_db()
    acc = full_db.get("accounts", {}).get(uid_str) or full_db.get("accounts", {}).get(uid, {})
    if not acc:
        ig_running[uid] = False
        ig_running[uid_str] = False
        log_ig_terminal(uid, "Account not found in DB. Stopping.", "ERROR")
        return

    sessionid = (acc.get("sessionid") or "").strip()
    csrftoken = (acc.get("csrftoken") or "").strip()

    parsed_cookies, clean_sess, clean_csrf, user_id = parse_instagram_cookie_input(sessionid, csrftoken or "")

    log_ig_terminal(uid, f"🚀 Multi-GC HTTP Engine deployed for Bot #{uid} (1-Text + 1-NC Mode, No Chromium)!", "SUCCESS")

    cycle_count = 0
    msg_idx = 0
    nc_idx = 0
    consec_auth_errors = 0
    http_client = IGDirectHTTPClient(parsed_cookies, clean_sess, clean_csrf, user_id)

    try:
        while ig_running.get(uid, False) or ig_running.get(uid_str, False):
            try:
                # Dynamic Config Refresh from Database for Live Real-Time Updates
                full_db = get_full_db()
                acc = full_db.get("accounts", {}).get(uid_str) or full_db.get("accounts", {}).get(uid) or acc

                # Refresh persistent HTTP client only if session cookie changed in DB
                live_sess = (acc.get("sessionid") or "").strip()
                live_csrf = (acc.get("csrftoken") or "").strip()
                if live_sess and (live_sess != sessionid or live_csrf != csrftoken):
                    sessionid = live_sess
                    csrftoken = live_csrf
                    parsed_cookies, clean_sess, clean_csrf, user_id = parse_instagram_cookie_input(sessionid, csrftoken or "")
                    http_client.close()
                    http_client = IGDirectHTTPClient(parsed_cookies, clean_sess, clean_csrf, user_id)
                    consec_auth_errors = 0
                    log_ig_terminal(uid, "🔄 Live Session Cookie refreshed.", "INFO")

                # Dynamic Group Link Scrape / Refresh
                gc_links = acc.get("gc_links", [])
                max_groups = int(acc.get("max_groups", 150))
                if gc_links and len(gc_links) > max_groups:
                    gc_links = gc_links[:max_groups]

                if not gc_links:
                    log_ig_terminal(uid, "🔍 No group chats in card. Auto-scraping Instagram Inbox now...", "INFO")
                    try:
                        scraped = scrape_instagram_groups(sessionid, csrftoken, max_groups=max_groups, log_fn=lambda m, l: log_ig_terminal(uid, m, l))
                        if scraped:
                            gc_links = scraped[:max_groups]
                            acc["gc_links"] = gc_links
                            save_ig_account_db(uid, acc)
                            log_ig_terminal(uid, f"✅ Auto-scraped and saved {len(gc_links)} group chat links!", "SUCCESS")
                        else:
                            log_ig_terminal(uid, "⚠️ 0 group chats found in any folder. Paste links manually or retry in 10s...", "WARN")
                            if not _ig_sleep_interruptible(10, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                                break
                            continue
                    except Exception as e_sc:
                        log_ig_terminal(uid, f"⚠️ Scrape notice: {e_sc}. Retrying in 10s...", "WARN")
                        if not _ig_sleep_interruptible(10, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                            break
                        continue

                cycle_count += 1
                delay = float(acc.get("delay", 2.0))
                cycle_delay = int(acc.get("cycle_delay", 10))
                use_long_format = bool(acc.get("use_long_format", True))
                space_lines = int(acc.get("space_lines", 35))
                blank_block = "\n".join(["⠀" for _ in range(space_lines)])
                header_text = str(acc.get("header_text") or "👑 SPAM BY KING 👑").strip()
                footer_text = str(acc.get("footer_text") or "👑 SCRIPT BY SERVER GOD CLAN 👑").strip()

                opponent_raw = acc.get("opponent", "") or acc.get("target", "")
                raw_targets = [t.strip() for t in re.split(r"[,;\n\r]+", opponent_raw) if t.strip()] if opponent_raw else []

                raw_messages = acc.get("messages", [])
                if isinstance(raw_messages, str):
                    messages = [m.strip() for m in raw_messages.replace("\r", "").split("\n") if m.strip()]
                elif isinstance(raw_messages, list):
                    messages = [str(m).strip() for m in raw_messages if str(m).strip()]
                else:
                    messages = []
                if not messages:
                    messages = ["SERVER GOD CLAN ON TOP 🔥", "SYSTEM ONLINE 💥", "WAR ACTIVE ⚡"]

                raw_renames = acc.get("renames", []) or acc.get("gc_name", [])
                if isinstance(raw_renames, str):
                    nc_list = [r.strip() for r in raw_renames.replace("\r", "").split("\n") if r.strip()]
                elif isinstance(raw_renames, list):
                    nc_list = [str(r).strip() for r in raw_renames if str(r).strip()]
                else:
                    nc_list = []

                log_ig_terminal(uid, f"⚡ [CYCLE #{cycle_count}] Running persistent HTTP pass for {len(gc_links)} group(s)...", "INFO")

                auth_failed = False
                for g_idx, gc_url in enumerate(gc_links, 1):
                    if not ig_running.get(uid) and not ig_running.get(uid_str):
                        break

                    tid = extract_thread_id(gc_url)
                    if not tid:
                        log_ig_terminal(uid, f"⚠️ Skipping invalid GC link #{g_idx}: {gc_url}", "WARN")
                        continue

                    # --- STEP 1: SEND 1 TEXT MESSAGE ---
                    current_target = raw_targets[msg_idx % len(raw_targets)] if raw_targets else ""
                    core_msg = messages[msg_idx % len(messages)]
                    msg_idx += 1

                    if use_long_format:
                        if current_target:
                            t_line = core_msg.replace("{target}", current_target) if "{target}" in core_msg else f"[{current_target}] {core_msg}"
                            target_label = current_target
                        else:
                            t_line = core_msg.replace("{target}", "").strip()
                            target_label = "CUSTOM"
                        payload = f"{header_text}\n{blank_block}\n{t_line}\n{blank_block}\n{footer_text}"
                    else:
                        payload = f"[{current_target}] {core_msg}" if current_target else core_msg
                        target_label = current_target or "CUSTOM"

                    ok, code, msg_err, rate_limited, auth_error = http_client.send_text(tid, payload)
                    stats_ref = ig_stats.get(uid) or ig_stats.get(uid_str)
                    if ok:
                        consec_auth_errors = 0
                        if stats_ref is not None:
                            stats_ref["sent"] = stats_ref.get("sent", 0) + 1
                        log_ig_terminal(uid, f"📨 [1 Text] GC #{g_idx} ({tid}) -> [{target_label}] sent via HTTP (Delay: {delay}s)", "SUCCESS")
                    elif auth_error:
                        consec_auth_errors += 1
                        if consec_auth_errors >= 3:
                            log_ig_terminal(uid, f"❌ Session expired/checkpoint ({code}) x{consec_auth_errors}: {msg_err}. Stopping bot.", "ERROR")
                            auth_failed = True
                            break
                        log_ig_terminal(uid, f"⚠️ Auth warning ({code}) [{consec_auth_errors}/3]: {msg_err}. Retrying in 15s...", "WARN")
                        if not _ig_sleep_interruptible(15, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                            break
                    elif rate_limited:
                        consec_auth_errors = 0
                        if stats_ref is not None:
                            stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                        log_ig_terminal(uid, f"⚠️ Soft limit/cooldown ({code}) on GC #{g_idx}: {msg_err}. Cooling down 45s...", "WARN")
                        if not _ig_sleep_interruptible(45, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                            break
                    else:
                        if stats_ref is not None:
                            stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                        log_ig_terminal(uid, f"❌ Send error in GC #{g_idx} ({code}): {msg_err}", "ERROR")

                    if not _ig_sleep_interruptible(delay, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                        break

                    # --- STEP 2: PERFORM 1 NC RENAME ---
                    if nc_list:
                        nc_raw = nc_list[nc_idx % len(nc_list)]
                        nc_idx += 1
                        current_target = raw_targets[nc_idx % len(raw_targets)] if raw_targets else ""
                        if current_target:
                            new_nc = nc_raw.replace("{target}", current_target) if "{target}" in nc_raw else f"[{current_target}] {nc_raw}"
                        else:
                            new_nc = nc_raw.replace("{target}", "").strip()

                        ok_nc, code_nc, msg_nc, rl_nc, auth_nc = http_client.update_title(tid, new_nc)
                        if ok_nc:
                            consec_auth_errors = 0
                            if stats_ref is not None:
                                stats_ref["renamed"] = stats_ref.get("renamed", 0) + 1
                            log_ig_terminal(uid, f"🏷️ [1 NC] Renamed GC #{g_idx} to '{new_nc}'", "SUCCESS")
                        elif auth_nc:
                            consec_auth_errors += 1
                            if consec_auth_errors >= 3:
                                log_ig_terminal(uid, f"❌ Session expired/checkpoint during rename ({code_nc}) x{consec_auth_errors}: {msg_nc}. Stopping bot.", "ERROR")
                                auth_failed = True
                                break
                            log_ig_terminal(uid, f"⚠️ Rename auth warning ({code_nc}) [{consec_auth_errors}/3]: {msg_nc}. Cooling down 15s...", "WARN")
                            if not _ig_sleep_interruptible(15, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                                break
                        elif rl_nc:
                            consec_auth_errors = 0
                            log_ig_terminal(uid, f"⚠️ Soft limit/cooldown on rename GC #{g_idx} ({code_nc}): {msg_nc}. Cooling down 45s...", "WARN")
                            if not _ig_sleep_interruptible(45, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                                break
                        else:
                            log_ig_terminal(uid, f"⚠️ NC rename notice in GC #{g_idx} ({code_nc}): {msg_nc}", "WARN")

                    if not _ig_sleep_interruptible(1, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                        break

                if auth_failed:
                    ig_running[uid] = False
                    ig_running[uid_str] = False
                    break

                # --- ALL GCS FINISHED: CYCLE DELAY BEFORE NEXT CYCLE ---
                if not ig_running.get(uid) and not ig_running.get(uid_str):
                    break

                log_ig_terminal(uid, f"✨ Cycle #{cycle_count} completed across {len(gc_links)} group(s). Waiting {cycle_delay}s...", "WARN")
                if not _ig_sleep_interruptible(cycle_delay, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                    break

            except Exception as e_engine:
                log_ig_terminal(uid, f"⚠️ Multi-GC HTTP notice: {e_engine}. Auto-recovering in 5s...", "WARN")
                if not _ig_sleep_interruptible(5, lambda: ig_running.get(uid, False) or ig_running.get(uid_str, False)):
                    break
    finally:
        http_client.close()

    ig_running[uid] = False
    ig_running[uid_str] = False
    if uid in ig_live:
        ig_live[uid]["running"] = False
    if uid_str in ig_live:
        ig_live[uid_str]["running"] = False
    if uid in ig_stats:
        ig_stats[uid]["running"] = False
    if uid_str in ig_stats:
        ig_stats[uid_str]["running"] = False
    log_ig_terminal(uid, "⏹️ Multi-GC HTTP Engine stopped.", "INFO")

# ================= INSTAGRAM PLAYWRIGHT PRIVATE API ENGINE =================
# 50 Default Emojis for NC Loops
IG_PRIVATE_EMOJI_LIST = [
    '👑', '🔥', '⚡', '💥', '💀', '😈', '🦁', '🦅', '⚔️', '🔱',
    '💎', '🚀', '🌟', '🌪️', '💣', '🩸', '🎯', '🐅', '🐺', '🐉',
    '🏆', '🥇', '🎩', '🥋', '🥊', '🛡️', '🗡️', '⛓️', '🕷️', '🦂',
    '🦇', '👹', '👺', '🥶', '🥵', '☠️', '🚩', '🪐', '☄️', '🔮',
    '🧿', '🖤', '🤍', '🤎', '💜', '💙', '💚', '💛', '🧡', '❤️'
]

def ig_private_api_worker(uid):
    uid_str = str(uid)
    full_db = get_full_db()
    acc = full_db.get("ig_private_accounts", {}).get(uid_str) or full_db.get("ig_private_accounts", {}).get(uid, {})
    if not acc:
        ig_priv_running[uid] = False
        ig_priv_running[uid_str] = False
        log_ig_priv_terminal(uid, "Account not found in database. Stopped.", "ERROR")
        return

    auth_type = str(acc.get("auth_type", "cookie")).lower().strip()
    sessionid = (acc.get("sessionid") or "").strip()
    csrftoken = (acc.get("csrftoken") or "").strip()
    username = str(acc.get("username", "")).strip()
    password = str(acc.get("password", "")).strip()
    totp_key = str(acc.get("totp_key", "")).strip()

    if auth_type == "credentials" or sessionid.startswith("CREDENTIALS:"):
        if sessionid.startswith("CREDENTIALS:"):
            parts = sessionid.split(":", 2)
            if len(parts) >= 3:
                username = username or parts[1]
                password = password or parts[2]

        v_code = ""
        if totp_key:
            try:
                import pyotp
                totp = pyotp.TOTP(totp_key.replace(" ", "").upper())
                v_code = totp.now()
                log_ig_priv_terminal(uid, f"🔑 Generated Live 2FA OTP Code: {v_code}", "INFO")
            except Exception as e_totp:
                log_ig_priv_terminal(uid, f"⚠️ 2FA Key Notice: {e_totp}", "WARN")

        log_ig_priv_terminal(uid, f"🔐 Authenticating @{username} via Direct Credentials...", "INFO")
        try:
            client, settings, resolved_user = init_instagram_client(
                username=username,
                password=password,
                verification_code=v_code,
                log_fn=lambda m, l: log_ig_priv_terminal(uid, m, l)
            )
            cookies = settings.get("cookies", {})
            parsed_cookies = cookies
            clean_sess = cookies.get("sessionid", "")
            clean_csrf = cookies.get("csrftoken", "")
            user_id = str(settings.get("user_id") or "")
            log_ig_priv_terminal(uid, f"✅ Successfully logged in as @{resolved_user}!", "SUCCESS")
        except Exception as e_auth:
            log_ig_priv_terminal(uid, f"❌ Login Failed: {e_auth}", "ERROR")
            ig_priv_running[uid] = False
            ig_priv_running[uid_str] = False
            return
    else:
        parsed_cookies, clean_sess, clean_csrf, user_id = parse_instagram_cookie_input(sessionid, csrftoken or "")

    log_ig_priv_terminal(uid, f"🚀 Private API HTTP Engine started for Bot #{uid} (No Chromium)!", "SUCCESS")

    cycle_count = 0
    msg_cycle_idx = 0
    emoji_idx = 0
    consec_auth_errors = 0
    http_client = IGDirectHTTPClient(parsed_cookies, clean_sess, clean_csrf, user_id)

    try:
      while ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False):
        try:
            full_db = get_full_db()
            acc = full_db.get("ig_private_accounts", {}).get(uid_str) or full_db.get("ig_private_accounts", {}).get(uid) or acc

            live_sess = (acc.get("sessionid") or "").strip()
            live_csrf = (acc.get("csrftoken") or "").strip()
            if auth_type != "credentials" and live_sess and (live_sess != sessionid or live_csrf != csrftoken):
                sessionid = live_sess
                csrftoken = live_csrf
                parsed_cookies, clean_sess, clean_csrf, user_id = parse_instagram_cookie_input(sessionid, csrftoken or "")
                http_client.close()
                http_client = IGDirectHTTPClient(parsed_cookies, clean_sess, clean_csrf, user_id)
                consec_auth_errors = 0
                log_ig_priv_terminal(uid, "🔄 Live Session Cookie refreshed.", "INFO")

            mode_type = str(acc.get("mode_type", "multi")).lower().strip() # "single" or "multi"
            prefix = (acc.get("prefix") or acc.get("target_name") or "").strip()
            target_name = (acc.get("target_name") or "").strip()

            raw_groups = acc.get("group_names", []) or acc.get("thread_ids", [])
            if isinstance(raw_groups, str):
                groups = [g.strip() for g in re.split(r"[,;\n\r]+", raw_groups) if g.strip()]
            elif isinstance(raw_groups, list):
                groups = [str(g).strip() for g in raw_groups if str(g).strip()]
            else:
                groups = []

            # Format full group chat URLs
            gc_urls = []
            for g in groups:
                if g.startswith("http"):
                    gc_urls.append(g)
                else:
                    gc_urls.append(f"https://www.instagram.com/direct/t/{g}/")

            if not gc_urls:
                log_ig_priv_terminal(uid, "⚠️ No GC Link provided. Please add Group URL / Thread ID.", "WARN")
                time.sleep(5)
                continue

            raw_messages = acc.get("messages", [])
            if isinstance(raw_messages, str):
                messages = [m.strip() for m in raw_messages.replace("\r", "").split("\n") if m.strip()]
            elif isinstance(raw_messages, list):
                messages = [str(m).strip() for m in raw_messages if str(m).strip()]
            else:
                messages = []
            if not messages:
                messages = ["SERVER GOD CLAN ON TOP 🔥", "PLAYWRIGHT PRIVATE API STRIKE 💥", "WAR MODE ACTIVE ⚡"]

            # Load Custom NC titles
            raw_nc = acc.get("nc_names") or acc.get("group_renames") or ""
            if isinstance(raw_nc, str):
                nc_list = [n.strip() for n in raw_nc.replace("\r", "").split("\n") if n.strip()]
            elif isinstance(raw_nc, list):
                nc_list = [str(n).strip() for n in raw_nc if str(n).strip()]
            else:
                nc_list = []
            if not nc_list:
                nc_list = ["KING CONQUERED THIS GC 👑", "SERVER GOD CLAN ON TOP 🔥", "LOCKED BY KING SQUAD ⚡"]

            # Load Script Gap Formatting
            header_text = str(acc.get("header_text") or "👑 SPAM BY KING 👑").strip()
            footer_text = str(acc.get("footer_text") or "👑 SCRIPT BY SERVER GOD CLAN 👑").strip()
            space_lines = int(acc.get("space_lines", 35))
            blank_block = "\n".join(["⠀" for _ in range(space_lines)])
            use_long_format = bool(acc.get("use_long_format", True))

            delay = float(acc.get("delay", 2.0))
            if delay < 0.3:
                delay = 2.0

            stats_ref = ig_priv_stats.get(uid) or ig_priv_stats.get(uid_str)
            auth_failed = False

            if True:
                if mode_type == "single" or len(gc_urls) == 1:
                    target_tid = extract_thread_id(gc_urls[0])
                    cycle_count += 1
                    repeat_msgs = max(1, int(acc.get("repeat_count") or 15))
                    if not target_tid:
                        log_ig_priv_terminal(uid, f"⚠️ Invalid GC URL/ID: {gc_urls[0]}", "WARN")
                        if not _ig_sleep_interruptible(5, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                            break
                        continue

                    log_ig_priv_terminal(uid, f"🎯 [SINGLE GC HTTP CYCLE #{cycle_count}] Sending {repeat_msgs} msg(s) to thread {target_tid}...", "INFO")
                    for m_i in range(repeat_msgs):
                        if not ig_priv_running.get(uid) and not ig_priv_running.get(uid_str):
                            break

                        raw_txt = messages[msg_cycle_idx % len(messages)]
                        msg_cycle_idx += 1
                        current_emoji = IG_PRIVATE_EMOJI_LIST[emoji_idx % len(IG_PRIVATE_EMOJI_LIST)]
                        if prefix:
                            core_msg = f"[{prefix}] {raw_txt} {current_emoji}"
                        elif target_name:
                            core_msg = f"[{target_name}] {raw_txt} {current_emoji}"
                        else:
                            core_msg = f"{raw_txt} {current_emoji}"

                        final_msg = f"{header_text}\n{blank_block}\n{core_msg}\n{blank_block}\n{footer_text}" if use_long_format else core_msg

                        ok, code, msg_err, rate_limited, auth_error = http_client.send_text(target_tid, final_msg)
                        if ok:
                            consec_auth_errors = 0
                            if stats_ref is not None:
                                stats_ref["sent"] = stats_ref.get("sent", 0) + 1
                            log_ig_priv_terminal(uid, f"📨 [Msg {m_i+1}/{repeat_msgs}] Sent via HTTP API ({space_lines} gap lines)", "SUCCESS")
                        elif auth_error:
                            consec_auth_errors += 1
                            if consec_auth_errors >= 3:
                                log_ig_priv_terminal(uid, f"❌ Auth/Session error ({code}) x{consec_auth_errors}: {msg_err}. Stopping bot.", "ERROR")
                                auth_failed = True
                                break
                            log_ig_priv_terminal(uid, f"⚠️ Auth warning ({code}) [{consec_auth_errors}/3]: {msg_err}. Retrying in 15s...", "WARN")
                            if not _ig_sleep_interruptible(15, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                                break
                        elif rate_limited:
                            consec_auth_errors = 0
                            if stats_ref is not None:
                                stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                            log_ig_priv_terminal(uid, f"⚠️ Soft limit/cooldown ({code}): {msg_err}. Cooling down 45s...", "WARN")
                            if not _ig_sleep_interruptible(45, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                                break
                        else:
                            if stats_ref is not None:
                                stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                            log_ig_priv_terminal(uid, f"❌ HTTP send notice ({code}): {msg_err}", "WARN")

                        if not _ig_sleep_interruptible(delay, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                            break

                    if not auth_failed and (ig_priv_running.get(uid) or ig_priv_running.get(uid_str)):
                        nc_template = nc_list[emoji_idx % len(nc_list)]
                        current_emoji = IG_PRIVATE_EMOJI_LIST[emoji_idx % len(IG_PRIVATE_EMOJI_LIST)]
                        emoji_idx += 1
                        new_title = nc_template.replace("{target}", target_name or prefix or "KING") if "{target}" in nc_template else f"{nc_template} {current_emoji}".strip()

                        ok_nc, code_nc, msg_nc, rl_nc, auth_nc = http_client.update_title(target_tid, new_title)
                        if ok_nc:
                            consec_auth_errors = 0
                            if stats_ref is not None:
                                stats_ref["renamed"] = stats_ref.get("renamed", 0) + 1
                            log_ig_priv_terminal(uid, f"🏷️ [1 NC] Renamed GC to '{new_title}'", "SUCCESS")
                        elif auth_nc:
                            consec_auth_errors += 1
                            if consec_auth_errors >= 3:
                                log_ig_priv_terminal(uid, f"❌ Auth/Session error during rename ({code_nc}) x{consec_auth_errors}: {msg_nc}. Stopping bot.", "ERROR")
                                auth_failed = True
                            else:
                                log_ig_priv_terminal(uid, f"⚠️ Rename auth warning ({code_nc}) [{consec_auth_errors}/3]: {msg_nc}. Cooling down 15s...", "WARN")
                                _ig_sleep_interruptible(15, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False))
                        elif rl_nc:
                            consec_auth_errors = 0
                            log_ig_priv_terminal(uid, f"⚠️ Soft limit/cooldown on rename ({code_nc}): {msg_nc}. Cooling down 45s...", "WARN")
                            _ig_sleep_interruptible(45, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False))
                        else:
                            log_ig_priv_terminal(uid, f"⚠️ NC rename notice ({code_nc}): {msg_nc}", "WARN")

                else:
                    cycle_count += 1
                    log_ig_priv_terminal(uid, f"⚡ [MULTI-GC HTTP CYCLE #{cycle_count}] Running across {len(gc_urls)} group(s) (No Chromium)...", "INFO")
                    for t_idx, target_url in enumerate(gc_urls, 1):
                        if not ig_priv_running.get(uid) and not ig_priv_running.get(uid_str):
                            break

                        tid = extract_thread_id(target_url)
                        if not tid:
                            log_ig_priv_terminal(uid, f"⚠️ Skipping invalid GC URL #{t_idx}: {target_url}", "WARN")
                            continue

                        raw_txt = messages[msg_cycle_idx % len(messages)]
                        msg_cycle_idx += 1
                        current_emoji = IG_PRIVATE_EMOJI_LIST[emoji_idx % len(IG_PRIVATE_EMOJI_LIST)]
                        if prefix:
                            core_msg = f"[{prefix}] {raw_txt} {current_emoji}"
                        elif target_name:
                            core_msg = f"[{target_name}] {raw_txt} {current_emoji}"
                        else:
                            core_msg = f"{raw_txt} {current_emoji}"
                        final_msg = f"{header_text}\n{blank_block}\n{core_msg}\n{blank_block}\n{footer_text}" if use_long_format else core_msg

                        ok, code, msg_err, rate_limited, auth_error = http_client.send_text(tid, final_msg)
                        if ok:
                            consec_auth_errors = 0
                            if stats_ref is not None:
                                stats_ref["sent"] = stats_ref.get("sent", 0) + 1
                            log_ig_priv_terminal(uid, f"📨 [1 Text] GC #{t_idx} ({tid}) sent via HTTP API", "SUCCESS")
                        elif auth_error:
                            consec_auth_errors += 1
                            if consec_auth_errors >= 3:
                                log_ig_priv_terminal(uid, f"❌ Auth/Session error ({code}) x{consec_auth_errors}: {msg_err}. Stopping bot.", "ERROR")
                                auth_failed = True
                                break
                            log_ig_priv_terminal(uid, f"⚠️ Auth warning ({code}) [{consec_auth_errors}/3]: {msg_err}. Retrying in 15s...", "WARN")
                            if not _ig_sleep_interruptible(15, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                                break
                        elif rate_limited:
                            consec_auth_errors = 0
                            if stats_ref is not None:
                                stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                            log_ig_priv_terminal(uid, f"⚠️ Soft limit/cooldown ({code}) on GC #{t_idx}: {msg_err}. Cooling down 45s...", "WARN")
                            if not _ig_sleep_interruptible(45, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                                break
                        else:
                            if stats_ref is not None:
                                stats_ref["failed"] = stats_ref.get("failed", 0) + 1
                            log_ig_priv_terminal(uid, f"❌ HTTP send notice GC #{t_idx} ({code}): {msg_err}", "WARN")

                        if not _ig_sleep_interruptible(delay, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                            break

                        nc_template = nc_list[emoji_idx % len(nc_list)]
                        current_emoji = IG_PRIVATE_EMOJI_LIST[emoji_idx % len(IG_PRIVATE_EMOJI_LIST)]
                        emoji_idx += 1
                        new_title = nc_template.replace("{target}", target_name or prefix or "KING") if "{target}" in nc_template else f"{nc_template} {current_emoji}".strip()

                        ok_nc, code_nc, msg_nc, rl_nc, auth_nc = http_client.update_title(tid, new_title)
                        if ok_nc:
                            consec_auth_errors = 0
                            if stats_ref is not None:
                                stats_ref["renamed"] = stats_ref.get("renamed", 0) + 1
                            log_ig_priv_terminal(uid, f"🏷️ [1 NC] Renamed GC #{t_idx} to '{new_title}'", "SUCCESS")
                        elif auth_nc:
                            consec_auth_errors += 1
                            if consec_auth_errors >= 3:
                                log_ig_priv_terminal(uid, f"❌ Auth/Session error during rename ({code_nc}) x{consec_auth_errors}: {msg_nc}. Stopping bot.", "ERROR")
                                auth_failed = True
                                break
                            log_ig_priv_terminal(uid, f"⚠️ Rename auth warning ({code_nc}) [{consec_auth_errors}/3]: {msg_nc}. Cooling down 15s...", "WARN")
                            if not _ig_sleep_interruptible(15, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                                break
                        elif rl_nc:
                            consec_auth_errors = 0
                            log_ig_priv_terminal(uid, f"⚠️ Soft limit/cooldown on rename GC #{t_idx} ({code_nc}): {msg_nc}. Cooling down 45s...", "WARN")
                            if not _ig_sleep_interruptible(45, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                                break
                        else:
                            log_ig_priv_terminal(uid, f"⚠️ NC rename notice GC #{t_idx} ({code_nc}): {msg_nc}", "WARN")

                        if not _ig_sleep_interruptible(delay, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                            break

                if auth_failed:
                    ig_priv_running[uid] = False
                    ig_priv_running[uid_str] = False
                    break

        except Exception as e_cycle:
            log_ig_priv_terminal(uid, f"⚠️ HTTP Loop notice: {e_cycle}. Auto-recovering in 5s...", "WARN")
            if not _ig_sleep_interruptible(5, lambda: ig_priv_running.get(uid, False) or ig_priv_running.get(uid_str, False)):
                break
    finally:
        http_client.close()

    ig_priv_running[uid] = False
    ig_priv_running[uid_str] = False
    if uid in ig_priv_live:
        ig_priv_live[uid]["running"] = False
    if uid_str in ig_priv_live:
        ig_priv_live[uid_str]["running"] = False
    if uid in ig_priv_stats:
        ig_priv_stats[uid]["running"] = False
    if uid_str in ig_priv_stats:
        ig_priv_stats[uid_str]["running"] = False
    log_ig_priv_terminal(uid, "⏹️ Private API HTTP Engine stopped.", "INFO")

@app.route("/ig_priv_verify_login", methods=["POST"])
def ig_priv_verify_login():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    data = request.json or {}
    auth_type = str(data.get("auth_type", "cookie")).lower().strip()
    sessionid = data.get("sessionid", "").strip()
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()
    totp_key = data.get("totp_key", "").strip()
    verification_code = data.get("verification_code", "").strip()

    log_ig_priv_terminal("AUTH", f"🔍 Verifying login credentials for @{username or 'cookie_user'}...", "INFO")

    if auth_type == "credentials":
        if not username or not password:
            return jsonify({"status": "error", "message": "Username and Password are required!"}), 400

        v_code = verification_code
        if not v_code and totp_key:
            try:
                import pyotp
                totp = pyotp.TOTP(totp_key.replace(" ", "").upper())
                v_code = totp.now()
                log_ig_priv_terminal("AUTH", f"🔑 Generated 2FA Code from Secret Key: {v_code}", "INFO")
            except Exception as e_totp:
                log_ig_priv_terminal("AUTH", f"⚠️ 2FA Key calculation error: {e_totp}", "WARN")

        try:
            client, settings, resolved_user = init_instagram_client(
                username=username,
                password=password,
                verification_code=v_code,
                log_fn=lambda m, l: log_ig_priv_terminal("AUTH", m, l)
            )
            cookies = settings.get("cookies", {})
            sid = cookies.get("sessionid", "")
            csrf = cookies.get("csrftoken", "")
            uid = str(settings.get("user_id") or "")
            log_ig_priv_terminal("AUTH", f"🎉 Successfully verified login for @{resolved_user} (ID: {uid})!", "SUCCESS")
            return jsonify({
                "status": "ok",
                "message": f"Successfully authenticated as @{resolved_user}!",
                "sessionid": sid,
                "csrftoken": csrf,
                "user_id": uid,
                "username": resolved_user
            })
        except Exception as e:
            err_msg = str(e)
            if "2FA Verification Required" in err_msg or "two_factor" in err_msg.lower():
                log_ig_priv_terminal("AUTH", "🔐 2FA / Security Code required! Please enter the code sent to your phone/email/app.", "WARN")
                return jsonify({"status": "2fa_required", "message": "Instagram 2FA OTP Code Required! Enter the code below."}), 200
            elif "Checkpoint" in err_msg or "challenge" in err_msg.lower():
                log_ig_priv_terminal("AUTH", "⚠️ Instagram Checkpoint! Approve device on Instagram app.", "WARN")
                return jsonify({"status": "checkpoint_required", "message": "Please approve login from your Instagram app or email."}), 200
            else:
                log_ig_priv_terminal("AUTH", f"❌ Login Failed: {err_msg}", "ERROR")
                return jsonify({"status": "error", "message": err_msg}), 400
    else:
        # Cookie verification
        parsed_cookies, clean_sess, clean_csrf, user_id = parse_instagram_cookie_input(sessionid)
        if not clean_sess:
            return jsonify({"status": "error", "message": "Invalid cookie string or missing sessionid!"}), 400
        
        # Test request to Instagram Inbox
        s = requests.Session()
        for k, v in parsed_cookies.items():
            s.cookies.set(k, v, domain=".instagram.com")
        s.cookies.set("sessionid", clean_sess, domain=".instagram.com")
        try:
            r = s.get("https://www.instagram.com/api/v1/direct_v2/inbox/?limit=1", headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
                "X-IG-App-ID": "936619743392459"
            }, timeout=8)
            if r.status_code == 200 and r.json().get("status") == "ok":
                log_ig_priv_terminal("AUTH", f"🎉 Session cookie verified! User ID: {user_id or 'Active'}", "SUCCESS")
                return jsonify({"status": "ok", "message": "Session cookie is 100% active and authenticated!", "sessionid": clean_sess})
            else:
                log_ig_priv_terminal("AUTH", "❌ Cookie session expired or login required.", "ERROR")
                return jsonify({"status": "error", "message": "Cookie expired or checkpoint required."}), 400
        except Exception as e_ck:
            log_ig_priv_terminal("AUTH", f"⚠️ Verification check error: {e_ck}", "WARN")
            return jsonify({"status": "ok", "message": "Cookie loaded.", "sessionid": clean_sess})

@app.route("/ig_priv_scrape_links", methods=["POST"])
def ig_priv_scrape_links():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    
    data = request.json or {}
    sessionid = data.get("sessionid", "").strip()
    csrftoken = data.get("csrftoken", "").strip()
    max_groups = int(data.get("max_groups") or 1000)

    if not sessionid:
        return jsonify({"status": "error", "message": "Session ID is required to fetch groups!"}), 400

    links = scrape_instagram_groups(sessionid, csrftoken, max_groups=max_groups, log_fn=lambda m, l: log_ig_priv_terminal("AUTH", m, l))
    return jsonify({"status": "ok", "links": links, "count": len(links)})

@app.route("/ig_priv_add_account", methods=["POST"])
def ig_priv_add_account():
    if not is_authenticated():
        log_ig_priv_terminal("AUTH", "Login required to add account.", "ERROR")
        return jsonify({"status": "login_required"}), 401

    data = request.json or {}
    auth_type = str(data.get("auth_type", "cookie")).lower().strip()
    raw_session = data.get("sessionid", "").strip()
    sessionid = raw_session
    csrftoken = data.get("csrftoken", "").strip()
    username = data.get("username", "").strip()
    password = data.get("password", "").strip()
    totp_key = data.get("totp_key", "").strip()

    if auth_type == "credentials" and username and password:
        sessionid = f"CREDENTIALS:{username}:{password}"
    else:
        if ";" in sessionid or "=" in sessionid:
            for part in sessionid.split(";"):
                part = part.strip()
                if part.lower().startswith("sessionid="):
                    sessionid = part.split("=", 1)[1].strip()
                elif part.lower().startswith("csrftoken="):
                    csrftoken = part.split("=", 1)[1].strip()

        if "%3A" in sessionid or "%3a" in sessionid:
            sessionid = urllib.parse.unquote(sessionid).strip()

        if not sessionid:
            log_ig_priv_terminal("AUTH", "Missing sessionid cookie string.", "ERROR")
            return jsonify({"status": "error", "message": "Session ID or Credentials are required!"}), 400

    mode_type = str(data.get("mode_type", "multi")).lower().strip()
    fetch_mode = str(data.get("fetch_mode", "manual")).lower().strip()
    target_name = str(data.get("target_name", "")).strip()
    prefix = str(data.get("prefix", "")).strip() or target_name
    repeat_count = int(data.get("repeat_count", 15 if mode_type == "single" else 1))
    delay = float(data.get("delay", 2.0))

    raw_groups = data.get("group_names", "")
    if isinstance(raw_groups, str):
        group_names = [g.strip() for g in re.split(r"[,;\n\r]+", raw_groups) if g.strip()]
    elif isinstance(raw_groups, list):
        group_names = [str(g).strip() for g in raw_groups if str(g).strip()]
    else:
        group_names = []

    raw_messages = data.get("messages", "")
    if isinstance(raw_messages, str):
        messages = [m.strip() for m in raw_messages.replace("\r", "").split("\n") if m.strip()]
    elif isinstance(raw_messages, list):
        messages = [str(m).strip() for m in raw_messages if str(m).strip()]
    else:
        messages = []

    raw_nc = data.get("nc_names", "")
    if isinstance(raw_nc, str):
        nc_names = [n.strip() for n in raw_nc.replace("\r", "").split("\n") if n.strip()]
    elif isinstance(raw_nc, list):
        nc_names = [str(n).strip() for n in raw_nc if str(n).strip()]
    else:
        nc_names = []

    header_text = str(data.get("header_text", "👑 SPAM BY KING 👑")).strip()
    footer_text = str(data.get("footer_text", "👑 SCRIPT BY SERVER GOD CLAN 👑")).strip()
    space_lines = int(data.get("space_lines", 35))

    uid = next_ig_private_uid()
    current_user = get_current_user()

    acc_data = {
        "uid": uid,
        "auth_type": auth_type,
        "username": username,
        "password": password,
        "totp_key": totp_key,
        "mode_type": mode_type,
        "fetch_mode": fetch_mode,
        "sessionid": sessionid,
        "csrftoken": csrftoken,
        "target_name": target_name,
        "prefix": prefix,
        "group_names": group_names,
        "messages": messages,
        "nc_names": nc_names,
        "header_text": header_text,
        "footer_text": footer_text,
        "space_lines": space_lines,
        "repeat_count": repeat_count,
        "delay": delay,
        "owner": current_user,
        "admin_name": get_user_display_name(current_user),
        "system_owner": "SERVER GOD CLAN KING",
        "createdAt": str(datetime.utcnow())
    }
    save_ig_private_account_db(uid, acc_data)

    start_time = time.time()
    ig_priv_running[uid] = True
    ig_priv_live[uid] = {"running": True, "started": start_time}
    ig_priv_stats[uid] = {
        "user": current_user,
        "account": uid,
        "sent": 0,
        "failed": 0,
        "renamed": 0,
        "rename_failed": 0,
        "running": True,
        "uptime": 0,
        "uptime_str": "00:00:00",
        "started": start_time
    }
    threading.Thread(target=ig_private_api_worker, args=(uid,), daemon=True).start()
    log_ig_priv_terminal(uid, f"✨ Private API Bot #{uid} ({mode_type.upper()}) deployed and live engine started!", "SUCCESS")
    return jsonify({"status": "ok", "uid": uid, "target_name": target_name or f"PrivateBot_{uid}"})

@app.route("/ig_priv_start", methods=["POST"])
def ig_priv_start():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("ig_private_accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid", "message": "Account not found!"})

    if ig_priv_running.get(uid):
        return jsonify({"status": "already_running"})

    ig_priv_running[uid] = True
    start_time = time.time()
    ig_priv_live[uid] = {"running": True, "started": start_time}
    if uid not in ig_priv_stats:
        ig_priv_stats[uid] = {"user": get_current_user(), "account": uid, "sent": 0, "failed": 0, "renamed": 0, "rename_failed": 0}
    ig_priv_stats[uid]["running"] = True
    ig_priv_stats[uid]["uptime"] = 0
    ig_priv_stats[uid]["uptime_str"] = "00:00:00"
    ig_priv_stats[uid]["started"] = start_time

    threading.Thread(target=ig_private_api_worker, args=(uid,), daemon=True).start()
    return jsonify({"status": "started"})

@app.route("/ig_priv_stop", methods=["POST"])
def ig_priv_stop():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    uid = str(request.json.get("uid"))
    ig_priv_running[uid] = False
    if uid in ig_priv_live:
        ig_priv_live[uid]["running"] = False
    if uid in ig_priv_stats:
        ig_priv_stats[uid]["running"] = False
    log_ig_priv_terminal(uid, "Stop signal received.", "WARN")
    return jsonify({"status": "stopped"})

@app.route("/ig_priv_edit_account", methods=["POST"])
def ig_priv_edit_account():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("ig_private_accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid"})

    acc_owner = str(acc.get("owner", "")).strip().lower()
    cur_user = str(get_current_user()).strip().lower()
    if not is_owner() and acc_owner != cur_user:
        return jsonify({"status": "denied"}), 403

    acc["mode_type"] = str(request.json.get("mode_type", acc.get("mode_type", "multi"))).lower().strip()
    acc["target_name"] = request.json.get("target_name", acc.get("target_name", "")).strip()
    acc["prefix"] = request.json.get("prefix", acc.get("prefix", "")).strip()
    acc["repeat_count"] = int(request.json.get("repeat_count", acc.get("repeat_count", 15 if acc["mode_type"] == "single" else 1)))
    acc["delay"] = float(request.json.get("delay", acc.get("delay", 2.0)))

    raw_groups = request.json.get("group_names", "")
    if isinstance(raw_groups, str):
        acc["group_names"] = [g.strip() for g in re.split(r"[,;\n\r]+", raw_groups) if g.strip()]
    elif isinstance(raw_groups, list):
        acc["group_names"] = [str(g).strip() for g in raw_groups if str(g).strip()]

    raw_messages = request.json.get("messages", "")
    if isinstance(raw_messages, str):
        acc["messages"] = [m.strip() for m in raw_messages.replace("\r", "").split("\n") if m.strip()]
    elif isinstance(raw_messages, list):
        acc["messages"] = [str(m).strip() for m in raw_messages if str(m).strip()]

    raw_nc = request.json.get("nc_names", "")
    if isinstance(raw_nc, str):
        acc["nc_names"] = [n.strip() for n in raw_nc.replace("\r", "").split("\n") if n.strip()]
    elif isinstance(raw_nc, list):
        acc["nc_names"] = [str(n).strip() for n in raw_nc if str(n).strip()]

    acc["header_text"] = str(request.json.get("header_text", acc.get("header_text", "👑 SPAM BY KING 👑"))).strip()
    acc["footer_text"] = str(request.json.get("footer_text", acc.get("footer_text", "👑 SCRIPT BY SERVER GOD CLAN 👑"))).strip()
    acc["space_lines"] = int(request.json.get("space_lines", acc.get("space_lines", 35)))

    save_ig_private_account_db(uid, acc)
    log_ig_priv_terminal(uid, f"💾 Private API Bot #{uid} updated in database!", "INFO")
    return jsonify({"status": "ok"})

@app.route("/ig_priv_delete_account", methods=["POST"])
def ig_priv_delete_account():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("ig_private_accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid"})

    acc_owner = str(acc.get("owner", "")).strip().lower()
    cur_user = str(get_current_user()).strip().lower()
    if not is_owner() and acc_owner != cur_user:
        return jsonify({"status": "denied"}), 403

    ig_priv_running[uid] = False
    delete_ig_private_account_db(uid)
    if uid in ig_priv_live:
        del ig_priv_live[uid]
    if uid in ig_priv_stats:
        del ig_priv_stats[uid]
    log_ig_priv_terminal(uid, f"🗑️ Private API Bot #{uid} deleted.", "WARN")
    return jsonify({"status": "ok"})

@app.route("/ig_priv_status")
def ig_priv_status():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    full_db = get_full_db()
    priv_accounts = full_db.get("ig_private_accounts", {})
    accounts = {}
    visible = {}
    me = str(get_current_user()).strip().lower()

    if is_owner():
        for uid, acc in priv_accounts.items():
            acc_copy = dict(acc)
            acc_copy["admin_name"] = get_user_display_name(acc.get("owner", ""))
            acc_copy["system_owner"] = "SERVER GOD CLAN KING"
            accounts[uid] = acc_copy
            if uid not in ig_priv_stats:
                ig_priv_stats[uid] = {"user": acc.get("owner", ""), "account": uid, "sent": 0, "failed": 0, "renamed": 0, "rename_failed": 0, "running": False, "uptime": 0, "uptime_str": "00:00:00"}
            visible[uid] = ig_priv_stats[uid]
    else:
        for uid, acc in priv_accounts.items():
            acc_owner = str(acc.get("owner", "")).strip().lower()
            if acc_owner == me or me in acc_owner or acc_owner in me:
                acc_copy = dict(acc)
                acc_copy["admin_name"] = get_user_display_name(acc.get("owner", ""))
                acc_copy["system_owner"] = "SERVER GOD CLAN KING"
                accounts[uid] = acc_copy
                if uid not in ig_priv_stats:
                    ig_priv_stats[uid] = {"user": acc.get("owner", ""), "account": uid, "sent": 0, "failed": 0, "renamed": 0, "rename_failed": 0, "running": False, "uptime": 0, "uptime_str": "00:00:00"}
                visible[uid] = ig_priv_stats[uid]

    for uid, s in visible.items():
        uid_str = str(uid)
        live_info = ig_priv_live.get(uid) or ig_priv_live.get(uid_str)
        if live_info and live_info.get("running") and live_info.get("started"):
            s["running"] = True
            elapsed = int(time.time() - live_info["started"])
            s["uptime"] = elapsed
            s["uptime_str"] = format_uptime(elapsed)
            s["started"] = live_info["started"]
        else:
            s["running"] = False
            s["uptime"] = 0
            s["uptime_str"] = "00:00:00"

    if is_owner():
        ret_logs = ig_priv_terminal_logs
    else:
        user_uids = set(str(k) for k in accounts.keys())
        user_uids.add("AUTH")
        ret_logs = [l for l in ig_priv_terminal_logs if str(l.get("uid")) in user_uids]

    return jsonify({"accounts": accounts, "stats": visible, "terminal_logs": ret_logs})

@app.route("/add_account", methods=["POST"])
def add_account():
    if not is_authenticated():
        log_ig_terminal("AUTH", "Login required to add account.", "ERROR")
        return jsonify({"status": "login_required"}), 401

    data = request.json or {}
    raw_session = data.get("sessionid", "").strip()
    sessionid = raw_session
    csrftoken = data.get("csrftoken", "").strip()

    # Auto-extract sessionid and csrftoken if full cookie string was pasted
    if ";" in sessionid or "=" in sessionid:
        for part in sessionid.split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                if k.strip().lower() == "sessionid":
                    sessionid = v.strip()
                elif k.strip().lower() == "csrftoken" and not csrftoken:
                    csrftoken = v.strip()

    if "%3A" in sessionid or "%3a" in sessionid:
        sessionid = urllib.parse.unquote(sessionid).strip()
    if sessionid.lower().startswith("sessionid="):
        sessionid = sessionid[10:].strip()

    opponent = data.get("opponent", "").strip() or data.get("target", "").strip() or ""
    header_text = data.get("header_text", "").strip() or "👑 SPAM BY KING 👑"
    footer_text = data.get("footer_text", "").strip() or "👑 SCRIPT BY SERVER GOD CLAN 👑"
    space_lines = int(data.get("space_lines", 35))
    use_long_format = bool(data.get("use_long_format", True))
    max_groups = int(data.get("max_groups", 150))
    delay = float(data.get("delay", 2.0))
    cycle_delay = int(data.get("cycle_delay", 10))

    if not sessionid:
        return jsonify({"status": "error", "message": "Session ID is required!"}), 400

    raw_messages = data.get("messages", "") or data.get("target_messages", "")
    if isinstance(raw_messages, str):
        messages = [m.strip() for m in raw_messages.replace(",", "\n").replace("\r", "").split("\n") if m.strip()]
    elif isinstance(raw_messages, list):
        messages = [str(m).strip() for m in raw_messages if str(m).strip()]
    else:
        messages = []

    raw_renames = data.get("renames", "") or data.get("target_renames", "") or data.get("gc_name", "")
    if isinstance(raw_renames, str):
        renames = [r.strip() for r in raw_renames.replace(",", "\n").replace("\r", "").split("\n") if r.strip()]
    elif isinstance(raw_renames, list):
        renames = [str(r).strip() for r in raw_renames if str(r).strip()]
    else:
        renames = []

    # Any manually provided links from add form
    raw_links = data.get("gc_links", "")
    if isinstance(raw_links, str):
        gc_links = [l.strip() for l in raw_links.replace("\r", "").split("\n") if l.strip().startswith("http")]
    elif isinstance(raw_links, list):
        gc_links = [str(l).strip() for l in raw_links if str(l).strip().startswith("http")]
    else:
        gc_links = []

    display_target = opponent or "Custom / Manual"
    log_ig_terminal("AUTH", f"📥 Received Multi-GC Registration for Target(s) '{display_target}'...", "INFO")

    uid = next_ig_uid()
    current_user = get_current_user()

    if not gc_links:
        log_ig_terminal("AUTH", f"🔍 Auto-scraping initial group chat links for Bot #{uid}...", "INFO")
        try:
            scraped = scrape_instagram_groups(sessionid, csrftoken, max_groups=max_groups, log_fn=lambda m, l: log_ig_terminal(uid, m, l))
            if scraped:
                gc_links = scraped[:max_groups]
                log_ig_terminal(uid, f"✅ Auto-scraped {len(gc_links)} group chat links on registration!", "SUCCESS")
        except Exception as e_sc:
            log_ig_terminal(uid, f"⚠️ Auto-scrape notice: {e_sc}", "WARN")

    acc_data = {
        "uid": uid,
        "name": f"Multi-GC Bot #{uid}" + (f" ({opponent})" if opponent else ""),
        "username": opponent or f"MultiGC_{uid}",
        "sessionid": sessionid,
        "csrftoken": csrftoken,
        "opponent": opponent,
        "header_text": header_text,
        "footer_text": footer_text,
        "space_lines": space_lines,
        "use_long_format": use_long_format,
        "messages": messages,
        "renames": renames,
        "max_groups": max_groups,
        "delay": delay,
        "cycle_delay": cycle_delay,
        "gc_links": gc_links[:max_groups],
        "owner": current_user,
        "admin_name": get_user_display_name(current_user),
        "system_owner": "SERVER GOD CLAN KING",
        "createdAt": str(datetime.utcnow())
    }
    save_ig_account_db(uid, acc_data)

    ig_running[uid] = False
    ig_stats[uid] = {
        "user": current_user,
        "account": uid,
        "sent": 0,
        "failed": 0,
        "renamed": 0,
        "rename_failed": 0,
        "running": False,
        "uptime": 0,
        "uptime_str": "00:00:00",
        "started": None
    }
    ig_live[uid] = {"running": False, "started": None}
    log_ig_terminal(uid, f"✨ Multi-GC Account #{uid} added and saved in MongoDB!", "SUCCESS")
    return jsonify({"status": "ok", "uid": uid, "username": opponent or f"MultiGC_{uid}", "gc_links": gc_links})

@app.route("/start", methods=["POST"])
def start_bot():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid", "message": "Account not found in database!"})

    if ig_running.get(uid):
        return jsonify({"status": "already_running"})

    ig_running[uid] = True
    start_time = time.time()
    ig_live[uid] = {"running": True, "started": start_time}
    if uid not in ig_stats:
        ig_stats[uid] = {"user": get_current_user(), "account": uid, "sent": 0, "failed": 0, "renamed": 0, "rename_failed": 0}
    ig_stats[uid]["running"] = True
    ig_stats[uid]["uptime"] = 0
    ig_stats[uid]["uptime_str"] = "00:00:00"
    ig_stats[uid]["started"] = start_time

    threading.Thread(target=multi_gc_playwright_worker, args=(uid,), daemon=True).start()
    return jsonify({"status": "started"})

@app.route("/stop", methods=["POST"])
def stop_bot():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    uid = str(request.json.get("uid"))
    ig_running[uid] = False
    if uid in ig_live:
        ig_live[uid]["running"] = False
    if uid in ig_stats:
        ig_stats[uid]["running"] = False
    log_ig_terminal(uid, "Stop signal received.", "WARN")
    return jsonify({"status": "stopped"})

@app.route("/edit_account", methods=["POST"])
def edit_account():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid"})

    acc_owner = str(acc.get("owner", "")).strip().lower()
    cur_user = str(get_current_user()).strip().lower()
    if not is_owner() and acc_owner != cur_user:
        return jsonify({"status": "denied"}), 403

    acc["opponent"] = request.json.get("opponent", acc.get("opponent", "")).strip()
    acc["header_text"] = request.json.get("header_text", acc.get("header_text", "👑 SPAM BY KING 👑")).strip()
    acc["footer_text"] = request.json.get("footer_text", acc.get("footer_text", "👑 SCRIPT BY SERVER GOD CLAN 👑")).strip()
    acc["space_lines"] = int(request.json.get("space_lines", acc.get("space_lines", 35)))
    acc["use_long_format"] = bool(request.json.get("use_long_format", acc.get("use_long_format", True)))
    acc["max_groups"] = int(request.json.get("max_groups", acc.get("max_groups", 150)))
    delay_val = request.json.get("delay")
    if delay_val is not None:
        try:
            acc["delay"] = float(delay_val)
        except Exception:
            pass
    cycle_delay_val = request.json.get("cycle_delay")
    if cycle_delay_val is not None:
        try:
            acc["cycle_delay"] = int(cycle_delay_val)
        except Exception:
            pass

    raw_messages = request.json.get("messages", "")
    if isinstance(raw_messages, str):
        acc["messages"] = [m.strip() for m in raw_messages.replace(",", "\n").replace("\r", "").split("\n") if m.strip()]
    elif isinstance(raw_messages, list):
        acc["messages"] = [str(m).strip() for m in raw_messages if str(m).strip()]

    raw_renames = request.json.get("renames", "") or request.json.get("gc_name", "")
    if isinstance(raw_renames, str):
        acc["renames"] = [r.strip() for r in raw_renames.replace(",", "\n").replace("\r", "").split("\n") if r.strip()]
    elif isinstance(raw_renames, list):
        acc["renames"] = [str(r).strip() for r in raw_renames if str(r).strip()]

    # If user provided custom GC links manually in edit
    raw_links = request.json.get("gc_links", "")
    if raw_links is not None:
        if isinstance(raw_links, str):
            acc["gc_links"] = [l.strip() for l in raw_links.replace("\r", "").split("\n") if l.strip().startswith("http")][:acc.get("max_groups", 150)]
        elif isinstance(raw_links, list):
            acc["gc_links"] = [str(l).strip() for l in raw_links if str(l).strip().startswith("http")][:acc.get("max_groups", 150)]

    save_ig_account_db(uid, acc)
    log_ig_terminal(uid, "Multi-GC Account Configuration updated successfully.", "INFO")
    return jsonify({"status": "ok"})

@app.route("/delete_account", methods=["POST"])
def delete_account():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    uid = str(request.json.get("uid"))
    full_db = get_full_db()
    acc = full_db.get("accounts", {}).get(uid)
    if not acc:
        return jsonify({"status": "invalid"})

    acc_owner = str(acc.get("owner", "")).strip().lower()
    cur_user = str(get_current_user()).strip().lower()
    if not is_owner() and acc_owner != cur_user:
        return jsonify({"status": "denied"}), 403

    ig_running.pop(uid, None)
    ig_clients.pop(uid, None)
    ig_stats.pop(uid, None)
    ig_live.pop(uid, None)

    delete_ig_account_db(uid)
    log_ig_terminal(uid, "Account deleted from database.", "WARN")
    return jsonify({"status": "ok"})

@app.route("/scrape_links", methods=["POST"])
@app.route("/ig_scrape_links", methods=["POST"])
def ig_scrape_links():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    
    uid = str(request.json.get("uid", "")).strip()
    sessionid = request.json.get("sessionid", "").strip()
    csrftoken = request.json.get("csrftoken", "").strip()
    max_groups = int(request.json.get("max_groups") or 150)

    full_db = get_full_db()
    acc = full_db.get("accounts", {}).get(uid, {}) if uid else {}
    if acc:
        if not sessionid:
            sessionid = acc.get("sessionid", "")
        if not csrftoken:
            csrftoken = acc.get("csrftoken", "")
        if "max_groups" in request.json and request.json["max_groups"]:
            max_groups = int(request.json["max_groups"])
        elif acc.get("max_groups"):
            max_groups = int(acc.get("max_groups"))

    if not sessionid:
        return jsonify({"status": "error", "message": "Session ID is required to scrape links!"}), 400

    links = scrape_instagram_groups(sessionid, csrftoken, max_groups=max_groups, log_fn=lambda m, l: log_ig_terminal(uid or "AUTH", m, l))
    links = links[:max_groups]

    if acc and uid:
        acc["gc_links"] = links
        acc["max_groups"] = max_groups
        save_ig_account_db(uid, acc)

    return jsonify({"status": "ok", "links": links, "count": len(links)})

@app.route("/api/ig/chatinfo", methods=["POST"])
def ig_chatinfo_api():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    
    uid = str(request.json.get("uid", "")).strip()
    target_link = str(request.json.get("link", "")).strip()
    full_db = get_full_db()
    acc = full_db.get("accounts", {}).get(uid, {}) if uid else {}
    
    sessionid = acc.get("sessionid", "")
    csrftoken = acc.get("csrftoken", "")
    if not sessionid:
        return jsonify({"status": "error", "message": "Valid Instagram sessionid required"}), 400

    raw_auth = f"sessionid={sessionid}; csrftoken={csrftoken}" if csrftoken else sessionid
    client = InstaUnifiedClient(auth_input=raw_auth)
    thread_id = None
    if "direct/t/" in target_link:
        thread_id = target_link.split("direct/t/")[1].split("/")[0].split("?")[0].strip()
    elif target_link.isdigit():
        thread_id = target_link

    if not thread_id:
        return jsonify({"status": "error", "message": "Invalid thread ID or link"}), 400

    info = client.get_thread_info(thread_id)
    if info:
        return jsonify({"status": "ok", "thread_id": thread_id, "title": info.get("title", "Instagram Group"), "users_count": len(info.get("users", []))})
    return jsonify({"status": "ok", "thread_id": thread_id, "title": "Instagram Direct Thread", "users_count": 0})

@app.route("/api/ig/join", methods=["POST"])
def ig_join_api():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401
    
    uid = str(request.json.get("uid", "")).strip()
    invite_link = str(request.json.get("link", "")).strip()
    full_db = get_full_db()
    acc = full_db.get("accounts", {}).get(uid, {}) if uid else {}
    
    if not acc:
        return jsonify({"status": "error", "message": "Account not found"}), 404

    current_links = acc.get("gc_links", [])
    if invite_link and invite_link not in current_links:
        current_links.append(invite_link)
        acc["gc_links"] = current_links
        save_ig_account_db(uid, acc)
        return jsonify({"status": "ok", "message": "Instagram group link added successfully!", "total_links": len(current_links)})
    return jsonify({"status": "ok", "message": "Link already present", "total_links": len(current_links)})

@app.route("/status")
def status():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    full_db = get_full_db()
    accounts = {}
    visible_stats = {}
    me = str(get_current_user()).strip().lower()

    if is_owner():
        for uid, acc in full_db.get("accounts", {}).items():
            acc_copy = dict(acc)
            acc_copy["admin_name"] = get_user_display_name(acc.get("owner", ""))
            acc_copy["system_owner"] = "SERVER GOD CLAN KING"
            accounts[uid] = acc_copy
            if uid not in ig_stats:
                ig_stats[uid] = {"user": acc.get("owner", ""), "account": uid, "sent": 0, "failed": 0, "renamed": 0, "rename_failed": 0, "running": False, "uptime": 0, "uptime_str": "00:00:00"}
        visible_stats = ig_stats
        users = full_db.get("users", {})
    else:
        for uid, acc in full_db.get("accounts", {}).items():
            acc_owner = str(acc.get("owner", "")).strip().lower()
            if acc_owner == me or me in acc_owner or acc_owner in me:
                acc_copy = dict(acc)
                acc_copy["admin_name"] = get_user_display_name(acc.get("owner", ""))
                acc_copy["system_owner"] = "SERVER GOD CLAN KING"
                accounts[uid] = acc_copy
                if uid in ig_stats:
                    visible_stats[uid] = ig_stats[uid]
                else:
                    visible_stats[uid] = {"user": acc.get("owner", ""), "account": uid, "sent": 0, "failed": 0, "renamed": 0, "rename_failed": 0, "running": False, "uptime": 0, "uptime_str": "00:00:00"}
        users = {}

    for uid, s in visible_stats.items():
        uid_str = str(uid)
        live_info = ig_live.get(uid) or ig_live.get(uid_str)
        if live_info and live_info.get("running") and live_info.get("started"):
            s["running"] = True
            elapsed = int(time.time() - live_info["started"])
            s["uptime"] = elapsed
            s["uptime_str"] = format_uptime(elapsed)
            s["started"] = live_info["started"]
        else:
            s["running"] = False
            s["uptime"] = 0
            s["uptime_str"] = "00:00:00"

    if is_owner():
        ret_terminal_logs = ig_terminal_logs
    else:
        user_uids = set(str(k) for k in accounts.keys())
        user_uids.add("AUTH")
        ret_terminal_logs = [l for l in ig_terminal_logs if str(l.get("uid")) in user_uids]

    return jsonify({
        "role": session.get("role"),
        "name": session.get("name"),
        "users": users,
        "members": full_db.get("members", []),
        "accounts": accounts,
        "stats": visible_stats,
        "terminal_logs": ret_terminal_logs
    })

# ================= OWNER CONTROLS =================
@app.route("/api/owner/users/add", methods=["POST"])
def owner_add_user():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    data = request.json or {}
    name = data.get("name", "").strip()
    email = data.get("email", "").lower().strip()
    phone = data.get("phone", "").strip()
    password = data.get("password", "").strip()

    if not name or not email or not password:
        return jsonify({"status": "error", "message": "Name, Email and Password are required!"}), 400

    user_data = {
        "name": name,
        "email": email,
        "phone": phone or "+91 9507325677",
        "password": password,
        "role": "user",
        "status": "active",
        "lastOtpVerifiedAt": str(datetime.now()),
        "createdAt": str(datetime.now())
    }
    save_or_update_user(user_data)
    return jsonify({"status": "ok", "message": f"User '{name}' saved to MongoDB!"})

@app.route("/api/owner/users/delete", methods=["POST"])
def owner_delete_user():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    email_or_name = request.json.get("user", "").strip()
    if not email_or_name:
        return jsonify({"status": "error", "message": "User identifier required!"}), 400

    delete_user_db(email_or_name)
    return jsonify({"status": "ok", "message": f"User '{email_or_name}' deleted permanently!"})

@app.route("/api/owner/users/approve", methods=["POST"])
def owner_approve_user():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    email = request.json.get("email", "").lower().strip()
    user = find_user_by_email(email)
    if not user:
        return jsonify({"status": "error", "message": f"User '{email}' not found!"}), 404

    user["status"] = "active"
    save_or_update_user(user)

    # Send Approval notification to user
    try:
        subject = "🎉 Account Approved! Welcome to SERVER GOD CLAN"
        html = f"""
        <div style="background:#0f172a;color:#ffffff;padding:25px;border-radius:12px;font-family:Arial,sans-serif;text-align:center;">
            <h2 style="color:#22c55e;">👑 ACCOUNT APPROVED!</h2>
            <p>Hello <b>{user.get('name', 'User')}</b>, your registration request has been approved by the Platform Owner.</p>
            <p>You can now sign in to your dashboard and access all tools.</p>
            <a href="https://servergodclan.com/mode" style="background:#3b82f6;color:#ffffff;padding:10px 20px;border-radius:6px;text-decoration:none;display:inline-block;margin-top:15px;">Login to Dashboard</a>
        </div>
        """
        send_email_async(email, subject, html)
    except Exception:
        pass

    return jsonify({"status": "ok", "message": f"✅ User '{email}' APPROVED successfully! Account is now ACTIVE."})

@app.route("/api/owner/users/reject", methods=["POST"])
def owner_reject_user():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    email = request.json.get("email", "").lower().strip()
    user = find_user_by_email(email)
    if not user:
        return jsonify({"status": "error", "message": f"User '{email}' not found!"}), 404

    user["status"] = "rejected"
    save_or_update_user(user)

    return jsonify({"status": "ok", "message": f"❌ User '{email}' REJECTED and blocked from accessing the system."})

@app.route("/api/owner/users/toggle_status", methods=["POST"])
def owner_toggle_user_status():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    email = request.json.get("email", "").lower().strip()
    new_status = request.json.get("status", "active")
    user = find_user_by_email(email)
    if not user:
        return jsonify({"status": "error", "message": "User not found!"}), 400

    user["status"] = new_status
    save_or_update_user(user)
    return jsonify({"status": "ok", "message": f"Status updated to '{new_status}'!"})

@app.route("/api/owner/users/change_password", methods=["POST"])
def owner_change_user_password():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    data = request.json or {}
    email = data.get("email", "").lower().strip()
    new_pass = data.get("password", "").strip()
    if not email or not new_pass:
        return jsonify({"status": "error", "message": "Email and new password are required!"}), 400

    user = find_user_by_email(email)
    if not user:
        return jsonify({"status": "error", "message": "User not found in MongoDB!"}), 404

    user["password"] = new_pass
    save_or_update_user(user)
    return jsonify({"status": "ok", "message": f"Password for '{email}' updated successfully!"})

@app.route("/api/owner/change_credentials", methods=["POST"])
def owner_change_credentials():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    data = request.json or {}
    new_user = str(data.get("username", "")).strip()
    new_pass = str(data.get("password", "")).strip()
    new_name = str(data.get("name", "")).strip() or "PLATFORM OWNER"
    new_email = str(data.get("email", "")).strip()

    if not new_user or not new_pass:
        return jsonify({"status": "error", "message": "Owner Username and Password are required!"}), 400

    creds = {
        "username": new_user,
        "password": new_pass,
        "name": new_name,
        "email": new_email
    }
    save_owner_creds(creds)
    session["user"] = new_user
    session["name"] = new_name
    return jsonify({"status": "ok", "message": "Owner Username & Passcode updated successfully in MongoDB Atlas!"})

@app.route("/api/owner/users/edit", methods=["POST"])
def owner_edit_user():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    data = request.json or {}
    old_email = str(data.get("old_email", "")).lower().strip()
    new_name = str(data.get("name", "")).strip()
    new_email = str(data.get("email", "")).lower().strip()
    new_phone = str(data.get("phone", "")).strip()
    new_password = str(data.get("password", "")).strip()
    new_status = str(data.get("status", "active")).strip()

    if not old_email:
        return jsonify({"status": "error", "message": "Target user email is required!"}), 400

    user = find_user_by_email(old_email)
    if not user:
        return jsonify({"status": "error", "message": f"User '{old_email}' not found in MongoDB!"}), 404

    # Update fields
    if new_name: user["name"] = new_name
    if new_phone: user["phone"] = new_phone
    if new_password: user["password"] = new_password
    if new_status: user["status"] = new_status

    # If email changed, migrate database keys and bot ownership
    if new_email and new_email != old_email:
        if new_email in cache_db["users"] and new_email != old_email:
            return jsonify({"status": "error", "message": f"Email '{new_email}' is already in use by another user!"}), 400

        user["email"] = new_email
        cache_db["users"].pop(old_email, None)
        cache_db["users"][new_email] = user

        # Migrate bot ownership in cache and MongoDB
        for k, acc in cache_db.get("accounts", {}).items():
            if str(acc.get("owner", "")).lower().strip() == old_email:
                acc["owner"] = new_email
                acc["admin_name"] = new_name or acc.get("admin_name")
                save_ig_account_db(k, acc)
        for k, acc in cache_db.get("gc_accounts", {}).items():
            if str(acc.get("owner", "")).lower().strip() == old_email:
                acc["owner"] = new_email
                acc["admin_name"] = new_name or acc.get("admin_name")
                save_gc_account_db(k, acc)

        if mongo_connected and mongo_db is not None:
            try:
                mongo_db["users"].delete_one({"email": old_email})
                mongo_db["users"].update_one({"email": new_email}, {"$set": user}, upsert=True)
                mongo_db["ig_accounts"].update_many({"owner": old_email}, {"$set": {"owner": new_email}})
                mongo_db["ig_gc_accounts"].update_many({"owner": old_email}, {"$set": {"owner": new_email}})
                mongo_db["ig_private_accounts"].update_many({"owner": old_email}, {"$set": {"owner": new_email}})
            except Exception as ex:
                print(f"[MONGODB USER MIGRATE ERROR]: {ex}")
    else:
        save_or_update_user(user)

    return jsonify({"status": "ok", "message": "User details updated successfully in MongoDB Atlas!"})

@app.route("/api/user/profile/update", methods=["POST"])
def user_profile_update():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    if is_owner():
        data = request.json or {}
        new_name = str(data.get("name", "")).strip()
        new_pass = str(data.get("password", "")).strip()
        creds = get_owner_creds()
        if new_name: creds["name"] = new_name
        if new_pass: creds["password"] = new_pass
        save_owner_creds(creds)
        session["name"] = creds["name"]
        return jsonify({"status": "ok", "message": "Owner profile updated successfully!"})

    current_email = str(get_current_user()).lower().strip()
    user = find_user_by_email(current_email)
    if not user:
        return jsonify({"status": "error", "message": "User session expired or not found!"}), 404

    data = request.json or {}
    new_name = str(data.get("name", "")).strip()
    new_email = str(data.get("email", "")).lower().strip()
    new_phone = str(data.get("phone", "")).strip()
    new_password = str(data.get("password", "")).strip()
    if "two_factor" in data:
        user["two_factor"] = bool(data["two_factor"])

    if new_name:
        user["name"] = new_name
        session["name"] = new_name
    if new_phone:
        user["phone"] = new_phone
    if new_password:
        user["password"] = new_password

    if new_email and new_email != current_email:
        if new_email in cache_db["users"] and new_email != current_email:
            return jsonify({"status": "error", "message": f"Email '{new_email}' is already registered by another user!"}), 400

        user["email"] = new_email
        cache_db["users"].pop(current_email, None)
        cache_db["users"][new_email] = user
        session["user"] = new_email

        # Update bot ownership
        for k, acc in cache_db.get("accounts", {}).items():
            if str(acc.get("owner", "")).lower().strip() == current_email:
                acc["owner"] = new_email
                acc["admin_name"] = new_name or acc.get("admin_name")
                save_ig_account_db(k, acc)
        for k, acc in cache_db.get("gc_accounts", {}).items():
            if str(acc.get("owner", "")).lower().strip() == current_email:
                acc["owner"] = new_email
                acc["admin_name"] = new_name or acc.get("admin_name")
                save_gc_account_db(k, acc)

        if mongo_connected and mongo_db is not None:
            try:
                mongo_db["users"].delete_one({"email": current_email})
                mongo_db["users"].update_one({"email": new_email}, {"$set": user}, upsert=True)
                mongo_db["ig_accounts"].update_many({"owner": current_email}, {"$set": {"owner": new_email}})
                mongo_db["ig_gc_accounts"].update_many({"owner": current_email}, {"$set": {"owner": new_email}})
                mongo_db["ig_private_accounts"].update_many({"owner": current_email}, {"$set": {"owner": new_email}})
            except Exception:
                pass
    else:
        save_or_update_user(user)

    return jsonify({"status": "ok", "message": "Profile, security and 2FA settings updated successfully!"})

@app.route("/api/user/profile", methods=["GET"])
def get_user_profile():
    if not is_authenticated():
        return jsonify({"status": "login_required"}), 401

    if is_owner():
        creds = get_owner_creds()
        return jsonify({
            "status": "ok",
            "role": "owner",
            "name": creds.get("name", session.get("name", "PLATFORM OWNER")),
            "username": creds.get("username", "OWNER"),
            "email": creds.get("email", os.getenv("GMAIL_USER", "")),
            "phone": creds.get("phone", ""),
            "two_factor": True
        })

    user = find_user_by_email(get_current_user())
    if not user:
        return jsonify({
            "status": "ok",
            "role": "user",
            "name": session.get("name", "User"),
            "email": session.get("user", ""),
            "phone": "",
            "two_factor": True
        })

    return jsonify({
        "status": "ok",
        "role": "user",
        "name": user.get("name", session.get("name")),
        "email": user.get("email", session.get("user")),
        "phone": user.get("phone", ""),
        "status": user.get("status", "active"),
        "two_factor": user.get("two_factor", True)
    })

@app.route("/api/owner/members/update", methods=["POST"])
def owner_update_members():
    if not is_authenticated() or not is_owner():
        return jsonify({"status": "denied"}), 403

    members = request.json.get("members", [])
    save_members_db(members)
    return jsonify({"status": "ok", "message": "Clan members updated in MongoDB!"})

@app.route("/add_user", methods=["POST"])
def legacy_add_user():
    return owner_add_user()

@app.route("/delete_user", methods=["POST"])
def legacy_delete_user():
    return owner_delete_user()

@app.route("/update_members", methods=["POST"])
def legacy_update_members():
    return owner_update_members()

# ================= RUNNER =================
if __name__ == "__main__":
    port = int(os.getenv("PORT", 10000))
    print(f"[SERVER GOD CLAN] Running Instagram Master on http://0.0.0.0:{port}")
    app.run(host="0.0.0.0", port=port, debug=False)