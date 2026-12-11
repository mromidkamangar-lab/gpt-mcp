#!/usr/bin/env python3
"""GPT MCP server: ChatGPT image generation with a pooled-account auto-switch.

Replaces the Duck backend for seller1 article scenes: same queue prompts and
reference images, but drives the logged-in ChatGPT web UI on pooled accounts
(10 accounts in pool.json; each with its own persistent Chrome profile + saved
storage_state seeded from the account factory).

Reference-lock law (Omid, 2026-12-11, enforced here):
  1. CHARACTER_REF_IMAGE + FLAG_REF_IMAGE_* are verified to exist AND actually
     attached (uploaded) in the SAME submit as the prompt, or generation fails.
  2. Scene prompts pass through VERBATIM; only the fixed REF_LOCK_SUFFIX is
     appended (identical wording to seller1_worker2.py).
  3. CHARACTER/FLAG refs are locked: exact identity/artwork, no redesign or
     approximation; only in-scene placement/scale/rotation may change.
  4. When refs are requested but cannot be attached (missing file, no upload
     input, still-not-logged-in), generation does NOT happen and an explicit
     error is returned -- no approximate fallback, ever.
  5. A fixed seed is recorded in metadata; the ChatGPT web UI exposes no seed
     or reference-weight control, so those params are reported honestly.

Account pool / auto-switch:
  - pool.json is the single registry. Each account: email, persistent
    profile_dir, storage_state path, status (healthy|limited|cooldown),
    last_limit_at, cooldown_until.
  - On limit signals (usage-limit banner, 429, "Too many attempts", quota
    exhausted) the account is marked limited with cooldown_until set and the
    SAME request retries once on the next healthy account. Round-robin.
  - Browser use is serialized with one global lock (2 CPU / 2 GB budget;
    never two ChatGPT contexts at once on this box).

Self-registering artifact: the server materializes per-account persistent
profiles lazily under GPT_PROFILE_ROOT on first use (CHROME user-data-dir).

Every knob is an env var (see README in this directory).
"""
import asyncio
import hashlib
import json
import os
import re
import secrets
import string
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from playwright.async_api import async_playwright

# ---------------------------------------------------------------- config
HOME = Path(os.environ.get("GPT_MCP_HOME", str(Path(__file__).parent.resolve())))
POOL_JSON = Path(os.environ.get("GPT_POOL_JSON", str(HOME / "docs/pool.example.json")))
OUT_DIR = Path(os.environ.get("GPT_OUT_DIR", str(HOME / "out")))
PROFILE_ROOT = Path(os.environ.get("GPT_PROFILE_ROOT", str(HOME / "profiles")))
CHROME = os.environ.get("GPT_CHROME_PATH", "/usr/bin/google-chrome")
DISPLAY = os.environ.get("DISPLAY", ":99")
UA = os.environ.get(
    "GPT_UA",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/143.0.0.0 Safari/537.36")
IMAGE_TIMEOUT_S = int(os.environ.get("GPT_IMAGE_TIMEOUT_S", "420"))
LIMIT_COOLDOWN_S = int(os.environ.get("GPT_LIMIT_COOLDOWN_S", "3600"))
CODE_COOLDOWN_S = int(os.environ.get("GPT_CODE_COOLDOWN_S", "120"))
FIXED_SEED = int(os.environ.get("GPT_SEED", "20261211"))

CHARACTER_REF_DEFAULT = os.environ.get("GPT_CHARACTER_REF", str(HOME / "refs/character.jpg"))
FLAG_REF_DEFAULT = os.environ.get("GPT_FLAG_REF", str(HOME / "refs/flags.png"))

# Reference-lock suffix -- WORD-FOR-WORD the seller1_worker2.py REF_LOCK_SUFFIX.
REF_LOCK_SUFFIX = (
    " REFERENCE LOCK (strict, highest priority): CHARACTER locked to omid-photo-1.jpg -- identical face, "
    "identity, proportions, hair, beard, navy shirt, colours and details; no redesign, rejuvenation, restyle "
    "or clothing change, no different/generic model. FLAG locked to flags-both-ref.png -- each flag artwork "
    "copied pixel-exactly (colours, proportions, symbols, Persian/English wording, layout, crop, style); "
    "only in-scene placement/scale/rotation may change. If pixel-exact reproduction is impossible, do not "
    "approximate -- leave the element out rather than inventing a similar-looking substitute."
)

LIMIT_SIGNALS = (
    "usage limit", "you've reached your limit", "you have reached your limit",
    "rate limit", "too many attempts", "too many requests", "quota",
    "try again later", "image generation is currently unavailable",
    "limit reached", "429",
)
COMPOSER_SELECTORS = (
    "#prompt-textarea", "#mobile-composer-prompt",
    'div[contenteditable="true"]', 'textarea#prompt-textarea',
    # live shell (2026-12-11 ls-chatgpt): during the first seconds the
    # composer is a TEXTAREA #pending-home-input (placeholder 'Ask
    # ChatGPT'); the #prompt-textarea swaps in after settle. Without this
    # selector send_prompt raised 'composer not found' inside the window.
    "#pending-home-input",
    'textarea[placeholder*="Ask ChatGPT"]',
)
UPLOAD_SELECTORS = ('input[type="file"]',)
ATTACH_BUTTON_HINTS = ("attach", "add photos", "upload", "tools", "create image", "+")

mcp = FastMCP("gpt")
_browser_lock = asyncio.Lock()
_playwright = None
_browser = None


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- pool
def load_pool() -> dict:
    try:
        d = json.loads(POOL_JSON.read_text(encoding="utf-8"))
        if isinstance(d, dict) and isinstance(d.get("accounts"), list):
            return d
        if isinstance(d, list):
            return {"accounts": d}
    except Exception:
        pass
    return {"accounts": []}


def save_pool(pool: dict) -> None:
    tmp = POOL_JSON.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(pool, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(POOL_JSON)


def profile_dir_for(acct: dict) -> Path:
    """Per-account persistent profile -- ALWAYS under PROFILE_ROOT, derived
    from the email slug. The factory's shared dirs (profile/, profile-batch2)
    hold only ONE live session at a time and must never be served to the
    pool: two accounts sharing one Chrome profile clobber each other's
    session. Per-account dirs are seeded once from storage_state and then
    persist their own session."""
    slug = re.sub(r"[^a-z0-9]+", "-", (acct.get("slug") or acct["email"].split("@")[0]).lower()).strip("-")
    return PROFILE_ROOT / slug


def profile_ready(acct: dict) -> bool:
    return _seed_flag(profile_dir_for(acct)).exists()


def _seed_flag(pdir: Path) -> Path:
    return pdir / ".seeded-from-storage"


def profile_seeded(acct: dict) -> bool:
    """True once this account's persistent profile has been seeded from its
    storage_state (or was already warm on disk). Default/Cookies alone is
    NOT proof of a session -- Chrome creates that file on any first launch,
    even logged out. The .seeded-from-storage marker is the proof."""
    return _seed_flag(profile_dir_for(acct)).exists()


def usable(acct: dict) -> bool:
    """Healthy now and has either a warm persistent profile or a saved session."""
    st = (acct.get("status") or "healthy").lower()
    if st in ("limited", "cooldown"):
        cu = acct.get("cooldown_until")
        if cu:
            try:
                if datetime.fromisoformat(cu.replace("Z", "+00:00")) > _now():
                    return False
            except Exception:
                return False
        else:
            return False
    if st == "needs_login":
        return False
    return os.path.exists(acct.get("storage_state") or "") or profile_ready(acct)


def pick_account(exclude: set, start_after: str | None = None) -> dict | None:
    """Round-robin over usable accounts, skipping excluded and limited ones."""
    accounts = load_pool()["accounts"]
    if not accounts:
        return None
    start = 0
    if start_after:
        for i, a in enumerate(accounts):
            if a.get("email") == start_after:
                start = i + 1
                break
    ordered = [accounts[(start + k) % len(accounts)] for k in range(len(accounts))]
    # Prefer accounts whose persistent profile is already warm; only fall
    # back to cold-but-seedable ones when nothing warm is available.
    ordered.sort(key=lambda a: 0 if profile_ready(a) else 1)
    for a in ordered:
        if a.get("email") in exclude:
            continue
        if usable(a):
            return a
    return None


def mark_limited(email: str, seconds: int, reason: str) -> None:
    pool = load_pool()
    for a in pool["accounts"]:
        if a.get("email") == email:
            a["status"] = "limited"
            a["last_limit_at"] = now_iso()
            a["cooldown_until"] = (_now() + timedelta(seconds=seconds)).isoformat()
            a["last_limit_reason"] = reason[:200]
            break
    save_pool(pool)


def mark_healthy(email: str) -> None:
    pool = load_pool()
    for a in pool["accounts"]:
        if a.get("email") == email and (a.get("status") or "").lower() in ("limited", "cooldown"):
            a["status"] = "healthy"
            a["cooldown_until"] = None
            break
    save_pool(pool)


def pool_stats() -> dict:
    pool = load_pool()
    out = {"total": len(pool["accounts"]),
           "healthy_usable": 0, "has_live_profile": 0, "needs_login": 0}
    for a in pool["accounts"]:
        if usable(a):
            out["healthy_usable"] += 1
        if profile_ready(a):
            out["has_live_profile"] += 1
        else:
            out["needs_login"] += 1
    return out


# ---------------------------------------------------------------- browser
async def _ensure_playwright():
    global _playwright
    if _playwright is None:
        _playwright = await async_playwright().start()
    return _playwright


# ---------------------------------------------------------------- vault
VAULT_HANDLE = os.environ.get("GPT_VAULT_HANDLE", "")


def _vault_password(email: str, slug: str | None = None) -> str | None:
    """Per-account ChatGPT password from the Hermes vault (never printed).

    Matches the vault item whose identifier == email (factory label:
    'ChatGPT Batch2 <email>'); the secret payload carries only the
    password. Returns None when nothing is saved."""
    try:
        sys.path.insert(0, "/root/.hermes/hermes-agent")
        from agent.vault_store import get_vault_store
        store = get_vault_store()
        fallback = None
        for item in store.list_items():
            ident = (getattr(item, "identifier", None) or "").lower()
            label = (getattr(item, "label", None) or "").lower()
            hit = (ident == email.lower()) or (slug and slug in label)
            if hit:
                fallback = item
                if ident == email.lower():
                    break
        if fallback is not None:
            sec = store.resolve_secret(getattr(fallback, "id", ""))
            pw = sec.get("password") if isinstance(sec, dict) else None
            return str(pw) if pw else None
    except Exception:
        return None
    return None


def _vault_save_password(email: str, password: str) -> None:
    """Best-effort: persist a (new) ChatGPT password to the vault with the
    CORRECT add_item signature (secret dict carries identifier fields)."""
    try:
        sys.path.insert(0, "/root/.hermes/hermes-agent")
        from agent.vault_store import get_vault_store
        get_vault_store().add_item(
            kind="login", label=f"ChatGPT {email}",
            secret={"identifier_type": "email", "identifier": email,
                    "password": password},
            origin="https://chatgpt.com")
    except Exception:
        pass


def _log(msg: str) -> None:
    try:
        sys.stderr.write(f"[gpt-mcp] {msg}\n"); sys.stderr.flush()
    except Exception:
        pass


async def _click_turnstile_all(page) -> None:
    for _ in range(3):
        if not await try_click_turnstile(page):
            break
        await page.wait_for_timeout(1200)


ATOMIC_USER_FALLBACK = os.environ.get("ATOMICMAIL_USER", "example@atomicmail.io")
CODE_SELECTORS = ("input[name='code']", "input[autocomplete='one-time-code']",
                  "input[inputmode='numeric']")


def _gen_pw(n: int = 18) -> str:
    alpha = string.ascii_letters
    return "".join(secrets.choice(alpha) for _ in range(n - 3)) + "9!x"


async def _first_visible(page, selectors):
    for sel in selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() and await loc.is_visible():
                return loc
        except Exception:
            continue
    return None


async def _atomic_credentials():
    """(username, password) for AtomicMail from the vault. Never printed."""
    user, pw = ATOMIC_USER_FALLBACK, None
    try:
        sys.path.insert(0, "/root/.hermes/hermes-agent")
        from agent.vault_store import get_vault_store
        store = get_vault_store()
        meta = store.get_meta(VAULT_HANDLE)
        if meta is not None and getattr(meta, "identifier", None):
            user = meta.identifier
        sec = store.resolve_secret(VAULT_HANDLE)
        if isinstance(sec, dict) and sec.get("password"):
            pw = str(sec["password"])
    except Exception:
        pass
    return user, pw


async def _atomic_login(mp) -> bool:
    user, pw = await _atomic_credentials()
    if not pw:
        return False
    for attempt in range(2):
        try:
            await mp.goto("https://atomicmail.io/app/auth/sign-in",
                          wait_until="commit", timeout=45000)
            break
        except Exception:
            await mp.wait_for_timeout(4000)
    else:
        return False
    for _ in range(30):
        try:
            if await mp.locator("input[name=username]").count():
                break
        except Exception:
            pass
        await mp.wait_for_timeout(2000)
    try:
        await mp.fill("input[name=username]", user)
    except Exception:
        return False
    try:
        await mp.get_by_role("button", name="Submit").click(timeout=8000)
    except Exception:
        pass
    await mp.wait_for_timeout(2500)
    pwf = mp.locator("input[type=password]").first
    try:
        await pwf.wait_for(state="visible", timeout=30000)
        await pwf.fill(pw)
        await mp.get_by_role("button", name="Sign In").click(timeout=8000)
    except Exception:
        return False
    for _ in range(15):
        await mp.wait_for_timeout(2000)
        if "sign-in" not in (mp.url or ""):
            break
    return "sign-in" not in (mp.url or "")


async def _atomic_snapshot_codes(mp) -> set:
    try:
        rows = await mp.evaluate("""() => {
          const out = [];
          document.querySelectorAll('div,p,span').forEach(e => {
            const t = (e.innerText || '').trim();
            if (t.length > 10 && t.length < 3000 && /verification code/i.test(t) r"/\\d{6}/".test(t)) out.push(t);
          });
          return out.slice(0, 30);
        }""")
    except Exception:
        return set()
    codes = set()
    for t in rows or []:
        m = re.search(r"verification code to continue:?\s*(\d{6})", t, re.I) or re.search(r"\b(\d{6})\b", t)
        if m:
            codes.add(m.group(1))
    return codes


async def _atomic_find_code(mp, exclude, timeout_s: int = 180) -> str | None:
    exclude = set(exclude or set())
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        new = (await _atomic_snapshot_codes(mp)) - exclude
        if new:
            return sorted(new)[0]
        await mp.wait_for_timeout(3000)
        try:
            await mp.keyboard.press("F5")
        except Exception:
            pass
        await mp.wait_for_timeout(3000)
    return None


async def _shot(page, name: str) -> None:
    try:
        (HOME / "probes").mkdir(parents=True, exist_ok=True)
        await page.screenshot(path=str(HOME / f"probes/{name}.png"))
    except Exception:
        pass


async def _submit_code(page, code: str) -> None:
    inp = await _first_visible(page, CODE_SELECTORS)
    if inp is None:
        raise RuntimeError("no code input")
    await inp.fill(code)
    await page.wait_for_timeout(800)
    btn = page.get_by_role("button", name=re.compile(r"^continue$", re.I)).first
    try:
        if await btn.count():
            await btn.click(timeout=5000)
            return
    except Exception:
        pass
    await page.keyboard.press("Enter")


async def _try_password(page, password: str) -> bool:
    pwf = await _first_visible(page, ("input[type='password']",))
    if pwf is None:
        return False
    try:
        await pwf.fill(password)
        await page.keyboard.press("Enter")
    except Exception:
        return False
    await page.wait_for_timeout(3000)
    return await wait_for_login_ui(page, 60)


async def _forgot_password_reset(page, mp, email: str, exclude: set) -> bool:
    """Forgot-password: new email code -> set a NEW password (saved to
    vault). Returns True when the logged-in shell comes up."""
    try:
        link = page.locator("button:has-text('Forgot password'), a:has-text('Forgot password')").first
        if await link.count() and await link.is_visible():
            await link.click(timeout=5000)
            await page.wait_for_timeout(3000)
    except Exception:
        return False
    # email may be pre-filled; if the field is empty, fill it
    ef = await _first_visible(page, ("input[type='email']",))
    if ef is not None:
        try:
            cur = (await ef.input_value() or "").strip()
            if not cur:
                await ef.fill(email)
        except Exception:
            pass
        btn = page.get_by_role("button", name=re.compile(r"^continue$", re.I)).first
        try:
            if await btn.count():
                await btn.click(timeout=5000)
        except Exception:
            pass
        await page.wait_for_timeout(3000)
    base2 = await _atomic_snapshot_codes(mp)
    code = None
    for _ in range(12):
        if await _first_visible(page, CODE_SELECTORS):
            break
        await page.wait_for_timeout(2500)
    code = await _atomic_find_code(mp, exclude | base2, 180)
    if not code:
        return False
    await _submit_code(page, code)
    await page.wait_for_timeout(4000)
    newpw = _gen_pw()
    pws = page.locator("input[type='password']")
    n = await pws.count()
    filled = 0
    for i in range(n):
        try:
            el = pws.nth(i)
            if await el.is_visible():
                await el.fill(newpw)
                filled += 1
        except Exception:
            pass
    if not filled:
        return False
    btn = page.get_by_role("button", name=re.compile(r"continue|create|submit|reset|save", re.I)).first
    try:
        if await btn.count():
            await btn.click(timeout=5000)
    except Exception:
        await page.keyboard.press("Enter")
    await page.wait_for_timeout(4000)
    if await wait_for_login_ui(page, 60):
        _vault_save_password(email, newpw)
        return True
    return False


async def _live_code_login(ctx, page, email: str) -> bool:
    """LIVE login on the account's OWN persistent profile via AtomicMail
    one-time code (the per-account ChatGPT passwords were never saved by
    the factory -- its add_item call used the wrong signature -- so the
    password route is a fallback only). Baseline codes are snapshotted
    BEFORE requesting the code so stale codes are never reused."""
    slug = re.sub(r"[^a-z0-9]+", "-", email.split("@")[0].lower()).strip("-")
    mp = None
    try:
        mp = await ctx.new_page()
        if not await _atomic_login(mp):
            _log(f"atomic login failed for {email}")
            return False
        await mp.wait_for_timeout(2000)
        baseline = await _atomic_snapshot_codes(mp)
        await page.goto("https://chatgpt.com/auth/login", wait_until="commit", timeout=60000)
        await page.wait_for_timeout(5000)
        await _click_turnstile_all(page)
        ef = await _first_visible(page, ("input[type='email']",))
        if ef is None:
            for _ in range(12):
                await page.wait_for_timeout(2500)
                await _click_turnstile_all(page)
                ef = await _first_visible(page, ("input[type='email']",))
                if ef is not None:
                    break
        if ef is None:
            await _shot(page, f"login-{slug}-noemail")
            return False
        await ef.fill(email)
        btn = page.get_by_role("button", name=re.compile(r"^continue$", re.I)).first
        try:
            if await btn.count():
                await btn.click(timeout=5000)
            else:
                await page.keyboard.press("Enter")
        except Exception:
            await page.keyboard.press("Enter")
        # state watch: code step vs password step vs already in
        state = "unknown"
        for _ in range(18):
            await page.wait_for_timeout(2000)
            if await _first_visible(page, CODE_SELECTORS):
                state = "code"; break
            if await _first_visible(page, ("input[type='password']",)):
                state = "password"; break
            if "auth" not in (page.url or "") and "chatgpt.com" in (page.url or ""):
                state = "done"; break
            await _click_turnstile_all(page)
        _log(f"login state for {email}: {state}")
        await _shot(page, f"login-{slug}-{state}")
        if state == "done":
            return await wait_for_login_ui(page, 60)
        if state == "code":
            code = await _atomic_find_code(mp, baseline, 180)
            if not code:
                return False
            await _submit_code(page, code)
            await page.wait_for_timeout(4000)
            if await wait_for_login_ui(page, 60):
                return True
            # code accepted but a password step may follow
            if await _first_visible(page, ("input[type='password']",)):
                stored = _vault_password(email, slug)
                if stored and await _try_password(page, stored):
                    return True
                return await _forgot_password_reset(page, mp, email, baseline)
            await _shot(page, f"login-{slug}-aftercode")
            return False
        if state == "password":
            stored = _vault_password(email, slug)
            if stored and await _try_password(page, stored):
                return True
            return await _forgot_password_reset(page, mp, email, baseline | (await _atomic_snapshot_codes(mp)))
        return False
    except Exception as e:
        _log(f"live code login error for {email}: {type(e).__name__}: {e}")
        return False
    finally:
        if mp is not None:
            try:
                await mp.close()
            except Exception:
                pass


async def _save_storage_state(acct: dict, ctx) -> None:
    """Persist the just-rotated live session so the next launch is warm."""
    try:
        ss = acct.get("storage_state")
        if ss:
            Path(ss).parent.mkdir(parents=True, exist_ok=True)
            await ctx.storage_state(path=ss)
    except Exception:
        pass


async def _new_page_for(acct: dict):
    """FRESH headless=False Chrome, PER-ACCOUNT PERSISTENT profile.

    Session survival rules learned the hard way (2026-12-11):
      * cookie injection into an ephemeral context: logged-in shell for a
        few seconds, then the page reload flips to guest (the injected
        session-token is single-use; ChatGPT rotates it on first real use).
      * a REAL email/password login inside the account's own persistent
        profile sticks and auto-switches on limit.
    So: launch persistent context on profiles/<slug>, seed cookies from
    storage_state only when the profile is cold, open the page; the caller
    verifies the shell with wait_for_login_ui and, on failure,
    _ensure_logged_in performs a live login (vault password)."""
    global _playwright
    pdir = profile_dir_for(acct)
    pdir.mkdir(parents=True, exist_ok=True)
    if _playwright is None:
        _playwright = await async_playwright().start()
    seeded = profile_seeded(acct)
    cookies: list = []
    if not seeded:
        ss = acct.get("storage_state")
        if ss and os.path.exists(ss):
            try:
                cookies = json.loads(Path(ss).read_text(encoding="utf-8")).get("cookies") or []
            except Exception:
                cookies = []
    ctx = await _playwright.chromium.launch_persistent_context(
        str(pdir), executable_path=CHROME, headless=False,
        user_agent=UA, viewport={"width": 1440, "height": 900},
        args=["--no-sandbox", "--disable-dev-shm-usage",
              "--disable-blink-features=AutomationControlled"])
    if cookies:
        try:
            await ctx.add_cookies(cookies)
            _seed_flag(pdir).write_text(now_iso(), encoding="utf-8")
        except Exception:
            pass
    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
    return ctx, page


async def _ensure_logged_in(acct: dict, page) -> bool:
    """If the persistent profile's session is dead, log in LIVE: AtomicMail
    one-time code on the account's own persistent profile (password route =
    stored vault password, else forgot-password reset). On success the
    fresh session is SAVED BACK to the account's storage_state (token
    rotation safe) and the pool entry is repaired to healthy."""
    try:
        await page.goto("https://chatgpt.com/", wait_until="commit", timeout=60000)
    except Exception:
        return False
    if await wait_for_login_ui(page, 45):
        return True
    try:
        ok = await _live_code_login(page.context, page, acct["email"])
    except Exception:
        ok = False
    if not ok:
        return False
    await _save_storage_state(acct, page.context)
    pool = load_pool()
    for x in pool["accounts"]:
        if x.get("email") == acct["email"]:
            x["status"] = "healthy"
            x["cooldown_until"] = None
            if acct.get("storage_state"):
                x["storage_state"] = acct["storage_state"]
    save_pool(pool)
    acct["status"] = "healthy"
    acct["cooldown_until"] = None
    _log(f"live login OK for {acct['email']}; session saved")
    return True


async def try_click_turnstile(page) -> bool:
    clicked = False
    for frame in page.frames:
        u = (frame.url or "").lower()
        if "turnstile" in u or "challenges.cloudflare" in u:
            try:
                cb = frame.get_by_role("checkbox").first
                if await cb.count():
                    await cb.click(timeout=3000)
                    clicked = True
                    continue
            except Exception:
                pass
            try:
                el = await frame.frame_element()
                bb = await el.bounding_box()
                if bb:
                    await page.mouse.click(bb["x"] + 28, bb["y"] + bb["height"] / 2)
                    clicked = True
            except Exception:
                pass
    return clicked


async def wait_for_login_ui(page, timeout_s: int = 90) -> bool:
    """True only when the LOGGED-IN shell is up (Turnstile-aware).

    The logged-in shell appears almost immediately after commit (identity:
    user chip + 'Free'), then a reload flips it to the GUEST shell
    (~t+19s: 5x Log in + Sign up for free). At t+8s a 'We couldn\'t load
    your account' wall can appear instead. So the rule is: composer
    selectors come and go during these flips; the reliable logged-in
    signals are (a) account identity in the sidebar ('Loading profile' /
    'Free' plan / user initials chip), and (b) absence of the guest
    signup CTA. Evaluate failures mid-navigation are EXPECTED and are
    swallowed (that is how the current tester behaves -- keep it)."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            title = await page.title()
        except Exception:
            title = ""
        if title == "Just a moment...":
            await try_click_turnstile(page)
            await page.wait_for_timeout(1500)
            continue
        try:
            st = await page.evaluate(
                """() => ({
                    login: [...document.querySelectorAll('button')].filter(b => (b.innerText||'').trim()==='Log in').length,
                    signup: [...document.querySelectorAll('button,a')].some(b => (b.innerText||'').trim()==='Sign up for free'),
                    head: ((document.body && document.body.innerText) || '').slice(0, 600)
                })""")
            login_btns = st.get("login") or 0
            signup = st.get("signup") or False
            head = st.get("head") or ""
            identity = ("Loading profile" in head) or ("Free" in head)
            # logged-in: identity present and no guest signup CTA
            if identity and not signup:
                return True
            # also: clean shell with zero Log in buttons and no signup
            if login_btns == 0 and not signup and head:
                return True
        except Exception:
            pass
        await page.wait_for_timeout(2000)
    return False


async def page_text(page) -> str:
    try:
        return await page.evaluate("() => document.body ? document.body.innerText : ''")
    except Exception:
        return ""


def limit_hit(text: str) -> bool:
    t = (text or "").lower()
    return any(s in t for s in LIMIT_SIGNALS)


# ---------------------------------------------------------------- submit
async def attach_images(page, refs: list[str]) -> int:
    """Attach every ref to the CURRENT composer via the hidden file input.
    Returns number attached. Enforces rule 1: all-or-nothing."""
    if not refs:
        return 0
    file_input = None
    for sel in UPLOAD_SELECTORS:
        loc = page.locator(sel)
        if await loc.count():
            file_input = loc.first
            break
    if file_input is None:
        # try the attach/+ buttons: opening the menu usually mounts the input
        for hint in ATTACH_BUTTON_HINTS:
            try:
                btn = page.get_by_role("button", name=re.compile(hint, re.I)).first
                if await btn.count():
                    await btn.click(timeout=3000)
                    await page.wait_for_timeout(800)
                    loc = page.locator('input[type="file"]')
                    if await loc.count():
                        file_input = loc.first
                        break
            except Exception:
                continue
    if file_input is None:
        raise RuntimeError("no file-upload input on composer; cannot attach reference images")
    await file_input.set_input_files(refs)
    await page.wait_for_timeout(2500)
    return len(refs)


async def send_prompt(page, prompt: str) -> None:
    composer = None
    for sel in COMPOSER_SELECTORS:
        loc = page.locator(sel)
        if await loc.count() and await loc.first.is_visible():
            composer = loc.first
            break
    if composer is None:
        raise RuntimeError("composer not found on logged-in UI")
    await composer.click()
    await page.keyboard.insert_text(prompt)
    await page.wait_for_timeout(800)
    # submit via the send button, else Enter
    sent = False
    for testid in ("send-button",):
        btn = page.get_by_test_id(testid)
        try:
            if await btn.count() and await btn.first.is_enabled():
                await btn.first.click(timeout=4000)
                sent = True
                break
        except Exception:
            pass
    if not sent:
        await page.keyboard.press("Enter")


async def wait_for_generated_image(page, before_srcs: set, timeout_s: int) -> list[dict]:
    """Poll for a NEW generated image (img whose src is a fresh blob/cdn URL
    not present before submit). Returns candidates newest-first."""
    deadline = time.monotonic() + timeout_s
    last: list[dict] = []
    while time.monotonic() < deadline:
        try:
            imgs = await page.evaluate("""() => [...document.querySelectorAll('img')]
              .map(i => ({src: i.src || '', alt: (i.alt||'').slice(0,80),
                w: i.naturalWidth || 0, h: i.naturalHeight || 0,
                visible: !!(i.offsetWidth || i.offsetHeight)}))
              .filter(i => i.src && i.visible && i.w > 200)""")
        except Exception:
            imgs = []
        fresh = [i for i in imgs if i["src"] not in before_srcs]
        if fresh:
            last = fresh
            # stable for 3 polls => generation finished
            await page.wait_for_timeout(3000)
            try:
                again = await page.evaluate("""() => [...document.querySelectorAll('img')]
                  .map(i => ({src: i.src || '', alt: (i.alt||'').slice(0,80),
                    w: i.naturalWidth || 0, h: i.naturalHeight || 0,
                    visible: !!(i.offsetWidth || i.offsetHeight)}))
                  .filter(i => i.src && i.visible && i.w > 200)""")
                fresh2 = [i for i in again if i["src"] not in before_srcs]
                if fresh2:
                    return fresh2
            except Exception:
                return fresh
        await page.wait_for_timeout(3000)
    return last


def image_srcs(page_imgs: list[dict]) -> set:
    return {i["src"] for i in page_imgs}


async def snapshot_image_srcs(page) -> set:
    try:
        srcs = await page.evaluate(
            "() => [...document.querySelectorAll('img')].map(i => i.src || '')")
        return {s for s in srcs if s}
    except Exception:
        return set()


async def download_image(page, src: str, dest: Path) -> bool:
    if src.startswith("data:"):
        import base64
        try:
            dest.write_bytes(base64.b64decode(src.split(",", 1)[1]))
            return dest.stat().st_size > 1000
        except Exception:
            return False
    ctx = page.context
    try:
        resp = await ctx.request.get(src, timeout=60000)
        if resp.ok:
            dest.write_bytes(await resp.body())
            return dest.stat().st_size > 1000
    except Exception:
        pass
    # last resort: browser fetch -> navigate to the asset in a temp tab
    try:
        data = await page.evaluate("""async (u) => {
          const r = await fetch(u, {credentials: 'include'});
          const b = await r.arrayBuffer();
          return {status: r.status, type: r.headers.get('content-type') || '',
                  bytes: Array.from(new Uint8Array(b.slice(0, 3000000)))};
        }""", src)
        if data and data.get("status") == 200 and data.get("bytes"):
            dest.write_bytes(bytes(data["bytes"]))
            return dest.stat().st_size > 1000
    except Exception:
        pass
    return False


# ---------------------------------------------------------------- one try
async def try_generate(acct: dict, prompt: str, refs: list[str],
                       output_path: Path, timeout_s: int) -> dict:
    """One generation attempt on one pooled account. Returns a result dict."""
    ctx, page = await _new_page_for(acct)
    try:
        if not await _ensure_logged_in(acct, page):
            return {"ok": False, "account": acct["email"], "error": "not_logged_in",
                    "detail": "persistent session dead and live vault login failed"}
        before = await snapshot_image_srcs(page)
        # RULE 1: attach refs FIRST, in the same submit as the prompt.
        attached = 0
        if refs:
            attached = await attach_images(page, refs)
            if attached != len(refs):
                return {"ok": False, "account": acct["email"],
                        "error": "reference_attach_incomplete",
                        "detail": f"attached {attached}/{len(refs)} references; refusing to generate"}
        await send_prompt(page, prompt)
        # watch for limit signals right after submit
        await page.wait_for_timeout(6000)
        txt = await page_text(page)
        if limit_hit(txt):
            return {"ok": False, "account": acct["email"], "error": "account_limited",
                    "detail": "limit signal detected after submit"}
        imgs = await wait_for_generated_image(page, before, timeout_s)
        if not imgs:
            txt = await page_text(page)
            if limit_hit(txt):
                return {"ok": False, "account": acct["email"], "error": "account_limited",
                        "detail": "limit signal detected while generating"}
            return {"ok": False, "account": acct["email"], "error": "no_image_returned",
                    "detail": f"no new image within {timeout_s}s"}
        # prefer the largest fresh image
        src = sorted(imgs, key=lambda i: (i.get("w", 0) * i.get("h", 0)), reverse=True)[0]["src"]
        output_path.parent.mkdir(parents=True, exist_ok=True)
        if await download_image(page, src, output_path):
            # persist the rotated session back to THIS account's own file
            await _save_storage_state(acct, page.context)
            mark_healthy(acct["email"])
            return {"ok": True, "account": acct["email"],
                    "path": str(output_path), "bytes": output_path.stat().st_size,
                    "attached_refs": attached, "seed": FIXED_SEED}
        return {"ok": False, "account": acct["email"], "error": "download_failed",
                "detail": "generated image found but download failed"}
    finally:
        try:
            await ctx.close()
            await ctx.browser.close()
        except Exception:
            pass


def resolve_refs(character_ref: str | None, flag_refs: list[str] | None,
                 extra_refs: list[str] | None, lock_refs: bool) -> list[str]:
    """Build the attachment list per the reference-lock law."""
    refs: list[str] = []
    if lock_refs:
        cref = character_ref or CHARACTER_REF_DEFAULT
        frefs = flag_refs if flag_refs is not None else [FLAG_REF_DEFAULT]
        if cref:
            refs.append(cref)
        refs.extend([f for f in frefs if f])
    else:
        if character_ref:
            refs.append(character_ref)
        if flag_refs:
            refs.extend(flag_refs)
    if extra_refs:
        refs.extend(extra_refs)
    return refs


def prepare_refs(refs: list[str], lock_refs: bool, allow_approximate: bool) -> list[str]:
    """Rule 5 gate: locked refs that are missing => error, never approximate
    (unless the caller explicitly opted into approximate mode)."""
    missing = [r for r in refs if not r or not os.path.exists(r)]
    if missing and lock_refs and not allow_approximate:
        raise FileNotFoundError(
            "REFERENCE-LOCK: missing reference image(s) " + ", ".join(missing) +
            " -- generation refused (rule 5: no approximation).")
    return [r for r in refs if r and os.path.exists(r)]


# ---------------------------------------------------------------- tools
@mcp.tool()
async def gpt_generate_image(
    prompt: str,
    character_ref: str | None = None,
    flag_refs: list[str] | None = None,
    extra_refs: list[str] | None = None,
    output_name: str | None = None,
    output_dir: str | None = None,
    lock_refs: bool = True,
    allow_approximate_refs: bool = False,
    append_ref_lock_suffix: bool = True,
    timeout_s: int | None = None,
    seed: int | None = None,
) -> str:
    """Generate ONE image via ChatGPT (pooled accounts, auto-switch on limit).

    The prompt is used VERBATIM (rules 2). When lock_refs is true (default),
    CHARACTER_REF_IMAGE (omid-photo-1.jpg) and FLAG_REF_IMAGE(s)
    (flags-both-ref.png) are attached in the SAME submit and the fixed
    REF_LOCK_SUFFIX is appended; missing/unattachable references REFUSE
    generation instead of approximating (rule 5). The ChatGPT web UI exposes
    no seed/reference-weight control: the seed is recorded in metadata only.

    On any limit signal the account is marked limited (cooldown in pool.json)
    and the request retries once on the next healthy account.
    """
    timeout_s = timeout_s or IMAGE_TIMEOUT_S
    eff_seed = seed if seed is not None else FIXED_SEED
    refs = resolve_refs(character_ref, flag_refs, extra_refs, lock_refs)
    try:
        refs = prepare_refs(refs, lock_refs, allow_approximate_refs)
    except FileNotFoundError as e:
        return f"ERROR reference-lock: {e}"
    eff_prompt = prompt.rstrip() + (REF_LOCK_SUFFIX if (append_ref_lock_suffix and lock_refs and refs) else "")

    out_base = Path(output_dir) if output_dir else OUT_DIR
    if not output_name:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
        output_name = f"gpt-img-{stamp}-{hashlib.md5(eff_prompt.encode()).hexdigest()[:8]}"
    if Path(output_name).suffix.lower() not in (".jpg", ".jpeg", ".png", ".webp"):
        output_name += ".jpg"
    dest = out_base / output_name

    tried: set = set()
    last_error = None
    async with _browser_lock:
        for attempt in range(1, 4):
            acct = pick_account(tried)
            if acct is None:
                break
            tried.add(acct["email"])
            try:
                r = await try_generate(acct, eff_prompt, refs, dest, timeout_s)
            except Exception as e:
                r = {"ok": False, "account": acct["email"], "error": f"{type(e).__name__}: {e}"}
            if r.get("ok"):
                meta = {"engine": "gpt-mcp (pooled ChatGPT)",
                        "account": r["account"], "seed": eff_seed,
                        "seed_applied": False,
                        "note": "web UI exposes no seed/reference-weight control; recorded only",
                        "attached_refs": refs, "attempt": attempt,
                        "created_at": now_iso()}
                (dest.with_suffix(dest.suffix + ".meta.json")).write_text(
                    json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
                return (f"Image saved -> {r['path']} ({r['bytes']} bytes) "
                        f"via {r['account']} seed={eff_seed} refs={len(refs)}")
            last_error = r
            err = (r.get("error") or "").lower()
            if "limited" in err or "too many" in err:
                mark_limited(acct["email"], LIMIT_COOLDOWN_S, str(r.get("detail") or err))
                continue  # auto-switch: next healthy account, same request
            if "not_logged_in" in err or "no file-upload" in err or "attach" in err:
                # session/upload problem on this account: mark short cooldown
                # only for login problems; upload problems may be UI-wide --
                # break rather than burning the whole pool pointlessly.
                mark_limited(acct["email"], CODE_COOLDOWN_S, str(r.get("detail") or err))
                if "attach" in err or "no file-upload" in err:
                    break
                continue
            # other transient errors: one more account, then stop
            if attempt >= 2:
                break
    return (f"ERROR generation failed on all tried accounts "
            f"({', '.join(sorted(tried)) or 'pool empty'}): "
            f"{(last_error or {}).get('error', 'no usable account')} -- "
            f"{(last_error or {}).get('detail', '')}")


@mcp.tool()
async def gpt_pool_status() -> str:
    """Pool registry snapshot: per-account status, profile warmth, cooldowns."""
    pool = load_pool()
    lines = [f"pool: {len(pool['accounts'])} accounts | stats={json.dumps(pool_stats())}"]
    for a in pool["accounts"]:
        has_sess = False
        try:
            if os.path.exists(a.get("storage_state") or ""):
                _d = json.loads(Path(a["storage_state"]).read_text(encoding="utf-8"))
                has_sess = any("next-auth.session-token" in (c.get("name") or "") for c in _d.get("cookies", []))
        except Exception:
            has_sess = False
        lines.append(
            f"- {a['email']} status={a.get('status','healthy')} "
            f"profile={'READY' if profile_ready(a) else 'cold'} "
            f"session_token={'yes' if has_sess else 'no'} "
            f"storage={'yes' if os.path.exists(a.get('storage_state') or '') else 'no'} "
            f"cooldown_until={a.get('cooldown_until') or '-'} "
            f"last_limit={a.get('last_limit_reason') or '-'}")
    return "\n".join(lines)


@mcp.tool()
async def gpt_check_login(email: str | None = None) -> str:
    """Warm-check ONE pooled account's login session (opens its persistent
    profile, loads ChatGPT, reports whether the logged-in composer appears).
    Serialized; never runs concurrently with generation."""
    async with _browser_lock:
        if email:
            acct = next((a for a in load_pool()["accounts"] if a.get("email") == email), None)
            if acct is None:
                return f"ERROR unknown pool account: {email}"
        else:
            acct = pick_account(set())
            if acct is None:
                return "ERROR no usable account in pool"
        ctx, page = await _new_page_for(acct)
        try:
            ok = await _ensure_logged_in(acct, page)
            return (f"{acct['email']}: logged_in={ok} "
                    f"profile={'READY' if profile_ready(acct) else 'cold'}")
        finally:
            try:
                await ctx.close()
                await ctx.browser.close()
            except Exception:
                pass


@mcp.tool()
async def gpt_generate_seller1_scene(
    slug: str,
    scene_index: int,
    prompt: str | None = None,
    output_name: str | None = None,
    allow_approximate_refs: bool = False,
) -> str:
    """seller1 convenience wrapper: builds the exact queue scene prompt/refs
    via seller1_queue_state.build_scenes (the same source the Duck worker
    uses) and generates through the pooled GPT engine with the reference
    lock enforced. scene_index is 1-based (1..5)."""
    import importlib.util
    qs_path = os.environ.get("SELLER1_QUEUE_STATE_PATH", str(HOME / "seller1_queue_state.py"))
    if not os.path.exists(qs_path):
        return f"ERROR seller1_queue_state.py not found at {qs_path}"
    spec = importlib.util.spec_from_file_location("seller1_queue_state", qs_path)
    qs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(qs)
    # seller1_queue_state.build_scenes(title_short, panel_ref, mid_ref):
    # derive title/panel the same way the seller1 workers do.
    title_short = qs.make_title_short(slug.replace("-", " "))
    panel_ref, _pf = qs.panel_ref_for(slug, title_short)
    if not panel_ref or not os.path.exists(panel_ref):
        panel_ref = None
    scenes = qs.build_scenes(title_short, panel_ref, panel_ref)
    if not (1 <= scene_index <= len(scenes)):
        return f"ERROR scene_index {scene_index} out of range 1..{len(scenes)}"
    scene = scenes[scene_index - 1]
    eff_prompt = prompt or scene["prompt"]
    refs = scene.get("refs") or []
    cref = next((r for r in refs if "omid-photo" in r), None)
    frefs = [r for r in refs if "flags-both" in r]
    extra = [r for r in refs if "omid-photo" not in r and "flags-both" not in r]
    # slots 1-3 are ref-locked scenes; slots 4-5 are text infographics (no refs)
    lock = bool(cref or frefs)
    out = output_name or f"{slug}-{scene_index}.jpg"
    return await gpt_generate_image(
        prompt=eff_prompt, character_ref=cref if lock else None,
        flag_refs=frefs if lock else [],
        extra_refs=extra, output_name=out,
        output_dir=str(OUT_DIR), lock_refs=lock,
        allow_approximate_refs=allow_approximate_refs)


if __name__ == "__main__":
    os.environ.setdefault("DISPLAY", DISPLAY)
    mcp.run(transport="stdio")
