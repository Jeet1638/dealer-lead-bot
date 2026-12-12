"""Drive one dealership site: homepage -> new inventory -> vehicle page -> lead form -> confirmation.

Deterministic heuristics only (see page_logic.js). No LLM calls at runtime.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

# Patchright is a drop-in fork of Playwright that removes the automation
# fingerprints (Runtime.enable leak, navigator.webdriver, etc.) that Cloudflare
# and similar bot walls use. Fall back to stock Playwright if it isn't installed.
try:
    from patchright.async_api import (  # type: ignore
        Error as PWError, Frame, Page, TimeoutError as PWTimeout, async_playwright,
    )
    ENGINE = "patchright"
except ImportError:  # pragma: no cover
    from playwright.async_api import (
        Error as PWError, Frame, Page, TimeoutError as PWTimeout, async_playwright,
    )
    ENGINE = "playwright"

MAX_SUBMISSIONS = 2   # per site: a second, different form is tried only if the first isn't confirmed

PAGE_JS = (Path(__file__).parent / "page_logic.js").read_text()

# Only needed for stock Playwright; patchright handles this itself.
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
window.chrome = window.chrome || {runtime: {}};
"""

LEAD = {
    "first": "Test",
    "last": "Lead",
    "fullname": "Test Lead",
    "email": "test@gmail.com",
    "phone": "8476543210",
    "comments": "Test inquiry - please disregard. Is this vehicle still available?",
}

# Conventional new-inventory paths of the big dealer-website platforms. Only
# tried when no homepage link scores as a new-inventory link.
PLATFORM_FALLBACK_PATHS = [
    "/new-inventory/index.htm",        # Dealer.com
    "/searchnew.aspx",                 # DealerOn
    "/new-vehicles/",                  # Dealer Inspire
    "/inventory/new/",                 # various
    "/search/new/",                    # Dealer eProcess
    "/VehicleSearchResults?search=new",  # CDK / Sincro
]

CONSENT_RE = re.compile(r"agree|consent|acknowledge|terms|privacy|understand|authorize|accept", re.I)
EMAIL_PREF_RE = re.compile(r"e-?mail", re.I)
THANKS_URL_RE = re.compile(r"thank|confirmation|success|submitted", re.I)


class Blocked(Exception):
    pass


@dataclass
class Result:
    homepage: str
    status: str = "FAILED"            # CONFIRMED | NOT_CONFIRMED | BLOCKED | FAILED | NOT_A_DEALER
    stage: str = "start"              # last stage reached
    detail: str = ""
    inventory_url: str | None = None
    vehicle_url: str | None = None
    dealer_zip: str | None = None
    form_fields: list = field(default_factory=list)
    steps: int = 0
    submissions: int = 0
    confirmation_evidence: list = field(default_factory=list)
    post_requests: list = field(default_factory=list)
    screenshots: list = field(default_factory=list)
    headed: bool = False
    engine: str = ENGINE
    seconds: float = 0.0


_LOG_FH = None
OUT_DIR_HOLDER: list = [Path(".")]


def log(msg: str) -> None:
    line = f"  {time.strftime('%H:%M:%S')} {msg}"
    print(line, flush=True)
    if _LOG_FH:
        _LOG_FH.write(line + "\n")
        _LOG_FH.flush()


# --------------------------------------------------------------------- helpers
async def settle(page: Page, ms: int = 6000) -> None:
    try:
        await page.wait_for_load_state("networkidle", timeout=ms)
    except (PWTimeout, PWError):
        pass


async def ev(frame: Frame, expr: str, default=None):
    """Run page_logic.js + one expression in a frame.

    The library is shipped with every call instead of via an init script, so it
    works the same in Playwright and in Patchright (whose evaluate runs in an
    isolated world that can't see init-script globals)."""
    try:
        return await frame.evaluate(f"() => {{ {PAGE_JS}\n return window.__dlb ? ({expr}) : null; }}")
    except PWError:
        return default


async def dump_dom(page: Page, frame: Frame | None, out_dir: Path, name: str) -> None:
    """Save the HTML of the page (and the form's frame) for debugging unconfirmed runs."""
    try:
        frames = [page.main_frame] + ([frame] if frame and frame is not page.main_frame else [])
        for i, fr in enumerate(frames):
            html = await ev(fr, "__dlb.frameHtml()", "") or ""
            (out_dir / f"{name}_{'page' if i == 0 else 'form_frame'}.html").write_text(html)
    except Exception:
        pass


async def shot(page: Page, res: Result, out_dir: Path, name: str) -> None:
    try:
        p = out_dir / f"{name}.png"
        await page.screenshot(path=str(p))
        res.screenshots.append(str(p))
    except PWError:
        pass


async def goto(page: Page, url: str, referer: str | None = None) -> None:
    resp = None
    try:
        resp = await page.goto(url, wait_until="domcontentloaded", timeout=45000, referer=referer)
    except PWTimeout:
        log(f"slow load, continuing: {url}")
    await settle(page)
    status = resp.status if resp else None
    signals = await ev(page.main_frame, "__dlb.blockSignals()", []) or []
    if signals or (status in (403, 429, 503) and not (await page.title()).strip()):
        # Cloudflare/Akamai interstitials ("Just a moment...") usually clear by
        # themselves after a few seconds of JS in a real browser. Wait first.
        log(f"bot wall on {url} (HTTP {status}, {signals}) - waiting for it to clear")
        for _ in range(20):
            await page.wait_for_timeout(1000)
            signals = await ev(page.main_frame, "__dlb.blockSignals()", []) or []
            if not signals and (await page.title()).strip():
                log("bot wall cleared")
                await settle(page)
                return
        raise Blocked(f"{url} -> HTTP {status} {signals or 'blank page'}")


async def dismiss_overlays(page: Page) -> None:
    """Close cookie banners / promo modals that cover the page."""
    try:
        await page.keyboard.press("Escape")
    except PWError:
        pass
    for sel in [
        'button:has-text("Deny targeting cookies")', 'button:has-text("Deny marketing cookies")', 'button:has-text("Reject all")',
        'button:has-text("Got it")',
        'button:has-text("No thanks")', 'button:has-text("No, thanks")',
        'button:has-text("Accept")', 'button:has-text("I accept")',
    ]:
        try:
            loc = page.locator(sel).first
            if await loc.is_visible(timeout=300):
                await loc.click(timeout=1500)
                await page.wait_for_timeout(300)
        except PWError:
            pass


async def scroll_through(page: Page) -> None:
    try:
        for _ in range(4):
            await page.mouse.wheel(0, 1600)
            await page.wait_for_timeout(500)
        await page.evaluate("window.scrollTo(0, 0)")
    except PWError:
        pass


async def safe_click(frame: Frame, selector: str) -> bool:
    loc = frame.locator(selector).first
    try:
        await loc.scroll_into_view_if_needed(timeout=3000)
        await loc.click(timeout=5000)
        return True
    except PWError:
        pass
    try:  # something covers it (chat bubble, sticky bar): fall back to a DOM click
        await loc.evaluate("el => el.click()", timeout=3000)
        return True
    except PWError:
        return False


# ------------------------------------------------------------------ the stages
async def find_inventory(page: Page, res: Result) -> None:
    res.stage = "inventory"
    home = page.url
    cands = await ev(page.main_frame, "__dlb.findInventoryLinks()", []) or []
    if not cands and await ev(page.main_frame, "__dlb.notADealerSite()"):
        raise RuntimeError("homepage doesn't look like a dealership site (parked / for-sale domain?)")
    urls = [c["href"] for c in cands[:4]]
    urls += [urljoin(home, p) for p in PLATFORM_FALLBACK_PATHS if urljoin(home, p) not in urls]
    not_found = 0
    for u in urls:
        log(f"inventory candidate: {u}")
        try:
            await goto(page, u, referer=home)
        except PWError as e:
            log(f"  could not load: {str(e).splitlines()[0][:120]}")
            continue
        if await ev(page.main_frame, "__dlb.isNotFoundPage()"):
            log("  -> page not found (404), skipping")
            not_found += 1
            continue
        for _attempt in range(3):
            vehicles = await ev(page.main_frame, "__dlb.findVehicleLinks()", []) or []
            if vehicles:
                res.inventory_url = page.url
                log(f"new-inventory page OK ({len(vehicles)} vehicle links): {page.url}")
                return
            await scroll_through(page)
            await page.wait_for_timeout(2000)
        # landing page with model tiles only: open the first model's listing
        subs = await ev(page.main_frame, "__dlb.inventorySubLinks()", []) or []
        for sub in subs[:1]:
            log(f"inventory page lists models only - opening {sub}")
            await goto(page, sub, referer=u)
            await scroll_through(page)
            if await ev(page.main_frame, "__dlb.findVehicleLinks()", []):
                res.inventory_url = page.url
                log(f"new-inventory page OK (model listing): {page.url}")
                return
    if not cands and not_found >= len(urls) - 1:
        raise RuntimeError("no inventory on this site: the homepage has no new-inventory link and every common "
                           "inventory path returns 'page not found' (probably not a dealership website)")
    raise RuntimeError("could not find a new-inventory page with vehicle links")


CHAT_FRAME_RE = re.compile(r"carnow|gubagoo|podium|livechat|contactatonce|apexchat|/chat", re.I)


async def all_frames_best_form(page: Page):
    best = None
    for fr in page.frames:
        form = await ev(fr, "__dlb.findLeadForm()")
        if form and CHAT_FRAME_RE.search(fr.url):
            # Chat widgets can carry a real contact card (CarNow "Check Availability"),
            # but prefer a regular inquiry form when the page has one.
            form["score"] -= 3
        if form and re.search(r"let'?s go|get started|unlock|reveal|instant price|start (my|your|a)? ?deal", form.get("submitText") or "", re.I):
            form["score"] -= 3  # deal-builder / price-unlock widgets: prefer a real inquiry form
        if form and (best is None or form["score"] > best[1]["score"]):
            best = (fr, form)
    return best


def form_sig(frame: Frame, form: dict) -> str:
    return f"{urlparse(frame.url).netloc}|{form.get('submitText')}|{','.join(sorted(f['role'] for f in form['fields']))}"


async def locate_form(page: Page, skip: set | None = None) -> tuple[Frame, dict] | None:
    """Find the vehicle's inquiry form. `skip` holds CTA texts / form signatures
    already tried (used for a second attempt after an unconfirmed submit)."""
    skip = skip if skip is not None else set()
    await dismiss_overlays(page)
    vin = await ev(page.main_frame, "__dlb.pageVin()")
    vdp_vins = set(await ev(page.main_frame, "__dlb.pageVins()", []) or [])
    vdp_ids = set(await ev(page.main_frame, "__dlb.pageIds()", []) or [])
    # SPA vehicle pages (e.g. Toyota SmartPath) render their buttons late: poll.
    found = None
    for _ in range(12):
        found = await all_frames_best_form(page)
        if found and form_sig(*found) in skip:
            found = None
        if found and found[1]["score"] >= 9:
            skip.add(form_sig(*found))
            return found
        if await ev(page.main_frame, "__dlb.findLeadCtas().length", 0):
            break
        await page.wait_for_timeout(1000)
    # The form is usually behind a CTA ("Confirm Availability", "Get ePrice"...).
    tried = skip
    for _round in range(2):
        for fr in list(page.frames):
            ctas = await ev(fr, "__dlb.findLeadCtas()", []) or []
            for cta in ctas:
                if cta["text"].lower() in tried:
                    continue
                tried.add(cta["text"].lower())
                log(f"clicking CTA: {cta['text']!r}")
                before_url = page.url
                if not await safe_click(fr, cta["sel"]):
                    continue
                replies = 0
                for _ in range(16):  # chat widgets need a few extra seconds after each reply
                    await page.wait_for_timeout(1000)
                    if page.url.split("#")[0] != before_url.split("#")[0]:
                        break  # navigated away: checked below
                    # chat widget asking "Are you interested in this vehicle?" -> answer yes
                    if replies < 3:
                        for cf in [f for f in page.frames if CHAT_FRAME_RE.search(f.url)]:
                            qr = await ev(cf, "__dlb.chatQuickReply()")
                            if qr:
                                log(f"chat widget: answering {qr['text']!r}")
                                await safe_click(cf, qr["sel"])
                                replies += 1
                                await page.wait_for_timeout(2500)
                                break
                    f2 = await all_frames_best_form(page)
                    if f2 and f2[1]["score"] >= 6 and form_sig(*f2) not in skip:
                        skip.add(form_sig(*f2))
                        return f2
                if page.url != before_url:
                    await settle(page)
                    # The inquiry has to be about this vehicle: a generic
                    # /contact page that doesn't mention it doesn't count.
                    about_vehicle = vin and await ev(page.main_frame, f"__dlb.pageMentions({json.dumps(vin)})")
                    if not about_vehicle:  # e.g. SmartPath link carrying ?vin=<this car's VIN>
                        url_vins = set(re.findall(r"[A-HJ-NPR-Z0-9]{17}", unquote(page.url).upper()))
                        about_vehicle = bool(url_vins & vdp_vins)
                    if not about_vehicle and vdp_ids:  # e.g. contact.htm?vehicleId=<this page's id>
                        about_vehicle = any(i in unquote(page.url).lower() for i in vdp_ids)
                    f2 = None
                    if about_vehicle:
                        # linked pages are often single-page apps (e.g. SmartPath): give the form time to render
                        for _ in range(12):
                            f2 = await all_frames_best_form(page)
                            if f2 and f2[1]["score"] >= 6 and form_sig(*f2) not in skip:
                                log(f"form is on a linked page for this vehicle: {page.url}")
                                skip.add(form_sig(*f2))
                                return f2
                            await page.wait_for_timeout(1000)
                        log(f"CTA opened a page for this vehicle ({page.url[:90]}) but no inquiry form appeared - going back")
                    else:
                        log(f"CTA left the vehicle page ({page.url[:90]}) and it isn't about this vehicle - going back")
                    try:
                        await page.go_back(timeout=20000)
                    except PWError:
                        await goto(page, before_url)
                    await settle(page)
                else:
                    await dismiss_overlays(page)
        await scroll_through(page)
    if found and found[1]["score"] >= 6 and form_sig(*found) not in skip:
        skip.add(form_sig(*found))
        return found
    return None


async def open_vehicle_with_form(page: Page, res: Result, skip: set):
    res.stage = "vehicle"
    vehicles = await ev(page.main_frame, "__dlb.findVehicleLinks()", []) or []
    inv = page.url
    for v in vehicles[:3]:
        log(f"vehicle page: {v['href']}")
        await goto(page, v["href"], referer=inv)
        res.vehicle_url = page.url
        if await ev(page.main_frame, "__dlb.isNotFoundPage()"):
            log("vehicle page returned 'page not found' - trying the next vehicle")
            await goto(page, inv)
            continue
        if not await ev(page.main_frame, "__dlb.looksLikeVdp()", True):
            log(f"landed on {page.url}, which isn't a vehicle page - skipping this vehicle")
            await goto(page, inv)
            continue
        if not res.dealer_zip:
            res.dealer_zip = await ev(page.main_frame, "__dlb.getDealerZip()")
        res.stage = "form"
        found = await locate_form(page, skip)
        if found:
            return found
        log("no lead form on this vehicle page, trying the next vehicle")
        await shot(page, res, OUT_DIR_HOLDER[0], f"no_form_vehicle{vehicles.index(v) + 1}")
        await dump_dom(page, None, OUT_DIR_HOLDER[0], f"no_form_vehicle{vehicles.index(v) + 1}")
        await goto(page, inv)
    raise RuntimeError("no lead form found on vehicle detail pages")


async def type_into(loc, value: str) -> None:
    try:
        await loc.click(timeout=4000)
    except PWError:  # covered by an overlay: focus it directly
        await loc.evaluate("el => el.focus()", timeout=3000)
    await loc.fill("")
    # type (not fill) so input masks like (___) ___-____ see real keystrokes
    await loc.press_sequentially(value, delay=25)
    got = await loc.input_value()
    same = re.sub(r"\D", "", got) == re.sub(r"\D", "", value) if value.isdigit() else got.strip() == value
    if not same:
        await loc.fill(value)


def pick_option(desc: str, opts: list) -> dict:
    """Choose a dropdown option: 'Sales' for department pickers, 'Email' for
    contact-preference pickers, otherwise the first real option."""
    if re.search(r"department|dept|reason|interest|topic|subject", desc, re.I):
        hit = next((o for o in opts if re.search(r"sales|new vehicle|purchase", o["text"], re.I)), None)
        if hit:
            return hit
    return next((o for o in opts if EMAIL_PREF_RE.search(o["text"])), opts[0])


async def set_required_selects(frame: Frame, container: str) -> None:
    for s in await ev(frame, f"__dlb.unsetRequiredSelects({json.dumps(container)})", []) or []:
        opts = [o for o in s["options"] if o["value"] and not re.search(r"^\s*(select|choose|--|please)", o["text"], re.I)]
        if not opts:
            continue
        pick = pick_option(s["desc"], opts)
        log(f"setting required dropdown {s['desc'][:30]!r} -> {pick['text']!r}")
        try:
            await frame.locator(s["sel"]).first.select_option(value=pick["value"], force=True, timeout=3000)
        except PWError:
            await ev(frame, f"__dlb.setSelect({json.dumps(s['sel'])}, {json.dumps(pick['value'])})")


def expected_value(role: str, res: Result) -> str | None:
    if role in LEAD and role != "comments":
        return LEAD[role]
    if role == "zip":
        return res.dealer_zip
    return None


async def wait_form_stable(page: Page, frame: Frame) -> None:
    """Some embedded widgets (e.g. digital-retail stores) reload or re-render right
    after they appear, wiping anything typed. Wait until the form looks the same
    for 2 s in a row before filling."""
    last = None
    for _ in range(8):
        f = await ev(frame, "__dlb.findLeadForm()")
        sig = (frame.url, tuple(x["role"] for x in f["fields"])) if f else None
        if sig and sig == last:
            return
        last = sig
        await page.wait_for_timeout(1000)


async def refill_by_role(frame: Frame, res: Result) -> None:
    """Re-find each text field by role (fresh selectors) and type into it again.
    Used when values vanish because the form re-rendered while being filled."""
    for _ in range(3):
        form = await ev(frame, "__dlb.findLeadForm()")
        if not form:
            return
        missing = 0
        for f in form["fields"]:
            want = expected_value(f["role"], res)
            if want is None or (f["role"] == "phone" and (f["maxlength"] or 99) <= 4):
                continue
            loc = frame.locator(f["sel"]).first
            try:
                if (await loc.input_value()).strip():
                    continue
                missing += 1
                await type_into(loc, want)
            except PWError:
                missing += 1
        if not missing:
            return
        log(f"form lost {missing} value(s) - re-typed them, checking again")
        await frame.page.wait_for_timeout(1500)


async def verify_and_fix(frame: Frame, container: str, res: Result) -> None:
    """Some forms re-render while being filled (e.g. picking "contact me by
    email" adds/re-orders inputs), so values land in the wrong box or get cut
    off. Re-scan the form and fix any field whose value isn't what it should be."""
    for _ in range(2):
        form = await ev(frame, "__dlb.findLeadForm()")
        if not form:
            return
        bad = []
        for f in form["fields"]:
            want = expected_value(f["role"], res)
            if want is None or (f["role"] == "phone" and (f["maxlength"] or 99) <= 4):
                continue
            loc = frame.locator(f["sel"]).first
            try:
                got = await loc.input_value()
            except PWError:
                continue
            ok = re.sub(r"\D", "", got) == want if f["role"] in ("phone", "zip") else got.strip().lower() == want.lower()
            if not ok:
                bad.append((f, loc, got, want))
        for f, loc, got, want in bad:
            log(f"fixing {f['role']} field: had {got[:30]!r}")
            try:
                await loc.fill(want)
            except PWError:
                pass
        if not bad:
            return
        await frame.page.wait_for_timeout(500)


async def fill_fields(frame: Frame, fields: list, res: Result, only_empty: bool = False) -> list:
    # dropdowns first: choices like "Contact me by" can add or re-order inputs
    fields = sorted(fields, key=lambda f: 0 if f["role"] == "select" else 1)
    phones = [f for f in fields if f["role"] == "phone"]
    split_phone = len(phones) >= 3 and all((f["maxlength"] or 99) <= 4 for f in phones[:3])
    radio_groups: dict[str, list] = {}
    filled = []
    for f in fields:
        role = f["role"]
        if role == "radio":
            radio_groups.setdefault(f.get("name") or f["sel"], []).append(f)
            continue
        if only_empty and role in ("first", "last", "fullname", "email", "phone", "zip", "comments") and not f.get("empty", True):
            continue
        loc = frame.locator(f["sel"]).first
        try:
            if role in ("first", "last", "fullname", "email"):
                await type_into(loc, LEAD[role])
            elif role == "phone":
                if split_phone:
                    idx = phones.index(f)
                    if idx >= 3:
                        continue
                    await type_into(loc, ["847", "654", "3210"][idx])
                else:
                    await type_into(loc, LEAD["phone"])
                    if re.sub(r"\D", "", await loc.input_value()) != LEAD["phone"]:
                        await loc.fill("847-654-3210")
            elif role == "zip":
                if not res.dealer_zip:
                    continue
                await type_into(loc, res.dealer_zip)
            elif role == "comments":
                if (await loc.input_value()).strip():
                    continue
                await loc.fill(LEAD["comments"])
            elif role == "select":
                opts = [o for o in f.get("options", []) if o["value"] and not re.search(r"select|choose|--|please", o["text"], re.I)]
                current = await loc.input_value()
                if not opts or (current and any(o["value"] == current for o in opts)):
                    continue
                pick = pick_option(f["desc"], opts)
                await loc.select_option(value=pick["value"])
            elif role == "checkbox":
                if not (f["required"] or CONSENT_RE.search(f.get("label", ""))) or f.get("checked"):
                    continue
                try:
                    await loc.check(timeout=3000)
                except PWError:
                    await loc.evaluate("el => el.click()")
            else:
                continue
            filled.append(f"{role}:{f['desc'][:40]}")
        except PWError as e:
            log(f"could not fill {role} ({f['desc'][:40]}): {str(e).splitlines()[0][:120]}")
    # radio groups (contact preference etc.): prefer email, else "no", else the first
    for name, group in radio_groups.items():
        if any(g.get("checked") for g in group):
            continue
        pick = (next((g for g in group if EMAIL_PREF_RE.search(g.get("label", "") + " " + g.get("value", ""))), None)
                or next((g for g in group if re.fullmatch(r"\s*no\s*", g.get("label", "") or g.get("value", ""), re.I)), None)
                or group[0])
        try:
            loc = frame.locator(pick["sel"]).first
            try:
                await loc.check(timeout=3000)
            except PWError:
                await loc.evaluate("el => el.click()")
            filled.append(f"radio:{name[:20]}={pick.get('label') or pick.get('value')}")
        except PWError as e:
            log(f"could not pick radio {name}: {str(e).splitlines()[0][:120]}")
    log(f"filled {len(filled)} fields: {', '.join(x.split(':')[0] for x in filled)}")
    return filled


async def frame_success(page: Page) -> list[str]:
    out = []
    for fr in page.frames:
        out += await ev(fr, "__dlb.successSentences()", []) or []
    return out


async def submit_and_confirm(page: Page, frame: Frame, form: dict, res: Result, out_dir: Path) -> None:
    res.stage = "submit"
    before_set = set(await frame_success(page))
    start_url = page.url
    posts: list = []

    def on_response(r):
        try:
            if r.request.method in ("POST", "PUT") and r.request.resource_type in ("xhr", "fetch", "document"):
                posts.append({"url": r.url[:160], "status": r.status})
        except Exception:
            pass

    page.on("response", on_response)
    step = form
    step_sig = None
    unconfirmed_hint: list = []
    deadline = time.time() + 45
    validation_retry_done = False
    alt_submit_done = False
    gates_done = 0

    async def click_submit(st) -> None:
        # Custom-styled consent boxes hide the real <input>, so they can be
        # missed while filling. Tick any unchecked consent box right before submitting.
        for b in await ev(frame, f"__dlb.uncheckedBoxes({json.dumps(st['container'])})", []) or []:
            if CONSENT_RE.search(b["label"]):
                log(f"ticking consent box: {b['label'][:50]!r}")
                try:
                    await frame.locator(b["sel"]).first.evaluate("el => el.click()")
                except PWError:
                    pass
        await set_required_selects(frame, st["container"])
        if st.get("submit"):
            log(f"clicking {'submit' if res.steps == 0 else 'next step'}: {st.get('submitText')!r}")
            if await safe_click(frame, st["submit"]):
                return
        if await ev(frame, f"__dlb.requestSubmit({json.dumps(st['container'])})"):
            log("no clickable submit button, submitted the form element directly")
            return
        log("no clickable submit button, pressing Enter in the email field")
        email = next((f for f in st["fields"] if f["role"] == "email"), None)
        if email:
            try:
                await frame.locator(email["sel"]).first.press("Enter", timeout=5000)
            except PWError:
                log("could not press Enter in the email field either")

    await click_submit(step)
    res.steps = 1
    last_click = time.time()
    csel = json.dumps(form["container"])

    while time.time() < deadline and res.status not in ("CONFIRMED", "BLOCKED"):
        await page.wait_for_timeout(1000)
        # 1) thank-you text that wasn't on the page before the click
        new = [s for s in await frame_success(page) if s not in before_set]
        if new:
            near = await ev(frame, f"__dlb.successNear({csel})", []) or []
            gone = not await ev(frame, f"__dlb.formStillPresent({csel})", False)
            if gone or any(s not in before_set for s in near) or len(new) and step is not form:
                res.status = "CONFIRMED"
                res.confirmation_evidence = new[:5]
                break
            unconfirmed_hint = new[:3]
        # 2) redirected to a thank-you URL
        u = urlparse(page.url)
        if page.url != start_url and THANKS_URL_RE.search(u.path + "?" + u.query):
            res.status = "CONFIRMED"
            res.confirmation_evidence = [f"redirected to {page.url}"]
            break
        # 3) CAPTCHA challenge popped up
        for fr in page.frames:
            if "captcha-challenge" in (await ev(fr, "__dlb.captchaSignals()", []) or []):
                res.status, res.detail = "BLOCKED", "CAPTCHA challenge shown after submit"
        if res.status == "BLOCKED":
            break
        if time.time() - last_click < 3:
            continue
        # 4a) consent gate popped up after submit (checkboxes + Submit): tick and confirm
        if gates_done < 2:
            gated = False
            for fr in [frame] + [f for f in page.frames if f is not frame and CHAT_FRAME_RE.search(f.url)]:
                gate = await ev(fr, f"__dlb.consentGate({csel if fr is frame else 'null'})")
                if gate:
                    gates_done += 1
                    log(f"consent step: ticking {len(gate['boxes'])} box(es), clicking {gate['submitText']!r}")
                    for b in gate["boxes"]:
                        try:
                            await fr.locator(b).first.evaluate("el => el.click()")
                        except PWError:
                            pass
                    await page.wait_for_timeout(500)
                    await safe_click(fr, gate["submit"])
                    last_click = time.time()
                    deadline = max(deadline, time.time() + 20)
                    gated = True
                    break
            if gated:
                continue
        if time.time() - last_click < 4:
            continue
        # 4) multi-step widget: a new step with a different button/fields appeared
        nxt = await ev(frame, f"__dlb.nextStep({csel}, {'true' if CHAT_FRAME_RE.search(frame.url) else 'false'})")
        if nxt and res.steps < 5:
            sig = (nxt["submitText"], tuple(f["role"] + f["desc"] for f in nxt["fields"]))
            first_sig = (form["submitText"], tuple(f["role"] + f["desc"] for f in form["fields"]))
            same_button_no_fields = nxt["submitText"] == step.get("submitText") and not nxt["fields"]
            if sig != first_sig and sig != step_sig and not same_button_no_fields:
                step_sig = sig
                log(f"next step detected ({len(nxt['fields'])} fields, button {nxt['submitText']!r})")
                res.form_fields += await fill_fields(frame, nxt["fields"], res, only_empty=True)
                step = nxt
                csel = json.dumps(nxt["container"])
                await click_submit(step)
                res.steps += 1
                last_click = time.time()
                deadline = max(deadline, time.time() + 20)
                continue
        # 5) nothing happened at all 8 s after the click: the click may have hit a
        #    decorative element. Try native form submission / Enter once.
        if not alt_submit_done and time.time() - last_click > 8 and await ev(frame, f"__dlb.formStillPresent({csel})") \
                and not (await ev(frame, f"__dlb.fieldErrors({csel})", []) or []):
            alt_submit_done = True
            caps = []
            for fr in page.frames:
                caps += await ev(fr, "__dlb.captchaSignals()", []) or []
            if "captcha-checkbox" in caps:
                res.status, res.detail = "BLOCKED", "form requires a CAPTCHA ('verify you are human') - not automated by design"
                break
            log("no reaction to the click -> submitting the form natively")
            if not await ev(frame, f"__dlb.requestSubmit({csel})"):
                last_text = next((f for f in reversed(step["fields"]) if f["role"] in ("phone", "email", "fullname", "last", "zip")), None)
                if last_text:
                    try:
                        await frame.locator(last_text["sel"]).first.press("Enter")
                    except PWError:
                        pass
            last_click = time.time()
            continue
        # 6) validation errors: tick consent boxes and resubmit once
        if not validation_retry_done and await ev(frame, f"__dlb.formStillPresent({csel})"):
            errs = await ev(frame, f"__dlb.fieldErrors({csel})", []) or []
            if errs:
                validation_retry_done = True
                log(f"validation errors: {errs[:3]} -> fixing fields, ticking consent boxes, resubmitting")
                await verify_and_fix(frame, step["container"], res)
                for b in await ev(frame, f"__dlb.uncheckedBoxes({csel})", []) or []:
                    if CONSENT_RE.search(b["label"]) or not b["label"]:
                        try:
                            await frame.locator(b["sel"]).first.evaluate("el => el.click()")
                        except PWError:
                            pass
                await click_submit(step)
                last_click = time.time()

    page.remove_listener("response", on_response)
    res.post_requests = posts[-8:]
    await shot(page, res, out_dir, "after_submit")

    if res.status == "CONFIRMED":
        log(f"CONFIRMED: {res.confirmation_evidence[0][:120]!r}")
        return
    if res.status == "BLOCKED":
        log(f"BLOCKED: {res.detail}")
        return
    gone = not await ev(frame, f"__dlb.formStillPresent({csel})", False)
    errs = await ev(frame, f"__dlb.fieldErrors({csel})", []) or []
    await dump_dom(page, frame, out_dir, "not_confirmed")
    caps = []
    for fr in page.frames:
        caps += await ev(fr, "__dlb.captchaSignals()", []) or []
    if caps:
        res.status = "BLOCKED"
        res.detail = "form is protected by a CAPTCHA ('verify you are human') - not automated by design"
        log(f"BLOCKED: {res.detail}")
        return
    rejected = []
    for fr in page.frames:
        rejected += await ev(fr, "__dlb.rejectSentences()", []) or []
    if rejected:
        res.status = "NOT_CONFIRMED"
        res.detail = f"site rejected the submission: {rejected[0][:150]!r}"
        log(f"NOT CONFIRMED: {res.detail}")
        return
    res.status = "NOT_CONFIRMED"
    res.detail = (
        f"no confirmation message seen after {res.steps} step(s); form {'disappeared' if gone else 'still visible'}"
        + (f"; errors: {errs[:3]}" if errs else "")
        + (f"; thank-you text elsewhere on page: {unconfirmed_hint}" if unconfirmed_hint else "")
    )
    log(f"NOT CONFIRMED: {res.detail}")


# ----------------------------------------------------------------------- main
async def new_context(pw, headed: bool):
    browser = None
    last_err = None
    for channel in ("chrome", None):  # prefer the real installed Chrome
        try:
            kw = {"headless": not headed}
            if channel:
                kw["channel"] = channel
            if ENGINE == "playwright":
                kw["args"] = ["--disable-blink-features=AutomationControlled"]
            browser = await pw.chromium.launch(**kw)
            break
        except PWError as e:
            last_err = e
    if browser is None:
        raise RuntimeError(f"could not launch a browser: {last_err}")
    ctx_kw = {"viewport": {"width": 1440, "height": 900}, "locale": "en-US", "timezone_id": "America/Chicago"}
    ctx = await browser.new_context(**ctx_kw)
    if ENGINE == "playwright":
        await ctx.add_init_script(STEALTH_JS)
    return browser, ctx


async def attempt(pw, url: str, headed: bool, dry_run: bool, out_dir: Path) -> Result:
    res = Result(homepage=url, headed=headed)
    t0 = time.time()
    browser, ctx = await new_context(pw, headed)
    page = await ctx.new_page()
    page.set_default_timeout(15000)
    log(f"engine={ENGINE} headed={headed}")
    try:
        res.stage = "homepage"
        await goto(page, url)
        res.dealer_zip = await ev(page.main_frame, "__dlb.getDealerZip()")
        log(f"homepage loaded: {page.url} (dealer ZIP: {res.dealer_zip})")
        await find_inventory(page, res)
        skip: set = set()
        frame, form = await open_vehicle_with_form(page, res, skip)
        vdp_url = res.vehicle_url
        first_detail = ""
        for n in range(1, MAX_SUBMISSIONS + 1):
            if not res.dealer_zip:
                res.dealer_zip = await ev(page.main_frame, "__dlb.getDealerZip()")
            log(f"lead form found (score {form['score']}, {len(form['fields'])} fields, frame={frame.url[:70]})")
            res.stage = "fill"
            await wait_form_stable(page, frame)
            fresh = await ev(frame, "__dlb.findLeadForm()")
            if fresh and fresh["score"] >= form["score"] - 2:
                form = fresh  # selectors from the settled form, not the first render
            res.form_fields = await fill_fields(frame, form["fields"], res)
            await verify_and_fix(frame, form["container"], res)
            await refill_by_role(frame, res)
            await shot(page, res, out_dir, "before_submit" if n == 1 else f"before_submit_{n}")
            if dry_run:
                res.status, res.detail = "NOT_CONFIRMED", "dry run: form filled, not submitted"
                break
            res.status = "FAILED"
            await submit_and_confirm(page, frame, form, res, out_dir)
            res.submissions = n
            if res.status == "CONFIRMED" and n > 1:
                res.detail = f"confirmed on inquiry form #{n}; form #1: {first_detail}"
            elif res.status == "CONFIRMED":
                res.detail = ""
            captcha = res.status == "BLOCKED" and "CAPTCHA" in res.detail
            if (res.status != "NOT_CONFIRMED" and not captcha) or n == MAX_SUBMISSIONS:
                break
            # Not confirmed: the page may offer another inquiry form (a different
            # CTA). Try it once, on the same vehicle page.
            log("not confirmed -> looking for another inquiry form on the same vehicle page")
            first_detail, first_status = res.detail, res.status
            try:
                await goto(page, vdp_url)
                res.stage = "form"
                found = await locate_form(page, skip)
            except Blocked:
                log("blocked while reopening the vehicle page - keeping the first result")
                res.status, res.detail = first_status, first_detail
                break
            if not found:
                log("no other inquiry form on this vehicle page")
                res.status, res.detail = first_status, first_detail
                break
            frame, form = found
    except Blocked as e:
        res.status, res.detail = "BLOCKED", str(e)
        log(f"BLOCKED at {res.stage}: {e}")
        await shot(page, res, out_dir, f"blocked_{res.stage}")
    except Exception as e:  # noqa: BLE001 - report, don't crash the batch
        res.status, res.detail = "FAILED", f"{type(e).__name__}: {str(e).splitlines()[0][:300]}"
        if "dealership" in res.detail:   # parked / for-sale / non-dealer domain: not a tool failure
            res.status, res.detail = "NOT_A_DEALER", str(e).splitlines()[0][:300]
        log(f"FAILED at {res.stage}: {res.detail}")
        await shot(page, res, out_dir, f"failed_{res.stage}")
    finally:
        res.seconds = round(time.time() - t0, 1)
        await browser.close()
    return res


async def run_site(url: str, out_root: Path, headed: bool = True, dry_run: bool = False,
                   auto_headed: bool = True) -> Result:
    global _LOG_FH
    if not re.match(r"https?://", url):
        url = "https://" + url
    slug = re.sub(r"[^a-z0-9.-]+", "_", urlparse(url).netloc.lower()) or "site"
    out_dir = out_root / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    OUT_DIR_HOLDER[0] = out_dir
    _LOG_FH = (out_dir / "log.txt").open("a")
    try:
        async with async_playwright() as pw:
            res = await attempt(pw, url, headed, dry_run, out_dir)
            # Bot walls that reject headless browsers usually let a visible one through.
            # Some sites also serve headless browsers a stripped-down page (no buttons/forms).
            retry = (res.status == "BLOCKED" and res.stage in ("homepage", "inventory", "vehicle", "form")) or \
                    (res.status == "FAILED" and res.stage in ("inventory", "form") and "dealership" not in res.detail)
            if retry and not headed and auto_headed:
                log(f"{res.status.lower()} in headless mode -> retrying with a visible browser window")
                res = await attempt(pw, url, True, dry_run, out_dir)
        (out_dir / "result.json").write_text(json.dumps(asdict(res), indent=2))
    finally:
        _LOG_FH.close()
        _LOG_FH = None
    return res
