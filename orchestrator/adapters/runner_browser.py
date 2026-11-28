"""Real-Website Browser & Live Web Agent Runner (`AGENT_RUNNER=browser` or `auto` fallback).

Works on ANY real website on the internet (Wikipedia, Hacker News, GitHub, Gov.uk, docs, portals,
or any URL open in Chrome/Safari):
1. Engine A (Interactive Visual Browser): Uses Playwright driving local Google Chrome / Brave / Chromium
   with a Vision + DOM-indexing computer-use loop, human-in-the-loop `confirm_callback` before any
   submit/mutation, WCAG accessibility auditing, and strict CAPTCHA/credential safety boundaries.
2. Engine B (Zero-Install Live HTTP + HTML DOM Inspector): Works immediately even without Playwright
   installed, fetching real live pages, auditing DOM accessibility defects, and synthesizing structured
   answers via LLM (or clean deterministic extraction offline).
"""

from __future__ import annotations

import asyncio
import html.parser
import json
import logging
import re
import urllib.parse
import uuid
from typing import Any, Awaitable, Callable

import httpx

from orchestrator.adapters.base import RunResult
from orchestrator.adapters.llm import llm_adapter
from orchestrator.config import load_settings

logger = logging.getLogger("milo.runner_browser")

CAPTCHA_INDICATORS = (
    "g-recaptcha",
    "hcaptcha",
    "cf-turnstile",
    "verify you are human",
    "are you a robot",
    "security check to access",
)

BROWSER_AGENT_SYSTEM_PROMPT = """You are RiRA's live browser computer-use engine operating a real Chromium page.
At each step, inspect the screenshot, current URL, interactive elements list, and accessibility warnings.
Return STRICT JSON with ONE action:

1) Navigate to URL:
   {"action": "goto", "url": "https://...", "note": "Opening ..."}
2) Type into an input/textarea:
   {"action": "fill", "element_id": 4, "value": "text to type", "press_enter": false, "note": "Typing ..."}
3) Click an element:
   {"action": "click", "element_id": 7, "note": "Clicking ..."}
   CRITICAL RULE: Before clicking ANY button/link that saves, submits, updates, deletes, posts, or purchases,
   you MUST first return {"action": "confirm", "summary": "Short human-readable summary of what will be submitted"}
   unless you already received confirmation in the history!
4) Scroll page:
   {"action": "scroll", "direction": "down", "note": "Scrolling down"}
5) Wait briefly (e.g. to check if a loading spinner finishes):
   {"action": "wait", "seconds": 4, "note": "Observing spinner"}
6) Task complete:
   {"action": "done", "summary": "Clear answer/outcome for the user", "data": {...matching requested schema if any...}}
7) Site has a broken UI control (e.g. stuck spinner, 500 error, unresponsive button):
   {"action": "blocked_by_bug", "summary": "What broke", "bug": {"element": "...", "expected": "...", "actual": "...", "accessibility_issues": [...]}}
8) Needs human intervention (login password, payment card, or CAPTCHA):
   {"action": "needs_user", "summary": "Why the user is needed"}

NEVER enter passwords or payment details. NEVER attempt to click or solve a CAPTCHA (immediately return action="needs_user")."""


class _LiveHTMLInspector(html.parser.HTMLParser):
    """Extracts clean readable text, headings, links, forms, and real WCAG accessibility issues."""

    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self.in_title = False
        self.in_p = False
        self.title: str = ""
        self.meta_description: str = ""
        self.headings: list[str] = []
        self._cur_heading: list[str] | None = None
        self.paragraphs: list[str] = []
        self._cur_p: list[str] = []
        self.text_chunks: list[str] = []
        self.links: list[dict[str, str]] = []
        self._cur_link_href: str | None = None
        self._cur_link_text: list[str] = []
        self.inputs: list[dict[str, str]] = []
        self.accessibility_issues: list[str] = []
        self.raw_html_lower: str = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}

        if t in ("script", "style", "noscript", "svg"):
            self._skip_depth += 1
            return

        if t == "title":
            self.in_title = True
        elif t == "meta":
            mname = (attr_map.get("name") or attr_map.get("property") or "").lower()
            if mname in ("description", "og:description") and attr_map.get("content") and not self.meta_description:
                self.meta_description = " ".join(attr_map["content"].split())
        elif t == "p":
            self.in_p = True
            self._cur_p = []
        elif t in ("h1", "h2", "h3"):
            self._cur_heading = []
        elif t == "a" and attr_map.get("href"):
            self._cur_link_href = attr_map["href"]
            self._cur_link_text = []
        elif t in ("input", "textarea", "select"):
            inp_type = attr_map.get("type", "text")
            name = attr_map.get("name") or attr_map.get("id") or attr_map.get("placeholder") or ""
            self.inputs.append({"tag": t, "type": inp_type, "name": name})
            if inp_type not in ("hidden", "submit", "button") and not (
                attr_map.get("aria-label") or attr_map.get("aria-labelledby") or attr_map.get("id")
            ):
                self.accessibility_issues.append(
                    f"Form <{t} name='{name or 'unnamed'}'> lacks id/aria-label association"
                )
        elif t == "img" and "alt" not in attr_map:
            self.accessibility_issues.append("Image <img> element missing 'alt' attribute (WCAG 1.1.1)")

        # Detect non-semantic clickable div/span lacking role="button"
        if t in ("div", "span") and ("onclick" in attr_map or "btn" in attr_map.get("class", "").lower()):
            if attr_map.get("role") != "button":
                el_id = attr_map.get("id") or attr_map.get("class") or t
                self.accessibility_issues.append(
                    f"Interactive <{t} ({el_id})> lacks role='button' and keyboard focusability (WCAG 4.1.2)"
                )

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg") and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t == "title":
            self.in_title = False
        elif t == "p" and self.in_p:
            p_txt = " ".join(" ".join(self._cur_p).split())
            if len(p_txt) >= 45 and len(self.paragraphs) < 12:
                self.paragraphs.append(p_txt)
            self.in_p = False
            self._cur_p = []
        elif t in ("h1", "h2", "h3") and self._cur_heading is not None:
            h_txt = " ".join("".join(self._cur_heading).split())
            if h_txt:
                self.headings.append(h_txt)
            self._cur_heading = None
        elif t == "a" and self._cur_link_href is not None:
            l_txt = " ".join(" ".join(self._cur_link_text).split())
            if l_txt and len(self.links) < 60:
                self.links.append({"text": l_txt[:110], "href": self._cur_link_href})
            self._cur_link_href = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = " ".join(data.split())
        if not cleaned:
            return
        if self.in_title:
            self.title = (self.title + " " + cleaned).strip()
        if self.in_p:
            self._cur_p.append(cleaned)
        if self._cur_heading is not None:
            self._cur_heading.append(cleaned)
        if self._cur_link_href is not None:
            self._cur_link_text.append(cleaned)
        if len(self.text_chunks) < 180:
            self.text_chunks.append(cleaned)


_IRREVERSIBLE_WORDS = (
    "save", "submit", "update", "confirm", "send", "delete", "remove", "post", "publish",
    "buy", "purchase", "pay", "checkout", "order", "place order", "sign up", "register",
    "ذخیره", "ارسال", "ثبت", "حذف", "پرداخت", "خرید", "تایید", "تأیید",
)
_SENSITIVE_WORDS = ("password", "passcode", "card", "cvv", "cvc", "iban", "sort code", "رمز", "کارت")


def _element_meta(dom_snapshot: dict[str, Any], eid: int) -> dict[str, Any]:
    for el in dom_snapshot.get("elements", []):
        if el.get("id") == eid:
            return el
    return {}


def _is_irreversible_control(el: dict[str, Any]) -> bool:
    if el.get("tag") == "a" and el.get("type", "") == "":
        label = str(el.get("label", "")).lower()
        return any(w in label for w in ("delete", "checkout", "buy", "pay", "حذف", "پرداخت"))
    if el.get("tag") == "input" and str(el.get("type", "")).lower() == "submit":
        return True
    label = str(el.get("label", "")).lower()
    return any(w in label for w in _IRREVERSIBLE_WORDS)


def _looks_sensitive(el: dict[str, Any]) -> bool:
    label = str(el.get("label", "")).lower()
    return any(w in label for w in _SENSITIVE_WORDS)


def _has_playwright() -> bool:
    try:
        import playwright.async_api  # type: ignore  # noqa: F401

        return True
    except ImportError:
        return False


class RealWebBrowserRunner:
    """Executes instructions on ANY real live website via Playwright Chrome or Live HTTP Inspector."""

    def __init__(self) -> None:
        self._cancelled: set[str] = set()
        self._active_browsers: dict[str, Any] = {}
        self._steering_notes: dict[str, list[str]] = {}

    async def run(
        self,
        *,
        instructions: str,
        start_url: str,
        mode: str = "visual",
        agent: str = "h/web-surfer-pro",
        answer_format: type | dict[str, Any] | None = None,
        tools: list[Callable[..., Any]] = (),
        confirm_callback: Callable[[str], Awaitable[bool]] | None = None,
        progress_callback: Callable[[str], Awaitable[None]] | None = None,
        vault_id: str | None = None,
        on_event: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
        timeout_s: int = 180,
    ) -> RunResult:
        sid = f"web-{uuid.uuid4().hex[:8]}"
        target_url = start_url.strip() if start_url else "https://duckduckgo.com"
        if not target_url.startswith(("http://", "https://")):
            target_url = f"https://{target_url}"

        if on_event is not None:
            await on_event(
                {
                    "type": "session_started",
                    "session_id": sid,
                    "view_url": target_url,
                    "mode": mode,
                }
            )

        cfg = load_settings()
        can_use_playwright = (
            mode == "visual"
            and _has_playwright()
            and bool(cfg.openai_api_key or cfg.llm == "bedrock")
        )

        if can_use_playwright:
            try:
                return await asyncio.wait_for(
                    self._run_playwright_loop(
                        sid=sid,
                        instructions=instructions,
                        start_url=target_url,
                        answer_format=answer_format,
                        confirm_callback=confirm_callback,
                        progress_callback=progress_callback,
                        headless=cfg.browser_headless,
                    ),
                    timeout=timeout_s,
                )
            except Exception as exc:
                logger.warning("Playwright loop failed (%s), falling back to Live HTTP Web Inspector", exc)

        return await self._run_live_http_inspector(
            sid=sid,
            instructions=instructions,
            start_url=target_url,
            answer_format=answer_format,
            progress_callback=progress_callback,
        )

    async def _run_playwright_loop(
        self,
        *,
        sid: str,
        instructions: str,
        start_url: str,
        answer_format: Any,
        confirm_callback: Callable[[str], Awaitable[bool]] | None,
        progress_callback: Callable[[str], Awaitable[None]] | None,
        headless: bool,
    ) -> RunResult:
        from playwright.async_api import async_playwright  # type: ignore

        steps_log: list[str] = []
        confirmed_once = False
        last_screenshot: bytes | None = None

        async with async_playwright() as pw:
            browser = None
            for channel in ("chrome", "brave", None):
                try:
                    launch_kwargs: dict[str, Any] = {"headless": headless}
                    if channel:
                        launch_kwargs["channel"] = channel
                    browser = await pw.chromium.launch(**launch_kwargs)
                    break
                except Exception:
                    continue
            if browser is None:
                raise RuntimeError("Could not launch Chrome or Chromium via Playwright")

            self._active_browsers[sid] = browser
            try:
                context = await browser.new_context(viewport={"width": 1180, "height": 800})
                page = await context.new_page()

                if progress_callback:
                    await progress_callback(f"Opening {start_url} ...")
                await page.goto(start_url, wait_until="domcontentloaded", timeout=25000)
                steps_log.append(f"Opened {start_url}")

                for step_idx in range(12):
                    if sid in self._cancelled:
                        raise asyncio.CancelledError()

                    await asyncio.sleep(0.6)
                    html_lower = (await page.content()).lower()
                    if any(tok in html_lower for tok in CAPTCHA_INDICATORS):
                        last_screenshot = await page.screenshot(type="png")
                        return RunResult(
                            status="needs_user",
                            answer={
                                "status": "needs_user",
                                "summary": "Page presented a CAPTCHA / human verification gate. Stopping safely so you can complete it directly.",
                                "steps": steps_log,
                            },
                            session_id=sid,
                            view_url=page.url,
                            share_url=page.url,
                            screenshot=last_screenshot,
                        )

                    dom_snapshot = await page.evaluate(
                        """() => {
                            const sel = 'a[href], button, input, textarea, select, [role="button"], [onclick], .btn';
                            const nodes = Array.from(document.querySelectorAll(sel));
                            const items = [];
                            const a11y = [];
                            let idx = 1;
                            for (const el of nodes) {
                                const rect = el.getBoundingClientRect();
                                if (rect.width < 4 || rect.height < 4) continue;
                                if (idx > 60) break;
                                el.setAttribute('data-milo-id', String(idx));
                                const tag = el.tagName.toLowerCase();
                                const role = el.getAttribute('role') || '';
                                const label = (
                                    el.innerText ||
                                    el.getAttribute('aria-label') ||
                                    el.getAttribute('placeholder') ||
                                    el.getAttribute('value') ||
                                    el.getAttribute('name') ||
                                    ''
                                ).trim().slice(0, 80);
                                if ((tag === 'div' || tag === 'span') && role !== 'button') {
                                    a11y.push(`<${tag}> '${label}' clickable without role='button'`);
                                }
                                items.push({
                                    id: idx,
                                    tag,
                                    type: el.getAttribute('type') || '',
                                    role,
                                    label,
                                    frozenSpinner: el.getAttribute('data-frozen-spinner') === 'true'
                                });
                                idx++;
                            }
                            return {
                                title: document.title,
                                url: location.href,
                                elements: items,
                                a11y,
                                bodyExcerpt: (document.body?.innerText || '').slice(0, 2500)
                            };
                        }"""
                    )
                    last_screenshot = await page.screenshot(type="png")

                    schema_hint = (
                        f"\nRequested final data JSON schema:\n{json.dumps(answer_format)}"
                        if isinstance(answer_format, dict)
                        else ""
                    )
                    steer_list = self._steering_notes.get(sid) or []
                    steer_block = (
                        "\nLIVE USER REDIRECTION MID-RUN (prioritize this!): " + " | ".join(steer_list) + "\n"
                        if steer_list
                        else ""
                    )
                    user_msg = (
                        f"Task Instructions:\n{instructions}{steer_block}{schema_hint}\n\n"
                        f"Current Step: {step_idx + 1}/12 | Confirmed by user so far: {confirmed_once}\n"
                        f"History of steps executed:\n" + "\n".join(f"- {s}" for s in steps_log) + "\n\n"
                        f"Current Page Title: {dom_snapshot['title']}\n"
                        f"Current URL: {dom_snapshot['url']}\n"
                        f"Accessibility Warnings Detected: {dom_snapshot['a11y'][:6]}\n"
                        f"Interactive Elements:\n{json.dumps(dom_snapshot['elements'], ensure_ascii=False)}\n\n"
                        f"Visible Text Excerpt:\n{dom_snapshot['bodyExcerpt']}"
                    )

                    decision = await llm_adapter.vision_json(
                        BROWSER_AGENT_SYSTEM_PROMPT,
                        user_msg,
                        last_screenshot,
                    )
                    if not decision:
                        break

                    act = decision.get("action", "done")
                    note = decision.get("note") or decision.get("summary") or act
                    if progress_callback and act not in ("done", "blocked_by_bug", "confirm"):
                        await progress_callback(note)

                    if act == "goto":
                        u = decision["url"]
                        await page.goto(u, wait_until="domcontentloaded", timeout=25000)
                        steps_log.append(f"Navigated to {u}")
                    elif act == "fill":
                        eid = int(decision["element_id"])
                        val = str(decision.get("value", ""))
                        el_meta = _element_meta(dom_snapshot, eid)
                        if el_meta.get("type", "").lower() == "password" or _looks_sensitive(el_meta):
                            # Hard safety rule, enforced in code (not just the prompt).
                            return RunResult(
                                status="needs_user",
                                answer={
                                    "status": "needs_user",
                                    "summary": "This step needs a password or payment detail. Please enter it yourself.",
                                    "steps": steps_log,
                                },
                                session_id=sid,
                                view_url=page.url,
                                share_url=page.url,
                                screenshot=last_screenshot,
                            )
                        loc = page.locator(f'[data-milo-id="{eid}"]').first
                        await loc.fill(val, timeout=8000)
                        if decision.get("press_enter"):
                            await loc.press("Enter")
                        steps_log.append(f"Filled element #{eid} with '{val}'")
                    elif act == "confirm":
                        summary = decision.get("summary", "Confirm submitting this action?")
                        if confirm_callback is not None:
                            approved = await confirm_callback(summary)
                            if not approved:
                                return RunResult(
                                    status="needs_user",
                                    answer={
                                        "status": "needs_user",
                                        "summary": "Action cancelled by user before submission.",
                                        "steps": steps_log,
                                    },
                                    session_id=sid,
                                    view_url=page.url,
                                    share_url=page.url,
                                    screenshot=last_screenshot,
                                )
                        confirmed_once = True
                        steps_log.append(f"User approved confirmation: {summary}")
                    elif act == "click":
                        eid = int(decision["element_id"])
                        el_meta = _element_meta(dom_snapshot, eid)
                        if _is_irreversible_control(el_meta) and not confirmed_once:
                            # The model skipped the confirm step: enforce the human gate in code.
                            summary = f"Click '{el_meta.get('label') or 'this button'}' on {page.url}?"
                            approved = await confirm_callback(summary) if confirm_callback is not None else False
                            if not approved:
                                return RunResult(
                                    status="needs_user",
                                    answer={
                                        "status": "needs_user",
                                        "summary": "Action cancelled — not confirmed by the user.",
                                        "steps": steps_log,
                                    },
                                    session_id=sid,
                                    view_url=page.url,
                                    share_url=page.url,
                                    screenshot=last_screenshot,
                                )
                            confirmed_once = True
                            steps_log.append(f"User approved confirmation: {summary}")
                        loc = page.locator(f'[data-milo-id="{eid}"]').first
                        await loc.click(timeout=8000)
                        if _is_irreversible_control(el_meta):
                            # Consume confirmation so any subsequent irreversible control requires fresh approval!
                            confirmed_once = False
                        steps_log.append(f"Clicked element #{eid} ({note})")
                    elif act == "scroll":
                        delta = 550 if decision.get("direction", "down") == "down" else -550
                        await page.mouse.wheel(0, delta)
                        steps_log.append(f"Scrolled {decision.get('direction', 'down')}")
                    elif act == "wait":
                        sec = min(12.0, float(decision.get("seconds", 3)))
                        await asyncio.sleep(sec)
                        steps_log.append(f"Waited {sec:.0f}s ({note})")
                    elif act == "blocked_by_bug":
                        bug_obj = decision.get("bug") or {}
                        if dom_snapshot["a11y"] and not bug_obj.get("accessibility_issues"):
                            bug_obj["accessibility_issues"] = dom_snapshot["a11y"]
                        ans = {
                            "status": "blocked_by_bug",
                            "summary": decision.get("summary", "Blocked by UI bug on page."),
                            "steps": steps_log,
                            "bug": bug_obj,
                        }
                        return RunResult(
                            status="blocked_by_bug",
                            answer=ans,
                            session_id=sid,
                            view_url=page.url,
                            share_url=page.url,
                            screenshot=last_screenshot,
                        )
                    elif act == "needs_user":
                        return RunResult(
                            status="needs_user",
                            answer={
                                "status": "needs_user",
                                "summary": decision.get("summary", "User input required."),
                                "steps": steps_log,
                            },
                            session_id=sid,
                            view_url=page.url,
                            share_url=page.url,
                            screenshot=last_screenshot,
                        )
                    elif act == "done":
                        data_obj = decision.get("data") if isinstance(decision.get("data"), dict) else {}
                        ans = {
                            "status": "done",
                            "summary": decision.get("summary", "Task completed."),
                            "steps": steps_log,
                            **data_obj,
                        }
                        return RunResult(
                            status="done",
                            answer=ans,
                            session_id=sid,
                            view_url=page.url,
                            share_url=page.url,
                            screenshot=last_screenshot,
                        )

                return RunResult(
                    status="done",
                    answer={
                        "status": "done",
                        "summary": f"Completed browsing steps on {page.url}.",
                        "steps": steps_log,
                    },
                    session_id=sid,
                    view_url=page.url,
                    share_url=page.url,
                    screenshot=last_screenshot,
                )
            finally:
                self._active_browsers.pop(sid, None)
                await browser.close()

    async def _run_live_http_inspector(
        self,
        *,
        sid: str,
        instructions: str,
        start_url: str,
        answer_format: Any,
        progress_callback: Callable[[str], Awaitable[None]] | None,
    ) -> RunResult:
        """Zero-install live web fetch + DOM/WCAG inspector + LLM synthesis for ANY real URL."""
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            ),
            "Accept-Language": "en-GB,en;q=0.9,fa;q=0.8",
        }
        steps = [f"Fetched live URL {start_url}"]
        if progress_callback:
            await progress_callback(f"Reading live page {start_url} ...")

        try:
            async with httpx.AsyncClient(follow_redirects=True, timeout=20.0, headers=headers) as http:
                resp = await http.get(start_url)
                final_url = str(resp.url)
                html_text = resp.text
        except Exception as exc:
            return RunResult(
                status="error",
                answer={
                    "status": "error",
                    "summary": f"Could not load {start_url}: {exc}",
                    "steps": steps,
                },
                session_id=sid,
                view_url=start_url,
                share_url=None,
            )

        html_lower = html_text.lower()
        if any(tok in html_lower for tok in CAPTCHA_INDICATORS):
            return RunResult(
                status="needs_user",
                answer={
                    "status": "needs_user",
                    "summary": f"{final_url} requires human CAPTCHA verification. Stopped safely without bypassing.",
                    "steps": steps,
                },
                session_id=sid,
                view_url=final_url,
                share_url=final_url,
            )

        parser = _LiveHTMLInspector()
        parser.feed(html_text[:250_000])
        dedup_a11y = list(dict.fromkeys(parser.accessibility_issues))[:10]
        readable_excerpt = " ".join(parser.text_chunks)[:6000]

        # Optionally follow 1 relevant link if user asked to search/find a subpage
        if "duckduckgo.com" in final_url and parser.links:
            for lnk in parser.links:
                href = lnk["href"]
                if "uddg=" in href:
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                    if qs.get("uddg"):
                        href = qs["uddg"][0]
                if href.startswith("http") and "duckduckgo.com" not in href:
                    try:
                        if progress_callback:
                            await progress_callback(f"Following top search result: {lnk['text'][:50]} ...")
                        async with httpx.AsyncClient(follow_redirects=True, timeout=15.0, headers=headers) as http:
                            r2 = await http.get(href)
                            sub_parser = _LiveHTMLInspector()
                            sub_parser.feed(r2.text[:200_000])
                            final_url = str(r2.url)
                            parser = sub_parser
                            dedup_a11y = list(dict.fromkeys(parser.accessibility_issues))[:10]
                            readable_excerpt = " ".join(parser.text_chunks)[:6000]
                            steps.append(f"Followed top result to {final_url}")
                    except Exception:
                        pass
                    break

        schema_instruction = (
            f"Include keys matching this schema: {json.dumps(answer_format)}"
            if isinstance(answer_format, dict)
            else 'Return JSON with {"status": "done", "summary": "...", "highlights": [...], "accessibility_issues": [...]}'
        )

        llm_res = await llm_adapter.chat_json(
            "You analyze real live web pages for RiRA (a macOS voice & accessibility companion). "
            "Answer accurately using ONLY the fetched live page content. " + schema_instruction,
            f"User Task / Question:\n{instructions}\n\n"
            f"Live Page URL: {final_url}\n"
            f"Page Title: {parser.title}\n"
            f"Headings: {parser.headings[:15]}\n"
            f"Top Links: {parser.links[:15]}\n"
            f"Form Inputs: {parser.inputs[:15]}\n"
            f"WCAG Accessibility Issues Found: {dedup_a11y}\n\n"
            f"Page Text Excerpt:\n{readable_excerpt}",
        )

        if llm_res:
            llm_res.setdefault("status", "done")
            llm_res.setdefault("steps", steps)
            llm_res.setdefault("accessibility_issues", dedup_a11y)
            llm_res.setdefault("page_title", parser.title)
            return RunResult(
                status=llm_res["status"],
                answer=llm_res,
                session_id=sid,
                view_url=final_url,
                share_url=final_url,
            )

        # Smart Zero-API structured summary when no LLM API key is configured!
        nav_noise = {
            "hacker news", "new", "past", "comments", "ask", "show", "jobs", "submit",
            "login", "hide", "more", "guidelines", "faq", "lists", "api", "security",
            "legal", "apply to yc", "contact", "jump to content", "main page",
        }
        story_links = [
            lnk["text"]
            for lnk in parser.links
            if len(lnk["text"]) >= 16
            and lnk["text"].lower() not in nav_noise
            and not lnk["href"].startswith(("javascript:", "#"))
            and "ycombinator.com" not in lnk["href"]
            and not re.match(r"^\d+\s+(points|comments|hours|minutes)", lnk["text"].lower())
        ]
        lead_paragraph = parser.meta_description or (parser.paragraphs[0] if parser.paragraphs else "")
        parts: list[str] = [parser.title or final_url]
        if lead_paragraph:
            parts.append(lead_paragraph[:280])
        elif story_links:
            top3 = " | ".join(f"{i + 1}) {t}" for i, t in enumerate(story_links[:3]))
            parts.append(f"Top items: {top3}")
        elif parser.headings:
            parts.append("Sections: " + "; ".join(parser.headings[:4]))
        else:
            parts.append(readable_excerpt[:240].strip())

        if dedup_a11y:
            parts.append(f"WCAG audit flagged {len(dedup_a11y)} accessibility issue(s).")

        summary = " — ".join(p for p in parts if p)
        return RunResult(
            status="done",
            answer={
                "status": "done",
                "page_title": parser.title,
                "summary": summary,
                "extracted_facts": story_links[:5] or parser.paragraphs[:3] or parser.headings[:5],
                "headings": parser.headings[:8],
                "links": parser.links[:10],
                "inputs": parser.inputs[:10],
                "accessibility_issues": dedup_a11y,
                "address": readable_excerpt[:300].strip(),
                "steps": steps,
            },
            session_id=sid,
            view_url=final_url,
            share_url=final_url,
        )

    async def cancel(self, session_id: str) -> None:
        self._cancelled.add(session_id)
        self._steering_notes.pop(session_id, None)
        browser = self._active_browsers.pop(session_id, None)
        if browser is not None:
            try:
                await browser.close()
            except Exception:
                pass

    async def steer(self, session_id: str, message: str) -> bool:
        self._steering_notes.setdefault(session_id, []).append(message)
        return True
