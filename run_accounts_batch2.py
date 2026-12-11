#!/usr/bin/env python3
"""ChatGPT account factory runner - Batch 2 (Omid structure 2026-12-11).

- Persistent browser profile: ./profile-batch2/
- Output directory: ./accounts-batch2/
- Passwords: Atomic from Hermes vault; ChatGPT per-account generated and saved to Hermes vault.
"""
import asyncio, json, re, secrets, string, sys, time
from pathlib import Path

sys.path.insert(0, "/root/.hermes/hermes-agent")
from agent.vault_store import get_vault_store  # noqa: E402

BASE_ID = os.environ.get("ATOMICMAIL_USER", "example@atomicmail.io")
HANDLE = os.environ.get("GPT_VAULT_HANDLE", "")
ROOT = Path(os.environ.get("GPT_OUT_DIR", "out"))
def get_profile_dir(email):
    slug = email.split("@")[0].replace(".", "-")
    return Path(f"./profiles/{slug}")

PROFILE_DIR = Path(os.environ.get("GPT_PROFILE_ROOT", "profiles")) / BASE_ID.split("@")[0].replace(".", "-")  # fallback for atomicmail login
PROGRESS_LOG = ROOT / "PROGRESS.log"
POOL_JSON = ROOT / "pool.json"

VARIANTS = [
    "example1@example.com",
    "example2@example.com",
    "example3@example.com",
    "example4@example.com",
    "example5@example.com",
]
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/140.0.0.0 Safari/537.36")

BIRTH_YEAR = "1991"   # 35 in 2026
AGE_VAL = "35"
IRANIAN_NAMES = ["امیر رضایی", "سارا احمدی", "فاطمه کریمی", "مریم حسینی", "رضا محمدی"]
_name_i = {"n": 0}
def next_iranian_name():
    n = IRANIAN_NAMES[_name_i["n"] % len(IRANIAN_NAMES)]; _name_i["n"] += 1; return n

def gen_pw(n=18):
    alpha = string.ascii_letters
    return "".join(secrets.choice(alpha) for _ in range(n-3)) + "9!x"

def slug(email):
    return email.split("@")[0].replace(".", "-")

def log_progress(msg):
    ROOT.mkdir(parents=True, exist_ok=True)
    line = f"[{time.strftime('%Y-%m-%dT%H:%M:%S')}] {msg}\n"
    print(line.strip(), flush=True)
    with open(PROGRESS_LOG, "a") as f:
        f.write(line)

def update_pool_registry(email, storage_state_path):
    try:
        if POOL_JSON.exists():
            data = json.loads(POOL_JSON.read_text())
            accounts = data.get("accounts", [])
            found = False
            for acc in accounts:
                if acc.get("email") == email:
                    acc["status"] = "healthy"
                    acc["storage_state"] = str(storage_state_path)
                    found = True
                    break
            if not found:
                accounts.append({
                    "email": email,
                    "batch": 2,
                    "storage_state": str(storage_state_path),
                    "profile_dir": str(get_profile_dir(email)),
                    "status": "healthy",
                    "last_limit_at": None,
                    "cooldown_until": None
                })
            tmp = POOL_JSON.with_suffix(".json.tmp"); tmp.write_text(json.dumps({"accounts": accounts}, ensure_ascii=False, indent=1)); tmp.replace(POOL_JSON)
    except Exception as e:
        log_progress(f"Failed to update pool registry: {e}")

async def wait_inputs(page, timeout_s=90):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            n = await page.evaluate("document.querySelectorAll('input').length")
        except Exception:
            n = 0
        if n > 0:
            return True
        await page.wait_for_timeout(2000)
    return False

async def try_click_turnstile(page):
    """Click Cloudflare Turnstile checkbox if present (headed Chrome)."""
    clicked = False
    try:
        for frame in page.frames:
            u = (frame.url or "").lower()
            if "turnstile" in u or "challenges.cloudflare" in u:
                try:
                    cb = frame.get_by_role("checkbox").first
                    if await cb.count():
                        await cb.click(timeout=3000); clicked = True
                        log_progress("turnstile: clicked checkbox (frame role)")
                        continue
                except Exception:
                    pass
                try:
                    el = await frame.frame_element()
                    bb = await el.bounding_box()
                    if bb:
                        await page.mouse.click(bb["x"] + 28, bb["y"] + bb["height"] / 2)
                        clicked = True
                        log_progress(f"turnstile: clicked at frame bbox {bb}")
                except Exception as e:
                    log_progress(f"turnstile frame click fail: {e}")
    except Exception:
        pass
    if not clicked:
        try:
            loc = page.get_by_text("Verify you are human")
            if await loc.count():
                bb = await loc.first.bounding_box()
                if bb:
                    await page.mouse.click(bb["x"] - 32, bb["y"] + bb["height"] / 2)
                    clicked = True
                    log_progress("turnstile: clicked left of label")
        except Exception:
            pass
    return clicked

async def wait_email_form(page, timeout_s=180):
    t0 = time.time()
    last_click = 0
    while time.time() - t0 < timeout_s:
        loc = page.locator("input[type=email]")
        try:
            if await loc.count() and await loc.first.is_visible():
                return True
        except Exception:
            pass
        if time.time() - last_click > 10:
            if await try_click_turnstile(page):
                last_click = time.time()
        await page.wait_for_timeout(3000)
    return False

async def body_text(page):
    try:
        return await page.inner_text("body")
    except Exception:
        return ""

async def atomic_login(page, pw):
    """Two-step sign-in to Atomic mail."""
    for attempt in range(3):
        try:
            await page.goto("https://atomicmail.io/app/auth/sign-in", wait_until="commit", timeout=45000)
            break
        except Exception as e:
            log_progress(f"atomic goto attempt {attempt} failed: {e}")
            await page.wait_for_timeout(5000)
    else:
        return False
    ok = await wait_inputs(page, 90)
    log_progress(f"atomic inputs ready: {ok}")
    if not ok:
        return False
    await page.fill("input[name=username]", BASE_ID)
    await page.get_by_role("button", name="Submit").click()
    await page.wait_for_timeout(3000)
    pw_field = page.locator("input[type=password]")
    await pw_field.wait_for(state="visible", timeout=30000)
    await pw_field.fill(pw)
    await page.get_by_role("button", name="Sign In").click()
    for _ in range(15):
        await page.wait_for_timeout(2000)
        if "sign-in" not in page.url:
            break
        t = await body_text(page)
        if "Incorrect" in t:
            log_progress("ATOMIC LOGIN FAILED: incorrect credentials")
            return False
    log_progress(f"atomic url: {page.url}")
    return "mailbox" in page.url or "sign-in" not in page.url

async def atomic_snapshot_codes(mail_page):
    """Codes visible in the *open* message body (authoritative)."""
    try:
        rows = await mail_page.evaluate("""()=>{
          const out=[];
          document.querySelectorAll('div,p,span').forEach(e=>{
            const s=(e.innerText||'').trim();
            if(s.length>10 && s.length<3000 && /verification code/i.test(s) && r"/\\d{6}/".test(s)) out.push(s);
          });
          return out.slice(0,30);
        }""")
    except Exception:
        return set()
    codes = set()
    for s in rows:
        m = re.search(r"verification code to continue:?\s*(\d{6})", s, re.I) or re.search(r"\b(\d{6})\b", s)
        if m: codes.add(m.group(1))
    return codes

async def atomic_wait_inbox(mail_page, timeout_s=60):
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        t = await body_text(mail_page)
        if "Inbox" in t and ("verification code" in t.lower() or "Security" in t or "Compose" in t):
            return True
        await mail_page.wait_for_timeout(3000)
    return False

async def atomic_find_code(mail_page, exclude=None, timeout_s=180):
    exclude = set(exclude or set())
    await atomic_wait_inbox(mail_page, 60)
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        codes = await atomic_snapshot_codes(mail_page)
        new = codes - exclude
        if new:
            code = sorted(new)[0]
            log_progress(f"code from inbox (new): {code}")
            return code
        await mail_page.wait_for_timeout(3000)
        try:
            await mail_page.keyboard.press("F5")
        except Exception:
            pass
        await atomic_wait_inbox(mail_page, 20)
    return None

async def chatgpt_signup(page, email, mail_page, account_dir: Path):
    t_start = time.time()
    await atomic_wait_inbox(mail_page, 60)
    baseline_codes = await atomic_snapshot_codes(mail_page)
    log_progress(f"baseline codes excluded for {email}: {sorted(baseline_codes)}")

    await page.goto("https://chatgpt.com/auth/login", wait_until="domcontentloaded", timeout=60000)
    ready = await wait_email_form(page, 180)
    log_progress(f"chatgpt inputs ready: {ready}")
    if not ready:
        await page.screenshot(path=str(account_dir/"shot-nolform.png"))
        return {"status": "blocked-no-form", "email": email, "seconds": int(time.time() - t_start)}

    inp = page.locator("input[type=email]").first
    await inp.fill(email)
    await page.get_by_role("button", name="Continue", exact=True).click()
    await page.wait_for_timeout(4000)
    await page.screenshot(path=str(account_dir/"shot-after-email.png"))

    pw = gen_pw()
    for step in range(14):
        txt = await body_text(page)
        low = txt.lower()

        if "too many attempts" in low or "try again later" in low:
            log_progress(f"RATE LIMITED / TOO MANY ATTEMPTS detected for {email}. Cooling down 90s...")
            await page.screenshot(path=str(account_dir/"shot-ratelimit.png"))
            await asyncio.sleep(90)
            return {"status": "too-many-attempts", "email": email, "seconds": int(time.time() - t_start)}

        code_inp = page.locator("input[name=code], input[autocomplete='one-time-code'], input[inputmode='numeric']").first
        if ("verification code" in low or "check your inbox" in low):
            log_progress("CODE step detected; waiting for code input & email message...")
            for _w in range(30):
                cc = page.locator("input[name=code], input[autocomplete='one-time-code']").first
                if await cc.count() and await cc.first.is_visible():
                    break
                await page.wait_for_timeout(2000)
            code = await atomic_find_code(mail_page, exclude=baseline_codes, timeout_s=180)
            if not code:
                return {"status": "blocked-no-code", "email": email, "password_kept_in_vault": False, "seconds": int(time.time() - t_start)}
            await code_inp.first.fill(code)
            await page.wait_for_timeout(1000)
            cont = page.get_by_role("button", name="Continue", exact=True).first
            try:
                await cont.click(timeout=5000)
            except Exception:
                await code_inp.first.press("Enter")
            await page.wait_for_timeout(6000)
            btns = page.get_by_role("button", name=re.compile(r"continue|verify", re.I))
            if await btns.count():
                await btns.first.click()
            await page.wait_for_timeout(4000)
            continue

        pw_fields = page.locator("input[type=password]")
        cnt = await pw_fields.count()
        vis = cnt and await pw_fields.first.is_visible()
        if vis:
            for i in range(cnt):
                try:
                    await pw_fields.nth(i).fill(pw)
                except Exception:
                    pass
            log_progress("PASSWORD step: filled + submitted")
            await page.wait_for_timeout(1200)
            btns = page.get_by_role("button", name=re.compile(r"continue|create|set password", re.I))
            if await btns.count():
                await btns.first.click()
            await page.wait_for_timeout(4000)
            await page.screenshot(path=str(account_dir/"shot-after-password.png"))
            
            store = get_vault_store()
            item = store.add_item(kind="login", label=f"ChatGPT Batch2 {email}",
                                  secret={"identifier_type": "email",
                                          "identifier": email,
                                          "password": pw},
                                  origin="https://chatgpt.com")
            log_progress(f"vault saved handle for {email}")
            continue

        if ("birth" in low or "full name" in low or "your name" in low or "when were you born" in low):
            log_progress("PROFILE step; filling name & birthdate...")
            vis_inputs = page.locator("input:visible, select:visible")
            n = await vis_inputs.count()
            for i in range(n):
                el = vis_inputs.nth(i)
                try:
                    meta = await el.evaluate("""e=>{
                      const wrap=e.closest('label')||e.parentElement;
                      return {name:e.name||'', ph:e.placeholder||'', al:e.getAttribute('aria-label')||'',
                              lt:wrap?(wrap.innerText||'').trim().slice(0,80):'', ty:e.type||'', tag:e.tagName};
                    }""")
                except Exception:
                    continue
                hint = (" ".join(str(meta.get(k,"")) for k in ("name","ph","al","lt"))).lower()
                val = None
                if "year" in hint:
                    val = BIRTH_YEAR
                elif "age" in hint:
                    val = AGE_VAL
                elif "month" in hint:
                    val = "01"
                elif "day" in hint:
                    val = "01"
                elif "birth" in hint or "date" in hint:
                    val = f"{BIRTH_YEAR}-01-01" if meta.get("ty") == "date" else BIRTH_YEAR
                elif "name" in hint:
                    val = next_iranian_name()
                if val is not None:
                    try:
                        if meta.get("tag") == "SELECT":
                            await el.select_option(index=1)
                        else:
                            await el.fill(val)
                    except Exception as e:
                        log_progress(f"profile fill fail {meta}: {e}")
            btns = page.get_by_role("button", name=re.compile(r"continue|create|finish|submit|agree", re.I))
            if await btns.count():
                await btns.first.click()
            await page.wait_for_timeout(5000)
            continue

        if "/api/auth/callback" in page.url or "callback" in page.url:
            log_progress("CALLBACK reached; waiting for redirect to chatgpt home...")
            for _w in range(25):
                await page.wait_for_timeout(3000)
                u = page.url
                if "/api/auth/callback" not in u and "chatgpt.com" in u.split("?")[0]:
                    break
            return {"status": "done-callback", "email": email, "url": page.url, "seconds": int(time.time() - t_start)}

        if "chatgpt.com/" in page.url and "/auth/" not in page.url:
            log_progress(f"LOGGED IN: {page.url}")
            return {"status": "done", "email": email, "url": page.url, "seconds": int(time.time() - t_start)}

        if "already" in low and ("account" in low or "exists" in low):
            return {"status": "exists", "email": email, "snippet": txt[:300], "seconds": int(time.time() - t_start)}

        await page.wait_for_timeout(4000)

    await page.screenshot(path=str(account_dir/"shot-final.png"))
    return {"status": "incomplete", "email": email, "url": page.url, "seconds": int(time.time() - t_start)}

async def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    variants = [v for v in VARIANTS if (not only or v == only)]

    store = get_vault_store()
    secret = store.resolve_secret(HANDLE)
    atomic_pw = secret.get("password") or secret.get("secret") or secret.get("value")
    if not atomic_pw:
        log_progress("FATAL: atomic password not resolved")
        return
    log_progress(f"atomic secret resolved (len={len(atomic_pw)})")

    from playwright.async_api import async_playwright
    async with async_playwright() as pw:
        # ONE persistent context per account at a time, launched on that
        # account's OWN profile dir. The Atomic mailbox session rides along
        # in each fresh profile via a one-time cookie seed from the shared
        # profile-batch2 storage (seed only; each account keeps its own dir).
        seed_state = Path("./profile-batch2-seed.json")
        for email in variants:
            adir = ROOT / slug(email)
            adir.mkdir(parents=True, exist_ok=True)
            acc_file = adir / "account.json"
            if acc_file.exists():
                try:
                    data = json.loads(acc_file.read_text())
                    if data.get("status") in ("done", "done-callback") and (adir / "storage_state.json").exists():
                        log_progress(f"Account {email} already successfully done. Skipping.")
                        update_pool_registry(email, adir / "storage_state.json")
                        continue
                except Exception:
                    pass

            log_progress(f"\n=== ACCOUNT START: {email} (own profile) ===")
            profile_dir = get_profile_dir(email)
            profile_dir.mkdir(parents=True, exist_ok=True)
            browser = await pw.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                executable_path="/usr/bin/google-chrome",
                headless=False,
                args=["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"],
                viewport={"width": 1280, "height": 900},
                user_agent=UA,
            )
            try:
                if seed_state.exists() and not (profile_dir / "Default" / "Cookies").exists():
                    try:
                        state = json.loads(seed_state.read_text())
                        if state.get("cookies"):
                            await browser.add_cookies(state["cookies"])
                            log_progress("seeded atomic cookies into fresh profile")
                    except Exception as e:
                        log_progress(f"seed inject fail: {e}")
                mail_page = browser.pages[0] if browser.pages else await browser.new_page()
                await mail_page.goto("https://atomicmail.io/app/mailbox/YOUR_MAILBOX_ID", wait_until="domcontentloaded", timeout=30000)
                await mail_page.wait_for_timeout(4000)
                t = await body_text(mail_page)
                if "sign-in" in mail_page.url or "Inbox" not in t:
                    log_progress("Atomic not logged in via persistent profile, performing atomic_login...")
                    ok = await atomic_login(mail_page, atomic_pw)
                    log_progress(f"atomic login result: {ok}")
                    if not ok:
                        continue
                    try:
                        await browser.storage_state(path=str(seed_state))
                    except Exception:
                        pass
                else:
                    log_progress("Atomic session warm and active from persistent profile.")

                page = await browser.new_page()
                try:
                    res = await chatgpt_signup(page, email, mail_page, adir)
                except Exception as e:
                    res = {"status": f"exception: {e}", "email": email}
                    try: await page.screenshot(path=str(adir/"shot-exception.png"))
                    except Exception: pass
                res["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                acc_file.write_text(json.dumps(res, ensure_ascii=False, indent=1))
                log_progress(f"RESULT for {email}: {json.dumps(res, ensure_ascii=False)}")
                if res.get("status") in ("done", "done-callback"):
                    await browser.storage_state(path=str(adir/"storage_state.json"))
                    log_progress(f"Saved storage_state.json for {email}")
                    update_pool_registry(email, adir / "storage_state.json")
                await page.close()

                if res.get("status") == "too-many-attempts":
                    log_progress("Cooling down 90s after too-many-attempts...")
                    await asyncio.sleep(90)
                    log_progress(f"Retrying variant {email} after cooldown...")
                    page = await browser.new_page()
                    try:
                        res2 = await chatgpt_signup(page, email, mail_page, adir)
                    except Exception as e:
                        res2 = {"status": f"exception: {e}", "email": email}
                    res2["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                    acc_file.write_text(json.dumps(res2, ensure_ascii=False, indent=1))
                    log_progress(f"RETRY RESULT for {email}: {json.dumps(res2, ensure_ascii=False)}")
                    if res2.get("status") in ("done", "done-callback"):
                        await browser.storage_state(path=str(adir/"storage_state.json"))
                        update_pool_registry(email, adir / "storage_state.json")
                    await page.close()
            finally:
                await browser.close()

asyncio.run(main())
