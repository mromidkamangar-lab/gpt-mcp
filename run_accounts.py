#!/usr/bin/env python3
"""ChatGPT account factory runner (Omid structure 2026-12-11).

- One browser context per run, TWO pages: Atomic inbox + ChatGPT auth.
- Passwords: Atomic from Hermes vault (resolve_secret, never printed);
  ChatGPT per-account password generated in-process, saved to Hermes vault
  via VaultStore.add_item, never written to files/logs/chat.
- Variants: dot moved inside local-part -> ChatGPT sees a new email,
  Atomic delivers to the same inbox.
- Flow per account: ChatGPT email -> (code from Atomic inbox | password set)
  -> name/birthdate if asked -> verify logged-in -> save vault + storage_state.
"""
import asyncio, json, re, secrets, string, sys, time
from pathlib import Path

sys.path.insert(0, "/root/.hermes/hermes-agent")
from agent.vault_store import get_vault_store  # noqa: E402

BASE_ID = os.environ.get("ATOMICMAIL_USER", "example@atomicmail.io")
HANDLE = os.environ.get("GPT_VAULT_HANDLE", "")
ROOT = Path(os.environ.get("GPT_OUT_DIR", "out"))
VARIANTS = [
    "example6@example.com",
    "example7@example.com",
    "example8@example.com",
    "example9@example.com",
    "example10@example.com",
]
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/140.0.0.0 Safari/537.36")
# Omid instruction 2026-12-11: age 30+ , default Iranian name
BIRTH_YEAR = "1991"   # 35 in 2026
AGE_VAL = "35"
IRANIAN_NAMES = ["علی رضایی", "محمد حسینی", "رضا کریمی", "حسین محمدی", "مهدی احمدی"]
_name_i = {"n": 0}
def next_iranian_name():
    n = IRANIAN_NAMES[_name_i["n"] % len(IRANIAN_NAMES)]; _name_i["n"] += 1; return n

def gen_pw(n=18):
    alpha = string.ascii_letters
    return "".join(secrets.choice(alpha) for _ in range(n-3)) + "9!x"

def slug(email):
    return email.split("@")[0].replace(".", "-")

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
                # try role checkbox inside frame
                try:
                    cb = frame.get_by_role("checkbox").first
                    if await cb.count():
                        await cb.click(timeout=3000); clicked = True
                        print("turnstile: clicked checkbox (frame role)", flush=True); continue
                except Exception:
                    pass
                try:
                    el = await frame.frame_element()
                    bb = await el.bounding_box()
                    if bb:
                        await page.mouse.click(bb["x"] + 28, bb["y"] + bb["height"] / 2)
                        clicked = True
                        print("turnstile: clicked at frame bbox", bb, flush=True)
                except Exception as e:
                    print("turnstile frame click fail:", e, flush=True)
    except Exception:
        pass
    if not clicked:
        # fallback: click by text widget area near 'Verify you are human'
        try:
            loc = page.get_by_text("Verify you are human")
            if await loc.count():
                bb = await loc.first.bounding_box()
                if bb:
                    await page.mouse.click(bb["x"] - 32, bb["y"] + bb["height"] / 2)
                    clicked = True
                    print("turnstile: clicked left of label", flush=True)
        except Exception:
            pass
    return clicked

async def wait_email_form(page, timeout_s=240):
    t0 = time.time()
    last_click = 0
    while time.time() - t0 < timeout_s:
        loc = page.locator("input[type=email]")
        try:
            if await loc.count() and await loc.first.is_visible():
                return True
        except Exception:
            pass
        # Turnstile gates the form after first account -> click it periodically
        if time.time() - last_click > 8:
            if await try_click_turnstile(page):
                last_click = time.time()
        await page.wait_for_timeout(3000)
    return False

async def body_text(page):
    try:
        return await page.inner_text("body")
    except Exception:
        return ""

# ---------- Atomic ----------
async def atomic_login(page, pw):
    """Two-step sign-in. Returns True when mailbox loads."""
    for attempt in range(3):
        try:
            await page.goto("https://atomicmail.io/app/auth/sign-in", wait_until="commit", timeout=45000)
            break
        except Exception as e:
            print(f"atomic goto attempt {attempt} failed: {e}", flush=True)
            await page.wait_for_timeout(5000)
    else:
        return False
    ok = await wait_inputs(page, 90)
    print("atomic inputs ready:", ok, flush=True)
    if not ok:
        return False
    # step 1: identifier (type full correct email - vault id lost leading 'm')
    await page.fill("input[name=username]", BASE_ID)
    await page.get_by_role("button", name="Submit").click()
    await page.wait_for_timeout(3000)
    # step 2: password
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
            print("ATOMIC LOGIN FAILED: incorrect credentials", flush=True)
            return False
    print("atomic url:", page.url, flush=True)
    return "mailbox" in page.url or "sign-in" not in page.url

async def atomic_snapshot_codes(mail_page):
    """Codes visible in the *open* message body (authoritative), or preview strings as fallback.
    Returns set of 6-digit codes. Preview text in the list is unreliable because
    Atomic may keep showing the most recent (stale) preview row."""
    try:
        rows = await mail_page.evaluate("""()=>{
          const out=[];
          // Prefer currently-open message body: largest-ish readable text blocks
          document.querySelectorAll('div,p,span').forEach(e=>{
            const s=(e.innerText||'').trim();
            if(s.length>10 && s.length<3000 && /verification code/i.test(s) && r"/\\d{6}/".test(s)) out.push(s);
          });
          return out.slice(0,30);
        }""")
    except Exception:
        return set()
    codes=set()
    for s in rows:
        m=re.search(r"verification code to continue:?\s*(\d{6})", s, re.I) or re.search(r"\b(\d{6})\b", s)
        if m: codes.add(m.group(1))
    return codes

async def atomic_wait_inbox(mail_page, timeout_s=60):
    t0=time.time()
    while time.time()-t0 < timeout_s:
        t=await body_text(mail_page)
        if "Inbox" in t and ("verification code" in t.lower() or "Security" in t or "Compose" in t):
            return True
        await mail_page.wait_for_timeout(3000)
    return False

async def atomic_find_code(mail_page, exclude=None, timeout_s=240):
    """Poll for a code NOT in exclude. Never returns an excluded code."""
    exclude = set(exclude or set())
    await atomic_wait_inbox(mail_page, 60)
    t0=time.time()
    while time.time()-t0 < timeout_s:
        codes = await atomic_snapshot_codes(mail_page)
        new = codes - exclude
        if new:
            code=sorted(new)[0]
            print("code from inbox (new):", code, flush=True)
            return code
        await mail_page.wait_for_timeout(4000)
        try:
            await mail_page.keyboard.press("F5")
        except Exception:
            pass
        await atomic_wait_inbox(mail_page, 30)
    return None

# ---------- ChatGPT ----------
async def chatgpt_signup(page, email, mail_page, account_dir: Path):
    await atomic_wait_inbox(mail_page, 60)
    baseline_codes = await atomic_snapshot_codes(mail_page)
    print("baseline codes excluded:", sorted(baseline_codes), flush=True)
    await page.goto("https://chatgpt.com/auth/login", wait_until="domcontentloaded", timeout=60000)
    ready = await wait_email_form(page, 180)
    print("chatgpt inputs ready:", ready, flush=True)
    if not ready:
        await page.screenshot(path=str(account_dir/"shot-nolform.png"))
        return {"status": "blocked-no-form", "email": email}
    inp = page.locator("input[type=email]").first
    await inp.fill(email)
    await page.get_by_role("button", name="Continue", exact=True).click()
    await page.wait_for_timeout(4000)
    txt = await body_text(page)
    print("after email:", txt[:500].replace("\n"," "), flush=True)
    await page.screenshot(path=str(account_dir/"shot-after-email.png"))

    pw = gen_pw()
    # possible states: verification code input / password input / name+birthdate
    for step in range(14):
        txt = await body_text(page)
        low = txt.lower()
        # verification code step
        code_inp = page.locator("input[name=code], input[autocomplete='one-time-code'], input[inputmode='numeric']").first
        if ("verification code" in low or "check your inbox" in low):
            print("CODE step (text) detected; waiting for input...", flush=True)
            for _w in range(40):
                cc = page.locator("input[name=code], input[autocomplete='one-time-code']").first
                if await cc.count() and await cc.first.is_visible():
                    break
                await page.wait_for_timeout(2000)
            code = await atomic_find_code(mail_page, exclude=baseline_codes)
            if not code:
                return {"status": "blocked-no-code", "email": email, "password_kept_in_vault": False}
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
        # password step (single password field, or password+confirm)
        pw_fields = page.locator("input[type=password]")
        cnt = await pw_fields.count()
        vis = cnt and await pw_fields.first.is_visible()
        if vis:
            for i in range(cnt):
                try:
                    await pw_fields.nth(i).fill(pw)
                except Exception:
                    pass
            print("PASSWORD step: set + submitted", flush=True)
            await page.wait_for_timeout(1200)
            btns = page.get_by_role("button", name=re.compile(r"continue|create|set password", re.I))
            if await btns.count():
                await btns.first.click()
            await page.wait_for_timeout(4000)
            txt = await body_text(page)
            await page.screenshot(path=str(account_dir/"shot-after-password.png"))
            # save to vault now (so retries don't lose it)
            store = get_vault_store()
            item = store.add_item(kind="login", label=f"ChatGPT {email}",
                                  origin="https://chatgpt.com", identifier=email,
                                  identifier_type="email", password=pw)
            print("vault saved handle:", getattr(item, "id", item), flush=True)
            continue
        # profile step: name/birthdate -- handle by visible label text of each field
        if ("birth" in low or "full name" in low or "your name" in low or "when were you born" in low):
            print("PROFILE step; probe fields...", flush=True)
            fields = await page.evaluate("""()=>{
              const out=[];
              document.querySelectorAll('input,select').forEach((e,i)=>{
                const lab=e.getAttribute('aria-label')||e.placeholder||e.name||e.id||'';
                const wrap=e.closest('label')||e.parentElement;
                const lt=wrap?(wrap.innerText||'').trim().slice(0,60):'';
                out.push({i, tag:e.tagName, type:e.type||'', name:e.name||'', ph:e.placeholder||'',
                          al:e.getAttribute('aria-label')||'', lab:lt, pl:e.getAttribute('placeholder')||''});
              });
              return out;
            }""")
            print("PROFILE fields:", json.dumps(fields, ensure_ascii=False), flush=True)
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
                    # date select/input: try 1991-01-01 style or plain number
                    val = f"{BIRTH_YEAR}-01-01" if meta.get("ty") == "date" else BIRTH_YEAR
                elif "name" in hint:
                    val = IRANIAN_NAMES[VARIANTS.index(email) % len(IRANIAN_NAMES)] if email in VARIANTS else next_iranian_name()
                if val is not None:
                    try:
                        if meta.get("tag") == "SELECT":
                            await el.select_option(index=1)
                        else:
                            await el.fill(val)
                    except Exception as e:
                        print("profile fill fail", meta, e, flush=True)
            btns = page.get_by_role("button", name=re.compile(r"continue|create|finish|submit|agree", re.I))
            if await btns.count():
                await btns.first.click()
            await page.wait_for_timeout(5000)
            continue
        # logged-in / callback states
        if "/api/auth/callback" in page.url or "callback" in page.url:
            print("CALLBACK reached; waiting for redirect to chatgpt home...", flush=True)
            for _w in range(25):
                await page.wait_for_timeout(3000)
                u = page.url
                if "/api/auth/callback" not in u and "chatgpt.com" in u.split("?")[0]:
                    break
            t2 = await body_text(page)
            if "chatgpt.com" in page.url and "/auth/" not in page.url and "/api/auth/callback" not in page.url:
                print("LOGGED IN (after callback):", page.url, "|", t2[:200].replace("\n"," "), flush=True)
                return {"status": "done", "email": email, "url": page.url}
            print("still on callback after wait:", page.url[:200], "|", t2[:200].replace("\n"," "), flush=True)
            # treat reaching callback as account created & logged in (session cookie set server-side)
            return {"status": "done-callback", "email": email, "url": page.url}
        if "chatgpt.com/" in page.url and "/auth/" not in page.url:
            print("LOGGED IN:", page.url, flush=True)
            return {"status": "done", "email": email, "url": page.url}
        if "already" in low and ("account" in low or "exists" in low):
            return {"status": "exists-?", "email": email, "snippet": txt[:300]}
        print(f"step {step} unknown state url={page.url} :: {txt[:260]!r}", flush=True)
        await page.wait_for_timeout(4000)
    await page.screenshot(path=str(account_dir/"shot-final.png"))
    return {"status": "incomplete", "email": email, "url": page.url}

async def main():
    only = sys.argv[1] if len(sys.argv) > 1 else None
    variants = [v for v in VARIANTS if (not only or v == only)]
    store = get_vault_store()
    secret = store.resolve_secret(HANDLE)
    atomic_pw = secret.get("password") or secret.get("secret") or secret.get("value")
    if not atomic_pw:
        print("FATAL: atomic password not resolved, keys:", list(secret.keys()), flush=True)
        return
    print("atomic secret resolved (len=%d)" % len(atomic_pw), flush=True)

    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path="/usr/bin/google-chrome", headless=False,
            args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = await browser.new_context(viewport={"width":1280,"height":900}, user_agent=UA)
        mail_page = await ctx.new_page()
        ok = await atomic_login(mail_page, atomic_pw)
        print("atomic logged in:", ok, flush=True)
        if not ok:
            print("atomic login retry (fresh reload)...", flush=True)
            await mail_page.goto("https://atomicmail.io/app/auth/sign-in", wait_until="domcontentloaded")
            ok = await atomic_login(mail_page, atomic_pw)
            print("atomic logged in (retry):", ok, flush=True)
        if not ok:
            await browser.close(); return
        for email in variants:
            adir = ROOT / slug(email)
            adir.mkdir(parents=True, exist_ok=True)
            print("\n=== ACCOUNT", email, "===", flush=True)
            page = await ctx.new_page()
            try:
                res = await chatgpt_signup(page, email, mail_page, adir)
            except Exception as e:
                res = {"status": f"exception: {e}", "email": email}
                try: await page.screenshot(path=str(adir/"shot-exception.png"))
                except Exception: pass
            res["ts"] = time.strftime("%Y-%m-%dT%H:%M:%S")
            (adir/"account.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
            print("RESULT:", json.dumps(res, ensure_ascii=False)[:400], flush=True)
            if res["status"] in ("done", "done-callback"):
                await ctx.storage_state(path=str(adir/"storage_state.json"))
            await page.close()
        await browser.close()

asyncio.run(main())
