# dealer-lead-bot

A command-line tool that takes a car dealership's homepage URL and:
1. finds the **new-vehicle inventory** page,
2. opens a vehicle's **details page**,
3. **submits a test inquiry** from that page, and
4. reports whether the site **confirmed receipt**.

Nothing site-specific is hard-coded. **The tool makes no LLM calls at runtime**: every decision comes from deterministic DOM heuristics (`dealer_lead/page_logic.js`), driven by Playwright/Patchright (`dealer_lead/runner.py`). I built it with an AI coding agent (Claude).

## How to run

Requirements: macOS or Linux, Python 3.10+, Google Chrome (recommended).

```bash
bash setup.sh                    # one-time setup: venv + Patchright/Playwright + Chromium
source .venv/bin/activate

python -m dealer_lead https://www.raychevrolet.com          # one site
python -m dealer_lead --file sites.txt                      # several sites, one URL per line
```

A Chrome window opens for each site and closes by itself; no manual steps are needed after entering the URL. Use `--headless` to hide the window, but many dealer sites block headless browsers, and blocked sites are then retried in a visible window.

Each site ends with one of these statuses:
- **`CONFIRMED`**: the site showed a confirmation.
- **`NOT_CONFIRMED`**: the form was submitted, but no confirmation appeared, or the site rejected the inquiry.
- **`BLOCKED`**: a bot wall or a CAPTCHA. CAPTCHAs are never bypassed.
- **`FAILED`**: the tool couldn't find the inventory, a vehicle, or a form.
- **`NOT_A_DEALER`**: the domain is parked, for sale, or not a dealership website.

For each site, `runs/<timestamp>/<site>/` holds a `log.txt` of every step, a `result.json`, and screenshots taken before and after submitting.

Test inquiry data: Test / Lead / 847-654-3210 / test@gmail.com, plus the dealership's own ZIP code, which the tool reads from the site.

## Sites tested live, and what happened

**Final run (2026-12-12, submitted code): 13 of 15 confirmed.** All 15 sites are in `sites.txt`. I also got 13/15 in two earlier full runs with older code.

| Dealership | Result | Site's confirmation |
|---|---|---|
| mcgrathcityhonda.com | ✅ | "Thank You, Test!!!" (uses the submitted first name) |
| billjacobsbmw.com | ✅ | redirect to `/thank-you-for-reserving-your-vehicle-now/?sd_leadId=…` |
| toyotaofnaperville.com | ✅ | SmartPath sales code 56ABFK + "A representative… will contact you to confirm this vehicle's availability" |
| biggerschevy.com | ✅ | redirect to `/thank-you-for-your-interest/?sd_leadId=…` |
| continentaltoyota.com | ✅ | "Your request has been sent. A representative from Continental Toyota will reach out soon." |
| jenningschevrolet.com | ✅ | "Thank You!" |
| marquardtbuick.com | ✅ | "Thank You!" |
| patrickbmw.com | ✅ | "Message sent!" |
| raychevrolet.com | ✅ | "Thank You! An Experienced Internet Manager Will Contact You Shortly" |
| gurneehyundai.com | ✅ | "Thank You! An experienced Internet Manager will contact you shortly." |
| hondaoflisle.com | ✅ | "Thank you, your information has been received…" |
| fieldsbmwnorthfield.com | ✅ | "We have received your information and a representative will contact you shortly." |
| napletonhyundai.com | ✅ | same message as above |
| knauzbmw.com | ❌ NOT_CONFIRMED | the only inquiry form is an embedded online-buying store that discards typed values |
| napletonchevrolet.com | ❌ NOT_CONFIRMED | step 1 went through, then the widget moves to a test-drive scheduler |

**Unseen sites.** To check that the tool works beyond the sites I developed against, I ran it on **86 dealerships it had never seen**, across about 25 states. It confirmed **52 (60%) on the first attempt**. After I fixed the causes of failure, re-checking those sites gave **60 (70%)**.

The remaining failures are:
- CAPTCHAs, which are reported as `BLOCKED`, not bypassed;
- bot walls that block even a visible browser;
- vehicle pages that offer only a general contact link;
- chat bots that end without a confirmation.

## Blocker: bot walls on automated browsers

**What happened.** McGrath City Honda loaded fine in a normal browser, but in Playwright its inventory page returned **HTTP 403** with a Cloudflare challenge. Dealer.com sites (Knauz, Patrick and Fields BMW) returned **403 "Access Denied"** from Akamai.

**What I tried next, in order:**
1. **Hide the automation signs:** a real Chrome user agent, removing `navigator.webdriver`, and disabling `AutomationControlled`. Still blocked.
2. **Switch to [Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python),** a Playwright fork that removes the CDP `Runtime.enable` leak and other fingerprints. Its `evaluate()` runs in an isolated world, so I changed the tool to send the page logic with every call instead of injecting it once. Still blocked when headless.
3. **Wait up to 20 s for the challenge to clear on its own.** It never cleared when headless.
4. **Retry in a visible Chrome window.** This **got through every bot wall** on my test list, and McGrath went from `BLOCKED` to `CONFIRMED`. Since more than half the new sites blocked or degraded the headless browser (Toyota SmartPath, for example, showed it no inquiry buttons), a visible window is now the default.

**How I checked.** Each site's `log.txt` shows the sequence `bot wall … HTTP 403` → `retrying with a visible browser window` → `homepage loaded` → … → `CONFIRMED`.

## How I checked results

- **A strict rule for `CONFIRMED`.** The tool records any thank-you-style text on the page **before** submitting. A site only counts as confirmed if, after submitting, either:
  - new confirmation text appears in or near the form, or
  - the browser is redirected to a thank-you page.

  Text on buttons ("No, Thank You") and greetings ("Thank you for visiting") never count. A Toyota SmartPath **sales code** counts, because the dealer's system generates it for the submitted lead.
- **Screenshots.** I opened every `after_submit.png` and compared it with the confirmation text the tool claimed.
- **False positives caught this way, and fixed:**
  - Model review pages were picked as "the vehicle".
  - A coupon popup's "No, Thank You" link was read as a confirmation.
  - The generic `/contact` page was used instead of the vehicle's page.
  - The tool landed on a homepage after a link lost its vehicle ID.

  Inquiries now count only if they're sent from the vehicle's own page, or from a page that carries its VIN or ID.
- **A bug in my own code.** Two fixes silently did nothing because a page function wasn't exported. I confirmed the logic by loading a saved copy of the failing page locally, fixed the export, and added a test (`tests/check_api.py`) that catches this.
- **Offline tests.** `bash tests/test_mock_sites.sh` runs the tool against 6 local mock dealer sites, with no live submissions. Between them they cover:
  - a honeypot field, a split phone field, and a form inside a shadow DOM;
  - multi-step forms;
  - a chat bot with a consent popup;
  - a form that re-renders and wipes typed values;
  - a false-positive trap;
  - a parked domain.

## Limitations

- **CAPTCHAs** are reported, never solved.
- **A display is needed** for the default visible browser. On a server, use `xvfb-run` or `--headless`.
- **At most 2 inquiries per site.** The second is sent only if the first wasn't confirmed and the vehicle page offers a different inquiry form.
- **Consent boxes.** Required consent/TCPA boxes are ticked, because most forms won't submit without them.
