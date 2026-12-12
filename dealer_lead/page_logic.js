// Page-side heuristics, evaluated in every page/frame by the Python runner.
// Pure DOM logic: no network calls, no LLM. Exposes window.__dlb.
// Works across open shadow DOM roots (several dealer widgets render inside them).
(() => {
  if (window.__dlb && window.__dlb.version === 3) return;

  const norm = (s) => (s || "").replace(/\s+/g, " ").trim();
  const low = (s) => norm(s).toLowerCase();

  // ---------------------------------------------------------- DOM utilities
  function allRoots() {
    const roots = [document];
    const walk = (r, depth) => {
      if (depth > 6) return;
      for (const el of r.querySelectorAll("*")) {
        if (el.shadowRoot) { roots.push(el.shadowRoot); walk(el.shadowRoot, depth + 1); }
      }
    };
    walk(document, 0);
    return roots;
  }
  const qsa = (sel, roots) => (roots || allRoots()).flatMap((r) => [...r.querySelectorAll(sel)]);
  const deepQuery = (sel) => { for (const r of allRoots()) { const el = r.querySelector(sel); if (el) return el; } return null; };
  const parentOf = (e) => e.parentElement || (e.getRootNode && e.getRootNode().host) || null;

  function isVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    // Off-screen tricks used by honeypots (left:-9999px etc.)
    if (r.right < -100 || r.bottom < -3000 || r.left > window.innerWidth + 3000) return false;
    let e = el;
    while (e && e.nodeType === 1) {
      const s = getComputedStyle(e);
      if (s.display === "none" || s.visibility === "hidden" || parseFloat(s.opacity) === 0) return false;
      if (e.getAttribute("aria-hidden") === "true" && e !== document.body) return false;
      e = parentOf(e);
    }
    return true;
  }

  // Same dealership = same registrable domain, so smartpath.dealer.com or
  // shop.dealer.com count as the dealer's own site.
  const baseDomain = (h) => h.replace(/^www\./, "").split(".").slice(-2).join(".");
  const sameSite = (href) => {
    try {
      const u = new URL(href, location.href);
      return /^https?:$/.test(u.protocol) && baseDomain(u.hostname) === baseDomain(location.hostname);
    } catch (e) { return false; }
  };

  // ---------------------------------------------------------------- inventory
  function findInventoryLinks() {
    const out = new Map();
    for (const a of qsa("a[href]")) {
      const href = a.href;
      if (!sameSite(href) || /^(mailto|tel|javascript|#)/i.test(a.getAttribute("href"))) continue;
      const u = new URL(href);
      const text = low(a.textContent || a.getAttribute("title") || a.getAttribute("aria-label"));
      const path = low(decodeURIComponent(u.pathname + u.search));
      let s = 0;
      if (/\bnew\b/.test(text)) s += 3;
      if (/^(view |shop |browse |search |see )?(all )?new (inventory|vehicles|cars|cars & trucks|cars and trucks|.*inventory)$/.test(text)) s += 8;
      if (/^(shop|browse|search|view) (all )?inventory$/.test(text)) s += 2;
      if (/new-inventory|new-vehicles|searchnew\.aspx|\/inventory\/new|\/new-cars|\/cars\/new|\/search\/new|\/new\/?$|[?&](type|condition|tp|search|listingtype|saleclass)=new|\/new-for-sale|\/new-[a-z-]+-for-sale|vehiclesearchresults.*new/.test(path)) s += 6;
      if (/used|pre-?owned|certified|cpo|special|offer|incentive|lease|service|parts|finance|credit|trade|value|transit|coming-soon|commercial|fleet|compare|research|showroom|blog|review|schedule|career|about|contact|direction|hours|coupon|accessor|wholesale|rental/.test(text + " " + path)) s -= 6;
      // Model-filtered pages work, but "all new" is better.
      if (/[?&](md|model|mo|makemodel|year|yr|trim|body)=/.test(path) || /new-[a-z]+-[a-z0-9_]+\/?$/.test(u.pathname.toLowerCase()) && !/new-(inventory|vehicles|cars)/.test(path)) s -= 3;
      if (s <= 3) continue;
      const prev = out.get(href);
      if (!prev || prev.score < s) out.set(href, { href, text: norm(a.textContent).slice(0, 60), score: s });
    }
    return [...out.values()].sort((a, b) => b.score - a.score).slice(0, 8);
  }

  // ----------------------------------------------------------------- vehicles
  const VIN_RE = /\b[A-HJ-NPR-Z0-9]{17}\b/i;
  function vehicleLinkScore(href) {
    if (!sameSite(href)) return -1;
    const u = new URL(href);
    const p = decodeURIComponent(u.pathname).toLowerCase();
    if (/review|research|showroom|model-?info|brochure|incentive|offers?\b|build-?and-?price|\/specs?\b/.test(p)) return -1;
    if (/search|inventory\/?$|\/new-inventory\/?(index\.htm)?$|searchnew|\.pdf$|window-sticker|sticker|carfax|compare|finance|credit|trade|schedule|service|specials?\b|\/saves|how-it-works/.test(p)) return -1;
    if (/[?&]trade=true/.test(u.search)) return -1;
    let s = 0;
    if (VIN_RE.test(p) || /[?&]vin=[A-HJ-NPR-Z0-9]{17}/i.test(u.search)) s += 5;
    if (/\b(19|20)\d{2}\b/.test(p)) s += 2;
    if (/vehicle-?details|vehicledetails|\/vdp|\/auto\/|\/viewdetails|\/details?\b|\/vehicle\/|\/inventory\/(new|used)?[-/]|\/new\/[a-z-]+\/[a-z0-9-]+|\.htm$/.test(p)) s += 3;
    if (/\/\d{5,}\/?$|-id\d+|\/\d{6,}|[0-9a-f]{32}/.test(p)) s += 2;
    // query-string detail pages, e.g. default.asp?page=xNewInventoryDetail&id=19422995
    if (/(inventory|vehicle)_?detail|vdp/i.test(u.search) && /[?&](id|vehicleid|vid|oid)=\d{5,}/i.test(u.search)) s += 6;
    if (/used|certified|pre-?owned/.test(p)) s -= 3;
    return s;
  }
  function findVehicleLinks() {
    const seen = new Map();
    for (const a of qsa("a[href]")) {
      const sc = vehicleLinkScore(a.href);
      if (sc < 5) continue;
      const clean = a.href.split("#")[0];
      const u = new URL(clean);
      const vinQ = u.search.match(/[?&]vin=([A-HJ-NPR-Z0-9]{17})/i);
      const idQ = u.search.match(/[?&](id|vehicleid|vid)=(\d{5,})/i);
      const key = vinQ ? u.origin + u.pathname + "|" + vinQ[1].toUpperCase()
        : idQ ? u.origin + u.pathname + "|" + idQ[2] : clean.split("?")[0];
      const vis = isVisible(a);
      const score = sc + (vis ? 2 : 0) + (a.querySelector("img") ? 1 : 0);
      const prev = seen.get(key);
      // keep query string when the vehicle id lives there (?vin=...), drop it otherwise
      const href = vinQ || idQ ? clean : clean.split("?")[0];
      if (!prev || prev.score < score) seen.set(key, { href, score, text: norm(a.textContent).slice(0, 80) });
    }
    // Result pages list many vehicles with the same URL shape; keep the
    // dominant shape (host + first path segment) to avoid random promo links.
    const groups = {};
    for (const v of seen.values()) {
      const u = new URL(v.href);
      const seg = u.host + "/" + (u.pathname.split("/").filter(Boolean)[0] || "");
      (groups[seg] = groups[seg] || []).push(v);
    }
    let best = [];
    for (const g of Object.values(groups)) if (g.length > best.length) best = g;
    if (best.length < 2) best = [...seen.values()];
    return best.sort((a, b) => b.score - a.score).slice(0, 10);
  }

  // Inventory landing pages that only show model tiles (".../inventory/new/toyota/rav4?...")
  function inventorySubLinks() {
    const base = location.pathname.replace(/\/$/, "").toLowerCase();
    const out = [];
    for (const a of qsa("a[href]")) {
      if (!sameSite(a.href)) continue;
      const u = new URL(a.href);
      const p = u.pathname.replace(/\/$/, "").toLowerCase();
      if (p.startsWith(base + "/") && p.split("/").length - base.split("/").length <= 2 && !/used|certified/.test(p)) out.push(a.href);
    }
    return [...new Set(out)].slice(0, 3);
  }

  // ---------------------------------------------------------------- dealer zip
  function getDealerZip() {
    const found = [];
    for (const s of document.querySelectorAll('script[type="application/ld+json"]')) {
      const m = (s.textContent || "").match(/"postalCode"\s*:\s*"(\d{5})/);
      if (m) found.push(m[1]);
    }
    for (const el of document.querySelectorAll('[itemprop="postalCode"], .postal-code')) {
      const m = (el.textContent || "").match(/\b\d{5}\b/);
      if (m) found.push(m[0]);
    }
    if (found.length) return found[0];
    const text = document.body ? document.body.innerText : "";
    const m = text.match(/,?\s(?:A[LKZR]|C[AOT]|D[EC]|FL|GA|HI|I[ADLN]|K[SY]|LA|M[ADEINOST]|N[CDEHJMVY]|O[HKR]|PA|RI|S[CD]|T[NX]|UT|V[AT]|W[AIVY])\.?,?\s+(\d{5})(?:-\d{4})?\b/);
    if (m) return m[1];
    for (const a of document.querySelectorAll('a[href*="maps"], iframe[src*="maps"]')) {
      const m2 = decodeURIComponent(a.href || a.src || "").match(/\b[A-Z]{2}[+\s,]+(\d{5})\b/);
      if (m2) return m2[1];
    }
    return null;
  }

  // -------------------------------------------------------------------- forms
  function labelText(el) {
    const root = el.getRootNode ? el.getRootNode() : document;
    const parts = [];
    if (el.id && root.querySelectorAll) {
      for (const l of root.querySelectorAll(`label[for="${CSS.escape(el.id)}"]`)) parts.push(l.textContent);
    }
    const wrap = el.closest("label");
    if (wrap) parts.push(wrap.textContent);
    const lb = el.getAttribute("aria-labelledby");
    if (lb && root.getElementById) for (const id of lb.split(/\s+/)) { const n = root.getElementById(id); if (n) parts.push(n.textContent); }
    // Floating-label patterns: label text sits next to the input in a small wrapper.
    if (!parts.length && el.parentElement) {
      const t = norm(el.parentElement.textContent);
      if (t && t.length < 60) parts.push(t);
      else if (el.parentElement.parentElement) {
        const t2 = norm(el.parentElement.parentElement.textContent);
        if (t2 && t2.length < 60) parts.push(t2);
      }
    }
    return norm(parts.join(" ")).slice(0, 200);
  }

  function descriptor(el) {
    return low([
      el.name, el.id, el.getAttribute("placeholder"), el.getAttribute("aria-label"),
      el.getAttribute("autocomplete"), el.getAttribute("data-name"), el.getAttribute("title"), labelText(el),
    ].filter(Boolean).join(" | "));
  }

  function isHoneypot(el, d) {
    if (/do not (enter|fill|complete|change)|leave (this )?(field )?(blank|empty)|honey|hp_|email_catch|catch_?all|robot|spam|bot[_-]?check/.test(d)) return true;
    if (el.closest('.email_catch, [class*="honeypot"], [class*="hp-"], [style*="-9999"]')) return true;
    const t = (el.getAttribute("type") || "").toLowerCase();
    // custom-styled checkboxes/radios are often hidden inputs with tabindex=-1; only text fields count
    if (t !== "checkbox" && t !== "radio" && el.getAttribute("tabindex") === "-1" && !isVisible(el)) return true;
    return false;
  }

  function classify(el) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute("type") || "text").toLowerCase();
    const d = descriptor(el);
    if (isHoneypot(el, d)) return "honeypot";
    if (tag === "select") return "select";
    if (tag === "textarea") return "comments";
    if (type === "checkbox") return "checkbox";
    if (type === "radio") return "radio";
    if (["submit", "button", "image", "reset", "file", "hidden", "search", "password", "range", "color", "date", "time", "datetime-local"].includes(type)) return null;
    // Ignore the descriptor's long label part for name detection if a short attribute decides it.
    if (/middle|mname|m_name|initial/.test(low(el.name + " " + el.id + " " + (el.getAttribute("placeholder") || "") + " " + (el.getAttribute("aria-label") || "")))) return "other";
    if (/first|fname|given|f_name/.test(d) && /last|lname|surname/.test(d) && !/firstname|first.?name|fname/.test(low(el.name + " " + el.id))) return "fullname";
    if (/first|fname|given|f_name/.test(d)) return "first";
    if (/last|lname|surname|family|l_name/.test(d)) return "last";
    if (type === "email" || /e-?mail/.test(d)) return "email";
    if (type === "tel" || /phone|tel\b|mobile|cell|telephone/.test(d)) return "phone";
    if (/zip|postal/.test(d)) return "zip";
    if (tag === "textarea" || /comment|message|question|inquiry|notes|how can we help|like to know/.test(d)) return "comments";
    if (/(^|[^a-z])name([^a-z]|$)|full.?name|your name|contact.?name/.test(d) && !/user|company|business|dealer|trade|vehicle|stock|model|search/.test(d)) return "fullname";
    return "other";
  }

  // Group fields: real <form>s, plus form-less widgets (ancestor of an email/name field with a button).
  function candidateContainers() {
    const roots = allRoots();
    const set = new Set(qsa("form", roots));
    for (const em of qsa('input[type="email"], input[type="text"], input[type="tel"], input:not([type])', roots)) {
      if (em.closest("form") || !isVisible(em)) continue;
      let c = em.parentElement;
      for (let i = 0; i < 10 && c; i++, c = c.parentElement) {
        if (c.querySelectorAll("input, textarea").length >= 3 && c.querySelector('button, input[type="submit"], [role="button"]')) { set.add(c); break; }
      }
    }
    return [...set];
  }

  function analyzeContainer(c) {
    const fields = [];
    for (const el of c.querySelectorAll("input, textarea, select")) {
      const type = (el.getAttribute("type") || "").toLowerCase();
      if (type === "hidden") continue;
      const role = classify(el);
      if (!role) continue;
      const vis = isVisible(el) || ((role === "checkbox" || role === "radio") && ((el.closest("label") && isVisible(el.closest("label"))) || (el.parentElement && isVisible(el.parentElement))));
      fields.push({ el, role, vis, disabled: el.disabled || el.readOnly, required: el.required || el.getAttribute("aria-required") === "true" || /\*/.test(labelText(el)), desc: descriptor(el).slice(0, 100) });
    }
    const live = fields.filter((f) => f.vis && !f.disabled && f.role !== "honeypot");
    const roles = new Set(live.map((f) => f.role));
    const txt = low(c.textContent).slice(0, 2000);
    let score = 0;
    if (roles.has("email")) score += 4;
    if (roles.has("first") || roles.has("fullname")) score += 3;
    if (roles.has("last")) score += 1;
    if (roles.has("phone")) score += 2;
    if (roles.has("comments")) score += 1;
    if (/subscribe|newsletter|sign up for|log ?in|password|search inventory|keyword/.test(txt) && !roles.has("phone")) score -= 6;
    if (/value your trade|appraisal|credit app|ssn|social security|date of birth|employer|income/.test(txt)) score -= 4;
    if (/availab|e-?price|price|question|interested|inquir|request|contact|test drive|more info/.test(txt)) score += 1;
    if (!roles.has("email") && !roles.has("phone")) score = -99;
    if (!(roles.has("first") || roles.has("fullname") || roles.has("last"))) score -= 5;
    return { container: c, fields, score };
  }

  const SUBMIT_TEXT = /submit|send|request|get (my|your|e|the|today|.{0,20}price)|check|confirm|contact|continue|next|agree|schedule|go\b|ask|inquire|unlock|reveal|finish|done|reserve|price/i;
  function findSubmit(c) {
    let scope = c;
    for (let i = 0; i < 4; i++) {
      const b = findSubmitIn(scope);
      if (b) return b;
      if (!parentOf(scope) || parentOf(scope) === document.body) break;
      scope = parentOf(scope);
    }
    return c.querySelector('button[type="submit"], input[type="submit"]');
  }
  function findSubmitIn(c) {
    const btns = [...c.querySelectorAll('button, input[type="submit"], input[type="button"], input[type="image"], a, [role="button"], div[class*="btn" i], div[class*="button" i], span[class*="btn" i]')]
      .filter((b) => isVisible(b) && norm(b.textContent || b.value).length < 40 && !(b.tagName === "A" && /^https?:/.test(b.getAttribute("href") || "")));
    const typed = btns.filter((b) => (b.getAttribute("type") || "").toLowerCase() === "submit");
    const byText = btns.filter((b) => SUBMIT_TEXT.test(b.textContent || b.value || b.getAttribute("aria-label") || "") && !/close|cancel|back|change|swap|larger text/i.test(b.textContent || ""));
    return byText.find((b) => typed.includes(b)) || typed[0] || byText[byText.length - 1] || null;
  }

  let seq = 0;
  function tag(el) {
    if (!el.dataset.dlb) el.dataset.dlb = `f${Date.now() % 100000}_${seq++}`;
    return `[data-dlb="${el.dataset.dlb}"]`;
  }

  function describeFields(fields) {
    return fields
      .filter((f) => f.role !== "honeypot" && f.vis && !f.disabled)
      .map((f) => {
        const o = { sel: tag(f.el), role: f.role, required: !!f.required, desc: f.desc, maxlength: f.el.maxLength > 0 ? f.el.maxLength : null, empty: !(f.el.value || "").trim() };
        if (f.role === "select") o.options = [...f.el.options].map((op) => ({ value: op.value, text: norm(op.text) })).slice(0, 60);
        if (f.role === "radio") { o.name = f.el.name; o.value = f.el.value; o.label = labelText(f.el).slice(0, 80); o.checked = f.el.checked; }
        if (f.role === "checkbox") { o.label = labelText(f.el).slice(0, 200); o.checked = f.el.checked; }
        return o;
      });
  }

  // Best lead form in this document (incl. shadow roots), with selectors to fill.
  function findLeadForm() {
    const ranked = candidateContainers().map(analyzeContainer).filter((r) => r.score > 0).sort((a, b) => b.score - a.score);
    if (!ranked.length) return null;
    const best = ranked[0];
    const submit = findSubmit(best.container);
    return {
      score: best.score,
      container: tag(best.container),
      submit: submit ? tag(submit) : null,
      submitText: submit ? norm(submit.textContent || submit.value).slice(0, 40) : null,
      fields: describeFields(best.fields),
    };
  }

  // Multi-step widgets: after a step is submitted, find what the next step asks
  // for. Look for a visible primary button and the fields around it.
  function nextStep(prevContainerSel, wide) {
    const prev = deepQuery(prevContainerSel);
    let scope = prev && prev.isConnected ? prev : null;
    // widen to the dialog / tray / modal holding the form, the step may re-render
    if (scope) {
      let e = scope;
      for (let i = 0; i < 8 && parentOf(e) && parentOf(e) !== document.body; i++) {
        e = parentOf(e);
        const cls = low((e.className && e.className.baseVal === undefined ? e.className : "") + " " + (e.getAttribute("role") || "") + " " + e.id);
        if (/modal|dialog|tray|drawer|popup|overlay|lightbox|slide/.test(cls)) { scope = e; break; }
      }
    }
    let scopes = scope ? [scope] : qsa('[role="dialog"], dialog, .modal, [class*="modal"], [class*="tray"], [class*="drawer"], [id*="tray"]').filter(isVisible);
    // chat widgets replace the card with a new one (e.g. a consent card): look at the whole chat window
    if (!scopes.length && wide && document.body) scopes = [document.body];
    for (const s of scopes) {
      const a = analyzeContainer(s);
      const fields = describeFields(a.fields).filter((f) => f.empty || f.role === "checkbox" || f.role === "radio" || f.role === "select");
      const btn = findSubmit(s);
      if (btn && isVisible(btn)) {
        return { container: tag(s), submit: tag(btn), submitText: norm(btn.textContent || btn.value).slice(0, 40), fields };
      }
    }
    return null;
  }

  // Buttons/links that open a lead form (modal, drawer or in-page).
  function findLeadCtas() {
    const out = [];
    const rx = /(confirm|check) availability|is (it|this) (still )?available|\bget\b.{0,25}\b(e-?price|price|quote|info)|request (a |more )?(info|information|quote|price|details)|contact us|^contact$|ask (a |us a )?question|i'?m interested|more info|unlock|inquire|availability|lock in|price alert|email us|send.*(message|inquiry)|test drive/i;
    for (const el of qsa('a, button, [role="button"], input[type="button"]')) {
      if (!isVisible(el)) continue;
      const t = norm(el.textContent || el.value || el.getAttribute("aria-label"));
      if (!t || t.length > 60 || !rx.test(t)) continue;
      const href = el.getAttribute && el.getAttribute("href");
      if (href && /^(tel|sms|mailto):/i.test(href)) continue;
      if (/text us|sms|chat|trade|credit|financ|schedule service|track price/i.test(t)) continue;
      let s = 0;
      if (/availab/i.test(t)) s += 5;
      if (/e-?price|price|quote/i.test(t)) s += 4;
      if (/request|info|question|interested|inquire/i.test(t)) s += 3;
      if (/contact/i.test(t)) s += 1;
      if (/test drive/i.test(t)) s -= 2;  // last resort, but still an inquiry form
      // digital-retail / price-unlock flows are deal builders, not inquiry forms: try them last
      if (/unlock|reveal|create (a )?deal|instant price|get started|buy online|start (buying|purchase)/i.test(t)) s -= 4;
      if (href && /^https?:/i.test(el.href) && !sameSite(el.href)) s -= 5;
      out.push({ sel: tag(el), text: t, score: s });
    }
    return out.sort((a, b) => b.score - a.score).slice(0, 8);
  }

  // -------------------------------------------------------------- page state
  const SUCCESS_RE = /thank\s*you|thanks (for|so much|!)|we(?:'ve| have) (received|got)|has been (sent|submitted|received)|was (sent|submitted|received) successfully|successfully (sent|submitted|received)|submission (was )?(successful|received|complete)|request (has been|was|is) (sent|received|submitted)|we(?:'ll| will) (be in touch|contact you|get back|reach out|respond)|(someone|a representative|our team|a member|manager).{0,60}(will|shortly).{0,30}(contact|in touch|reach)|message (was |has been )?sent|inquiry (has been|was) (sent|received|submitted)|got it!|success!|you're all set|all set!|thanks?,? test\b|submitted!|information submitted|hearing from us|be in touch|information requested|savings (have been )?unlocked|all savings unlocked|sales code|bring this code/i;
  const NOT_SUCCESS_RE = /no,? thanks?( you)?\b|lead confirmation code|thank you for (visiting|choosing|shopping|your (service|business))|thanks for (visiting|stopping)/i;
  const REJECT_RE = /unable to process your request|could not (be )?(submit|process)|submission (failed|error)|error (submitting|sending)|failed to (send|submit)|please try again later/i;
  const ERROR_RE = /(is|are) required|required field|please (enter|provide|fill|complete|select|correct|check)|invalid|not valid|must be|error occurred|something went wrong|try again/i;

  function visibleSentences(re) {
    const out = [];
    for (const root of allRoots()) {
      const start = root === document ? (document.body || document.documentElement) : root;
      const walker = document.createTreeWalker(start, NodeFilter.SHOW_TEXT);
      let n;
      while ((n = walker.nextNode())) {
        const t = norm(n.textContent);
        if (t.length < 4 || t.length > 400) continue;
        if (!re.test(t)) continue;
        const p = n.parentElement;
        if (!p || /^(SCRIPT|STYLE|NOSCRIPT|TEMPLATE|TITLE)$/.test(p.tagName) || !isVisible(p)) continue;
        // button/link captions ("No, Thank You") and boilerplate greetings are not confirmations
        if (re === SUCCESS_RE && (p.closest('a, button, [role="button"], label') || NOT_SUCCESS_RE.test(t) && !/(received|submitted|sent|contact you|reach out|in touch)/i.test(t))) continue;
        out.push(t);
      }
    }
    return [...new Set(out)].slice(0, 30);
  }

  // Success text inside the form's own widget (form body, its modal, or nearby wrapper).
  function successNear(sel) {
    let el = deepQuery(sel);
    if (!el) return [];
    for (let i = 0; i < 6 && parentOf(el) && parentOf(el) !== document.body; i++) el = parentOf(el);
    const out = [];
    const nodes = [el, ...el.querySelectorAll("*")];
    if (el.shadowRoot) nodes.push(...el.shadowRoot.querySelectorAll("*"));
    for (const n of nodes) {
      if (n.children && n.children.length > 3) continue;
      const t = norm(n.textContent);
      if (t.length >= 4 && t.length <= 400 && SUCCESS_RE.test(t) && isVisible(n) && !n.closest('a, button, [role="button"], label')
          && !(NOT_SUCCESS_RE.test(t) && !/(received|submitted|sent|contact you|reach out|in touch)/i.test(t))) out.push(t);
    }
    return [...new Set(out)].slice(0, 10);
  }

  function blockSignals() {
    const t = low((document.title || "") + " " + (document.body ? document.body.innerText.slice(0, 1500) : ""));
    const sig = [];
    if (/access denied|you don't have permission to access|error\. page cannot be displayed/.test(t)) sig.push("access-denied");
    if (/just a moment|checking your browser|attention required|cf-browser-verification|verify you are human|are you a robot|pardon our interruption|request unsuccessful|incapsula|perimeterx|press & hold|performing security verification|client challenge/.test(t)) sig.push("bot-challenge");
    if (document.querySelector('iframe[src*="challenges.cloudflare.com"], #challenge-form, #challenge-stage, #px-captcha')) sig.push("bot-challenge");
    return [...new Set(sig)];
  }

  // "404 / page not found" pages (e.g. a guessed platform path that doesn't exist on this site)
  function isNotFoundPage() {
    const head = low((document.title || "") + " " + qsa("h1, h2").slice(0, 3).map((h) => h.textContent).join(" "));
    return /\b404\b|page (was )?not found|not found|page (you requested )?(cannot|can't|could not) be found|page doesn'?t exist|no longer available/.test(head);
  }

  function notADealerSite() {
    const t = low((document.title || "") + " " + (document.body ? document.body.innerText.slice(0, 2000) : ""));
    if (/forsale|godaddy|secureserver|octanedomains|sedo\.|afternic|dan\.com|hugedomains|automotivecat|bodis|parkingcrew|domainmarket|above\.com|undeveloped/.test(location.hostname) || /^\/lander/.test(location.pathname)) return true;
    return /domain (is )?for sale|buy this domain|this domain may be for sale|under construction|parked free|related searches/.test(t) || qsa("a[href]").length < 3;
  }

  function captchaSignals() {
    const sig = [];
    for (const f of qsa('iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="turnstile"], iframe[src*="challenges.cloudflare.com"]')) {
      if (!isVisible(f) || /size=invisible/.test(f.src)) continue;
      const r = f.getBoundingClientRect();
      if (/bframe|challenge/.test(f.src) && r.height > 100) sig.push("captcha-challenge");
      else if (/anchor|checkbox|hcaptcha|turnstile|challenges\.cloudflare/.test(f.src) && r.width > 200) sig.push("captcha-checkbox");
    }
    // widget containers (Turnstile renders its checkbox inside a closed shadow root)
    for (const el of qsa('.cf-turnstile, [class*="turnstile" i], .h-captcha, .g-recaptcha:not([data-size="invisible"])')) {
      const r = el.getBoundingClientRect();
      if (isVisible(el) && r.width > 100 && r.height > 30) { sig.push("captcha-checkbox"); break; }
    }
    if (!sig.length) for (const inp of qsa('input[name="cf-turnstile-response"], textarea[name="h-captcha-response"]')) {
      const box = inp.parentElement;
      if (box && isVisible(box) && box.getBoundingClientRect().height > 30) { sig.push("captcha-checkbox"); break; }
    }
    // Cloudflare Turnstile renders inside a closed shadow root: detect its visible label instead
    if (!sig.length && visibleSentences(/^verify you are human$|^i'?m not a robot$/i).length) sig.push("captcha-checkbox");
    return [...new Set(sig)];
  }

  function formStillPresent(sel) {
    const el = deepQuery(sel);
    if (!el || !isVisible(el)) return false;
    // a form whose inputs have all disappeared is effectively gone
    return [...el.querySelectorAll("input, textarea")].some(isVisible);
  }

  function fieldErrors(containerSel) {
    const c = deepQuery(containerSel) || document;
    const errs = [];
    for (const el of c.querySelectorAll('[class*="error" i], [class*="invalid" i], [role="alert"], .validation-message, .help-block, .field-validation-error')) {
      if (!isVisible(el)) continue;
      const t = norm(el.textContent);
      if (t && t.length < 200 && !SUCCESS_RE.test(t)) errs.push(t);
    }
    for (const el of c.querySelectorAll("input, textarea, select")) {
      if (el.matches(":invalid") && isVisible(el)) errs.push(`invalid: ${descriptor(el).slice(0, 50)} (${el.validationMessage})`);
    }
    return [...new Set(errs)].slice(0, 10);
  }

  // All unchecked checkboxes of a form, visible or not (custom-styled ones hide the input).
  function uncheckedBoxes(sel) {
    const c = deepQuery(sel);
    if (!c) return [];
    let scope = c;
    for (let i = 0; i < 2 && parentOf(scope) && parentOf(scope) !== document.body; i++) scope = parentOf(scope);
    return [...scope.querySelectorAll('input[type="checkbox"]')].filter((b) => !b.checked && !isHoneypot(b, descriptor(b)))
      .map((b) => ({ sel: tag(b), label: labelText(b).slice(0, 80) }));
  }

  function pageVin() {
    const m = decodeURIComponent(location.href).match(VIN_RE);
    if (m) return m[0].toUpperCase();
    const t = document.body ? document.body.innerText.slice(0, 20000) : "";
    const m2 = t.match(/VIN[:#\s]*([A-HJ-NPR-Z0-9]{17})/i);
    return m2 ? m2[1].toUpperCase() : null;
  }
  // All VIN-looking tokens on the page (text, URL, data-vin attributes).
  // Identifiers of this vehicle page (VIN, 32-hex Dealer.com id, long numeric id) taken from its URL.
  function pageIds() {
    const u = decodeURIComponent(location.pathname + location.search);
    const ids = new Set();
    for (const m of u.matchAll(/[0-9a-f]{32}|\b\d{6,}\b/gi)) ids.add(m[0].toLowerCase());
    for (const m of u.toUpperCase().matchAll(/\b[A-HJ-NPR-Z0-9]{17}\b/g)) if ((m[0].match(/\d/g) || []).length >= 3) ids.add(m[0].toLowerCase());
    return [...ids];
  }

  function pageVins() {
    const out = new Set();
    const add = (t) => { for (const m of (t || "").toUpperCase().matchAll(/\b[A-HJ-NPR-Z0-9]{17}\b/g)) if ((m[0].match(/\d/g) || []).length >= 3) out.add(m[0]); };
    add(decodeURIComponent(location.href));
    add(document.body ? document.body.innerText.slice(0, 50000) : "");
    add(document.documentElement ? document.documentElement.innerHTML.slice(0, 3000000) : "");
    for (const el of document.querySelectorAll("[data-vin]")) add(el.getAttribute("data-vin"));
    return [...out].slice(0, 100);
  }
  const pageMentions = (s) => !!s && (decodeURIComponent(location.href).toUpperCase().includes(s) || (document.body && document.body.innerText.toUpperCase().includes(s)));

  // Last-resort submit: native form submission with validation + submit handlers.
  function requestSubmit(sel) {
    const c = deepQuery(sel);
    const f = c && (c.tagName === "FORM" ? c : c.querySelector("form") || c.closest("form"));
    if (!f) return false;
    if (f.requestSubmit) f.requestSubmit(); else f.submit();
    return true;
  }

  // Required <select>s that are still unset, including hidden ones behind custom dropdown UIs.
  function unsetRequiredSelects(sel) {
    const c = deepQuery(sel);
    if (!c) return [];
    let scope = c;
    for (let i = 0; i < 2 && parentOf(scope) && parentOf(scope) !== document.body; i++) scope = parentOf(scope);
    return [...scope.querySelectorAll("select")].filter((el) => {
      const ok = [...el.options].some((o) => o.value && o.value === el.value && o.index > 0);
      const req = el.required || el.getAttribute("aria-required") === "true" || /\*|required/.test(descriptor(el));
      return !ok && req && el.options.length > 1;
    }).map((el) => ({ sel: tag(el), desc: descriptor(el).slice(0, 80), options: [...el.options].map((o) => ({ value: o.value, text: norm(o.text) })).slice(0, 40) }));
  }
  function setSelect(sel, value) {
    const el = deepQuery(sel);
    if (!el) return false;
    el.value = value;
    el.dispatchEvent(new Event("input", { bubbles: true }));
    el.dispatchEvent(new Event("change", { bubbles: true }));
    return true;
  }

  // Chat-style lead widgets (e.g. CarNow "Check Availability") ask a quick
  // yes/no question before showing their contact card. Return the affirmative reply button.
  function chatQuickReply() {
    const rx = /^(yes|yes,? please|yes!|sure|ok(ay)?|check availability|confirm availability|sales|new vehicles?|i'?m interested|this vehicle|get (a )?quote|request (a )?quote)$/i;
    for (const b of qsa('button, [role="button"], a, div[class*="reply" i], div[class*="option" i], span[class*="option" i]')) {
      const t = norm(b.textContent);
      if (t && t.length < 30 && rx.test(t) && isVisible(b) && !(b.querySelector && b.querySelector("button"))) return { sel: tag(b), text: t };
    }
    return null;
  }

  // A consent "gate" that pops up after submit (e.g. CarNow: 3 checkboxes + Submit/Cancel).
  const CONSENT_RX = /agree|consent|acknowledge|terms|privacy|understand|authorize|accept/i;
  function consentGate(excludeSel) {
    const exclude = excludeSel ? deepQuery(excludeSel) : null;
    for (const cb of qsa('input[type="checkbox"]')) {
      if (cb.checked || (exclude && exclude.contains(cb))) continue;
      const label = labelText(cb);
      const holder = cb.closest("label") || cb.parentElement;
      if (!CONSENT_RX.test(label) || !(isVisible(cb) || (holder && isVisible(holder)))) continue;
      let scope = cb;
      for (let i = 0; i < 7 && parentOf(scope); i++) {
        scope = parentOf(scope);
        const btn = findSubmitIn(scope);
        if (btn && isVisible(btn)) {
          const boxes = [...scope.querySelectorAll('input[type="checkbox"]')].filter((b) => !b.checked && CONSENT_RX.test(labelText(b)));
          // a gate has no empty name/email inputs of its own (otherwise it's just the form)
          const emptyText = [...scope.querySelectorAll('input[type="text"], input[type="email"], input[type="tel"], input:not([type])')].filter((i) => isVisible(i) && !i.value);
          if (emptyText.length) return null;
          return { boxes: boxes.map((b) => tag(b)), submit: tag(btn), submitText: norm(btn.textContent || btn.value).slice(0, 30) };
        }
      }
    }
    return null;
  }

  function frameHtml() {
    return (document.documentElement ? document.documentElement.outerHTML : "").slice(0, 400000);
  }

  // Did we really land on a vehicle detail page (not redirected to a homepage)?
  function looksLikeVdp() {
    return vehicleLinkScore(location.href) >= 5 || !!pageVin();
  }

  window.__dlb = {
    version: 3, looksLikeVdp, isNotFoundPage, inventorySubLinks, requestSubmit, chatQuickReply, consentGate, frameHtml, unsetRequiredSelects, setSelect, uncheckedBoxes, pageVin, pageVins, pageIds, pageMentions,
    isVisible, findInventoryLinks, findVehicleLinks, getDealerZip, findLeadForm, findLeadCtas, nextStep,
    successNear, notADealerSite,
    successSentences: () => visibleSentences(SUCCESS_RE),
    errorSentences: () => visibleSentences(ERROR_RE),
    rejectSentences: () => visibleSentences(REJECT_RE),
    blockSignals, captchaSignals, formStillPresent, fieldErrors,
  };
})();
