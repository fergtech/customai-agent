"""Browser actions for CitinetAI: read pages, click, fill forms, upload files, submit - with the user in control.

Approval model
  * Browsing/reading a site is approved ONCE per host per session (see BrowserAgent.site_ok / approve_site).
  * Typing into fields, uploading a file and submitting a form each need their own explicit OK, every time.
  * browser_submit ALWAYS shows the live form (read back from the page, not from what the model claims) before it
    clicks, so the agent can never submit on its own.
  * Passwords, card numbers and ID numbers are never typed by the agent; the user does that in the Chrome window.
  * Every value typed is checked against what the user actually provided (their messages, files they gave the agent,
    answers to ask_user). Anything that cannot be traced is flagged in the approval prompt as written by the model.

This module has no dependency on citinetai.py: the host program passes in the page, the confirmation prompt and
the provenance check.
"""
import re
import urllib.parse
from pathlib import Path

PAGE_TEXT_LIMIT = 12000   # characters of page text handed to the model (cut at a paragraph boundary)
PAGE_LINK_LIMIT = 60
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
TRUTHY = ("true", "yes", "on", "1", "checked", "check")
FILLER = ("n/a", "na", "none", "-", "--", "—")   # "no answer" markers are not claims
PROSE_MIN = 60   # a long free-text answer (cover letter, essay) is composed by the model by nature: allowed, but flagged

# Prompts (drive.py and the tests key off these exact strings)
PROMPT_FILL = "Fill these fields? (y/N): "
PROMPT_UPLOAD = "Upload this file? (y/N): "
PROMPT_SUBMIT = "Submit this form? (y/N): "

SUBMIT_WORDS = re.compile(
    r"\b(submit|apply|send|pay|buy|purchase|place order|confirm|delete|remove|sign ?up|register|checkout|book|donate)\b", re.I)
SENSITIVE = re.compile(r"(password|passwd|card.?num|cc.?num|cvv|cvc|security.?code|ssn|social.?security|routing.?num|iban)", re.I)

PAGE_JS = r"""() => {
  const root = document.querySelector('main, article, [role=main]') || document.body;
  const hidden = [...root.querySelectorAll('select, script, style, noscript')].map(e => [e, e.style.display]);
  hidden.forEach(([e]) => { e.style.display = 'none'; });   // long dropdown menus would otherwise bury the content
  const text = (root.innerText || '').replace(/\n{3,}/g, '\n\n').trim();
  hidden.forEach(([e, d]) => { e.style.display = d; });
  const seen = new Set(), links = [];
  for (const a of document.querySelectorAll('a[href]')) {
    const h = a.href;
    if (!h || h.startsWith('javascript:') || h.startsWith('mailto:') || h.startsWith('tel:') || seen.has(h)) continue;
    seen.add(h);
    const t = (a.innerText || a.getAttribute('aria-label') || a.title || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    links.push([t, h]);
  }
  return {text, links};
}"""

# Shared by CONTROLS_JS and SNAPSHOT_JS. A <label> that wraps its control (e.g. a dropdown) must not contribute the
# control's own option text, so the label is cloned and any form controls inside it are removed first.
LABELOF_JS = r"""
  const clean = t => (t || '').replace(/\s+/g, ' ').trim().slice(0, 80);
  const labelOf = e => {
    let t = '';
    if (e.labels && e.labels.length) t = [...e.labels].map(l => {
      const c = l.cloneNode(true);
      c.querySelectorAll('select, textarea, input, button, option').forEach(x => x.remove());
      return c.textContent; }).join(' ');
    if (!clean(t)) t = e.getAttribute('aria-label') || '';
    if (!clean(t)) { const lb = e.getAttribute('aria-labelledby');
      if (lb) t = lb.split(' ').map(i => (document.getElementById(i) || {}).innerText || '').join(' '); }
    if (!clean(t)) t = e.getAttribute('placeholder') || e.getAttribute('title') || e.name || e.id || '';
    return clean(t);
  };
"""

# Index every visible control and tag it data-cai-id so later calls can address it by number.
CONTROLS_JS = r"""() => {
  document.querySelectorAll('[data-cai-id]').forEach(e => e.removeAttribute('data-cai-id'));
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return s.visibility !== 'hidden' && s.display !== 'none' && (r.width > 0 || r.height > 0); };
  /*LABELOF*/
  const out = []; let n = 0;
  for (const e of document.querySelectorAll('input, textarea, select, button, [role=button]')) {
    const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'hidden') continue;
    if (!vis(e) && type !== 'file') continue;
    n++; e.setAttribute('data-cai-id', n);
    const isButton = tag === 'button' || e.getAttribute('role') === 'button' || ['submit', 'button', 'reset', 'image'].includes(type);
    const form = e.closest('form');
    const kind = tag === 'select' ? 'select' : tag === 'textarea' ? 'textarea' : isButton ? 'button'
               : type === 'file' ? 'file' : (type === 'checkbox' || type === 'radio') ? type : 'text';
    const o = {id: n, kind, type, name: e.name || '', autocomplete: e.getAttribute('autocomplete') || '',
               label: isButton ? clean(e.innerText || e.value || e.getAttribute('aria-label')) : labelOf(e),
               required: !!e.required, disabled: !!e.disabled, form: form ? [...document.forms].indexOf(form) + 1 : 0};
    o.submit = isButton && (type === 'submit' || type === 'image' || (tag === 'button' && type !== 'button' && type !== 'reset' && !!form));
    if (kind === 'select') o.options = [...e.options].map(x => clean(x.text)).slice(0, 40);
    if (kind === 'radio') o.group = e.name || '';
    out.push(o);
  }
  return out;
}"""

# Read the form containing control #id (or the whole page if it has no <form>) straight from the live DOM.
SNAPSHOT_JS = r"""(id) => {
  /*LABELOF*/
  const btn = document.querySelector('[data-cai-id="' + id + '"]');
  if (!btn) return null;
  const form = btn.closest('form');
  const els = form ? [...form.elements] : [...document.querySelectorAll('input, textarea, select')];
  const rows = []; let hidden = 0;
  for (const e of els) {
    const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
    if (tag === 'button' || ['submit', 'button', 'reset', 'image'].includes(type)) continue;
    if (type === 'hidden') { hidden++; continue; }
    let value;
    if (type === 'file') value = [...(e.files || [])].map(f => f.name + ' (' + f.size + ' bytes)').join(', ');
    else if (type === 'checkbox' || type === 'radio') { if (type === 'radio' && !e.checked) continue; value = e.checked ? 'checked' : 'not checked'; }
    else if (tag === 'select') value = (e.selectedIndex >= 0 && e.value !== '') ? clean(e.options[e.selectedIndex].text) : '';   // "" = the placeholder option is still selected
    else if (type === 'password') value = e.value ? '••••••' : '';
    else value = e.value || '';
    rows.push({label: labelOf(e), kind: type === 'file' ? 'file' : (type || tag), value, required: !!e.required});
  }
  return {action: form ? form.action : location.href, method: form ? (form.method || 'get').toUpperCase() : 'PAGE', rows, hidden, hasForm: !!form};
}"""


CONTROLS_JS = CONTROLS_JS.replace("/*LABELOF*/", LABELOF_JS)
SNAPSHOT_JS = SNAPSHOT_JS.replace("/*LABELOF*/", LABELOF_JS)


def host_of(url: str) -> str:
    """The site a URL belongs to: host (minus www.), plus the port when it is not the default for http/https."""
    u = urllib.parse.urlparse(url or "")
    h = (u.hostname or "").lower()
    h = h[4:] if h.startswith("www.") else h
    try:
        port = u.port
    except ValueError:
        port = None
    return h if port in (None, 80, 443) else f"{h}:{port}"


def cut_at_paragraph(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    head = cut.rsplit("\n\n", 1)[0] if "\n\n" in cut[limit // 2:] else cut
    return head + f"\n\n[... {len(text) - len(head)} more characters of this page not shown ...]"


def _short(v, n=70):
    v = str(v).replace("\n", " ⏎ ")
    return v if len(v) <= n else v[: n - 1] + "…"


class BrowserAgent:
    """get_page() -> the live Playwright page.
    confirm(title, lines, prompt) -> bool          (an explicit y/N; must fail closed)
    is_traceable(value) -> bool                    (was this value provided by the user?)
    backend_note() -> str                          (where the model runs; shown in approval prompts)
    """

    def __init__(self, get_page, confirm, is_traceable, backend_note=lambda: "", was_asked_about=lambda label: False):
        self.get_page, self.confirm, self.is_traceable, self.backend_note = get_page, confirm, is_traceable, backend_note
        self.was_asked_about = was_asked_about
        self.approved_hosts = set()
        self.controls = {}

    # ----------------------------------------------------------------- site approval
    def site_ok(self, url: str) -> bool:
        return host_of(url) in self.approved_hosts

    def approve_site(self, url: str):
        self.approved_hosts.add(host_of(url))

    # ----------------------------------------------------------------- reading
    def index_controls(self, page):
        try:
            items = page.evaluate(CONTROLS_JS)
        except Exception:
            items = []
        self.controls = {c["id"]: c for c in items}
        return items

    @staticmethod
    def _describe(c):
        bits = {"text": "text field", "textarea": "text area", "select": "dropdown", "file": "file upload",
                "checkbox": "checkbox", "radio": "radio option", "button": "submit button" if c["submit"] else "button"}[c["kind"]]
        s = f'[{c["id"]}] {bits} "{c["label"] or "(unlabelled)"}"'
        if c["kind"] == "select" and c.get("options"):
            s += " options: " + " | ".join(c["options"][:12])
        if c["kind"] == "radio" and c.get("group"):
            s += f' (group {c["group"]})'
        if c["required"]:
            s += " (required)"
        if c["disabled"]:
            s += " (disabled)"
        return s

    def report(self, page, search_note: str = "") -> str:
        data = page.evaluate(PAGE_JS)
        out = [f"Opened '{page.title()}' ({page.url}) in Chrome."]
        if search_note:
            out.append(search_note)
        out.append("Page text:\n" + (cut_at_paragraph(data["text"], PAGE_TEXT_LIMIT) or "(no visible text)"))
        links = data["links"][:PAGE_LINK_LIMIT]
        if links:
            out.append("Links on this page (open one with browse_web):\n" + "\n".join(f"- {t or '(no text)'} -> {h}" for t, h in links))
        items = self.index_controls(page)
        if items:
            out.append("Form fields and buttons on this page (use the [number] with browser_fill / browser_upload / "
                       "browser_click / browser_submit):\n" + "\n".join(self._describe(c) for c in items))
        return "\n\n".join(out)

    def look(self) -> str:
        page = self.get_page()
        if page.url in ("about:blank", ""):
            return "No page is open yet. Use browse_web to open one."
        if not self.site_ok(page.url):
            return f"DENIED: {host_of(page.url)} has not been approved for browsing. Use browse_web to open it (the user will be asked)."
        return self.report(page)

    # ----------------------------------------------------------------- helpers
    def _locate(self, page, cid):
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            return None, None, f"Error: '{cid}' is not a valid control number."
        meta = self.controls.get(cid)
        loc = page.locator(f'[data-cai-id="{cid}"]')
        if meta is None or loc.count() != 1:
            return None, None, "Error: that control is not on the current page (the page changed). Call browser_read to get fresh control numbers."
        return loc, meta, ""

    def _guard_page(self, page):
        if not self.site_ok(page.url):
            return f"DENIED: {host_of(page.url)} has not been approved for browsing."
        return ""

    def _after_navigation(self, page, before_pages):
        """After a click/submit: follow a new tab if one opened, wait for load, enforce site approval."""
        ctx = page.context
        try:
            if len(ctx.pages) > before_pages:
                newest = ctx.pages[-1]
                newest.wait_for_load_state("domcontentloaded", timeout=15000)
                page = newest
                self.on_page_switch(page)
        except Exception:
            pass
        try:
            page.wait_for_load_state("domcontentloaded", timeout=10000)
            page.wait_for_load_state("networkidle", timeout=5000)
        except Exception:
            pass
        return page

    on_page_switch = staticmethod(lambda page: None)   # host program may hook this to track the active page

    def _leave_check(self, page, previous_url):
        """If the click landed on a host the user has not approved, ask; if refused, go back."""
        if self.site_ok(page.url):
            return ""
        host = host_of(page.url)
        ok = self.confirm(f"The page moved to a different site: {host}",
                          [f"    Open in Chrome: {page.url}",
                           f"    Approving lets CitinetAI read and follow links on {host} for this session. "
                           "Typing, uploading and submitting still ask every time."], "Approve? (y/N): ")
        if ok:
            self.approve_site(page.url)
            return ""
        try:
            page.go_back(timeout=10000)
        except Exception:
            pass
        return f"User did not approve {host}; went back."

    # ----------------------------------------------------------------- click
    def click(self, cid) -> str:
        page = self.get_page()
        bad = self._guard_page(page)
        if bad:
            return bad
        self.index_controls(page) if not self.controls else None
        loc, meta, err = self._locate(page, cid)
        if err:
            return err
        if meta["disabled"]:
            return f"Error: [{meta['id']}] \"{meta['label']}\" is disabled."
        if meta["kind"] == "button" and (meta["submit"] or SUBMIT_WORDS.search(meta["label"] or "")):
            return (f"NOT CLICKED: [{meta['id']}] \"{meta['label']}\" looks like a submit/commit button. "
                    "Use browser_submit so the user can review the form first.")
        if meta["kind"] in ("text", "textarea", "select", "file"):
            return "Error: use browser_fill (or browser_upload for files) for form fields, not browser_click."
        before, previous = len(page.context.pages), page.url
        try:
            loc.click(timeout=10000)
        except Exception as e:
            return f"Click failed: {str(e).splitlines()[0]}"
        page = self._after_navigation(page, before)
        note = self._leave_check(page, previous)
        if note:
            return note
        return "Clicked.\n\n" + self.report(page)

    # ----------------------------------------------------------------- fill
    def _provenance(self, meta, value):
        """Decide whether the agent may put `value` in this field. Returns (allowed, mark_for_the_prompt, refusal).

        The rule that stops invented claims: a value must trace to something the user provided (their words, a file
        they gave, an answer to ask_user). Choices (dropdown / tick box / radio) are claims or consents, so they need
        that too (or a prior ask_user question about this very field). Short free text (name, phone, salary, employer...)
        needs it. Only long prose (a cover letter) may be written by the model, and it is flagged for the user to read."""
        label = meta["label"] or meta["kind"]
        v = value.strip()
        if meta["kind"] in ("checkbox", "radio"):
            if v.lower() not in TRUTHY:
                return True, "(unticking)", ""
            if self.was_asked_about(label):
                return True, "✓ you answered a question about this", ""
            return False, "", (f'[{meta["id"]}] "{label}": NOT TICKED. Ticking a box is the user\'s decision and they have not '
                               "made it. Call ask_user to ask them, then try again.")
        if self.is_traceable(v):
            return True, "✓ from what you provided", ""
        if meta["kind"] == "select" and self.was_asked_about(label):
            return True, "✓ you answered a question about this", ""
        if meta["kind"] in ("text", "textarea"):
            if v.lower() in FILLER:
                return True, "(no answer)", ""
            if len(v) >= PROSE_MIN:
                return True, "⚠ written by the model - read it before approving", ""
        what = "option" if meta["kind"] == "select" else "value"
        return False, "", (f'[{meta["id"]}] "{label}": NOT FILLED. The {what} {_short(v, 40)!r} is not something the user told you, '
                           "gave you in a file, or answered. Do NOT guess: call ask_user to get it from the user (or leave the "
                           "field empty if it is optional).")

    def fill(self, fields) -> str:
        page = self.get_page()
        bad = self._guard_page(page)
        if bad:
            return bad
        if not isinstance(fields, list) or not fields:
            return 'Error: fields must be a non-empty list like [{"id": 3, "value": "text"}].'
        plan, problems = [], []
        for f in fields:
            if not isinstance(f, dict) or "id" not in f or "value" not in f:
                problems.append(f"Bad entry {f!r}: need both id and value.")
                continue
            loc, meta, err = self._locate(page, f["id"])
            if err:
                problems.append(err)
                continue
            value = str(f["value"])
            if meta["kind"] in ("button", "file"):
                problems.append(f"[{meta['id']}] is a {meta['kind']}: use browser_click / browser_upload.")
            elif meta["type"] == "password" or SENSITIVE.search(f"{meta['label']} {meta['name']}") or meta["autocomplete"].startswith("cc-"):
                problems.append(f"[{meta['id']}] \"{meta['label']}\" is a password / payment / ID-number field. CitinetAI never types those: "
                                "ask the user to enter it in the Chrome window themselves, then continue.")
            elif meta["disabled"]:
                problems.append(f"[{meta['id']}] \"{meta['label']}\" is disabled.")
            else:
                allowed, mark, refusal = self._provenance(meta, value)
                if allowed:
                    plan.append((loc, meta, value, mark))
                else:
                    problems.append(refusal)
        if not plan:
            return "Nothing was filled.\n" + "\n".join(problems)

        lines = [f"    Site: {host_of(page.url)}", f"    Model in use: {self.backend_note()}".rstrip()]
        for _loc, meta, value, mark in plan:
            shown = ("checked" if value.strip().lower() in TRUTHY else "not checked") if meta["kind"] in ("checkbox", "radio") else repr(_short(value))
            lines.append(f'    [{meta["id"]}] {meta["label"] or meta["kind"]}: {shown}   {mark}')
        for p in problems:
            lines.append("    (not filled) " + p)
        lines.append("    Nothing is submitted yet.")
        if not self.confirm(f"FILL FORM FIELDS on {host_of(page.url)} - review every value", lines, PROMPT_FILL):
            return "User denied filling these fields. Nothing was typed."

        done = []
        for loc, meta, value, _mark in plan:
            try:
                if meta["kind"] == "select":
                    try:
                        loc.select_option(label=value, timeout=5000)
                    except Exception:
                        loc.select_option(value=value, timeout=5000)
                elif meta["kind"] in ("checkbox", "radio"):
                    if value.strip().lower() in TRUTHY:
                        loc.check(timeout=5000)
                    else:
                        loc.uncheck(timeout=5000)
                else:
                    loc.fill(value, timeout=5000)
                done.append(f'[{meta["id"]}] {meta["label"]}')
            except Exception as e:
                problems.append(f'[{meta["id"]}] {meta["label"]}: could not set it ({str(e).splitlines()[0]})')
        out = "Filled: " + "; ".join(done) + "." if done else "Nothing could be filled."
        if problems:
            out += "\nProblems:\n" + "\n".join(problems)
        return out + "\nNothing has been submitted. When every field is ready, call browser_submit."

    # ----------------------------------------------------------------- upload
    def upload(self, cid, file_path) -> str:
        page = self.get_page()
        bad = self._guard_page(page)
        if bad:
            return bad
        loc, meta, err = self._locate(page, cid)
        if err:
            return err
        if meta["kind"] != "file":
            return f"Error: [{meta['id']}] \"{meta['label']}\" is not a file upload field."
        p = Path(str(file_path or "").strip().strip('"'))
        if not p.is_file():
            return f"Error: file not found: {p}"
        size = p.stat().st_size
        if size > MAX_UPLOAD_BYTES:
            return f"Error: {p.name} is {size // 1024 // 1024} MB; the limit is {MAX_UPLOAD_BYTES // 1024 // 1024} MB."
        lines = [f"    Site: {host_of(page.url)}", f"    Field: [{meta['id']}] {meta['label']}", f"    File: {p}  ({size:,} bytes)",
                 f"    Attaching it lets {host_of(page.url)} receive this file when the form is submitted (you review again before that)."]
        if not self.confirm(f"UPLOAD A FILE to {host_of(page.url)}", lines, PROMPT_UPLOAD):
            return "User denied the upload. No file was attached."
        try:
            loc.set_input_files(str(p), timeout=10000)
        except Exception as e:
            return f"Upload failed: {str(e).splitlines()[0]}"
        return f"Attached {p.name} to [{meta['id']}] {meta['label']}. Nothing has been submitted."

    # ----------------------------------------------------------------- submit
    def submit(self, cid) -> str:
        page = self.get_page()
        bad = self._guard_page(page)
        if bad:
            return bad
        loc, meta, err = self._locate(page, cid)
        if err:
            return err
        if meta["kind"] != "button":
            return f"Error: [{meta['id']}] \"{meta['label']}\" is not a button."
        snap = page.evaluate(SNAPSHOT_JS, meta["id"])
        if not snap:
            return "Error: could not read the form."
        lines = [f"    Site: {host_of(page.url)}",
                 f"    Button: [{meta['id']}] {meta['label']}",
                 (f"    Sends to: {snap['action']}  ({snap['method']})" if snap["hasForm"] else "    (no <form>: clicking acts on the page itself)"),
                 f"    Model in use: {self.backend_note()}".rstrip(), "    The form as it is right now:"]
        missing = []
        for r in snap["rows"]:
            shown = r["value"] if r["value"] != "" else "(empty)"
            flag = ""
            if r["kind"] not in ("file", "checkbox", "radio", "select") and r["value"] and not self.is_traceable(r["value"]):
                flag = "   ⚠ written by the model"
            lines.append(f'      {r["label"] or r["kind"]}: {_short(shown, 80)}{"  (required)" if r["required"] else ""}{flag}')
            if r["required"] and r["value"] in ("", "not checked"):
                missing.append(r["label"] or r["kind"])
        if snap["hidden"]:
            lines.append(f"      (+ {snap['hidden']} hidden field(s) the site manages itself)")
        if missing:
            lines.append("    ⚠ REQUIRED but empty: " + ", ".join(missing))
        lines.append("    Submitting sends this to the site and may be impossible to undo.")
        if not self.confirm(f"REVIEW BEFORE SUBMITTING to {host_of(page.url)}", lines, PROMPT_SUBMIT):
            return "User did NOT approve submitting. Nothing was sent."
        before, previous = len(page.context.pages), page.url
        try:
            loc.click(timeout=10000)
        except Exception as e:
            return f"Submit click failed: {str(e).splitlines()[0]}"
        page = self._after_navigation(page, before)
        note = self._leave_check(page, previous)
        if note:
            return "Submitted, but " + note
        return ("Submit was clicked with the user's approval. Whether it WORKED is shown by the page below - read it "
                "and report only what it actually says (do not claim success unless the page confirms it).\n\n" + self.report(page))
