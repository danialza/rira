// RiRA app window: Activity (live request history) + Settings (voice, Mac control, behaviour).
(function initRiraApp() {
  interface ActivityItem {
    id: string;
    ts: number;
    source: string;
    transcript: string;
    english: string;
    intent: string;
    intent_label: string;
    status: string;
    summary: string;
    duration_s: number | null;
    share_url: string | null;
    view_url: string | null;
  }
  interface FieldSpec {
    key: string;
    group: string;
    label: string;
    type: "select" | "text" | "textarea";
    options: { value: string; label: string }[];
    help?: string;
    preview?: string;
    preview_lang?: string;
  }

  const api = window.miloApi;
  const ORCH = api.orchUrl;
  const $ = (id: string) => document.getElementById(id) as HTMLElement;
  const items = new Map<string, ActivityItem>();

  const STATUS_TEXT: Record<string, string> = {
    running: "Running",
    done: "Done",
    error: "Error",
    cancelled: "Stopped",
    interrupted: "Interrupted",
    needs_user: "Needs you",
    blocked_by_bug: "Bug reported",
    unavailable: "Unavailable",
  };

  function esc(s: string): string {
    return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c] as string));
  }

  function toast(text: string): void {
    const t = $("toast");
    t.textContent = text;
    t.classList.add("show");
    window.setTimeout(() => t.classList.remove("show"), 1800);
  }

  // ---------------- Tabs ----------------
  function showTab(tab: string): void {
    document.querySelectorAll("nav button[data-tab]").forEach((b) => b.classList.toggle("on", (b as HTMLElement).dataset.tab === tab));
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("on", v.id === `view-${tab}`));
    if (tab === "settings") void loadSettings();
  }
  document.querySelectorAll("nav button[data-tab]").forEach((b) =>
    b.addEventListener("click", () => showTab((b as HTMLElement).dataset.tab || "activity"))
  );
  // Demo pages open in the default browser (local URLs from the orchestrator: no tunnel needed).
  document.querySelectorAll("nav button[data-link]").forEach((b) =>
    b.addEventListener("click", async () => {
      try {
        const d = await (await fetch(`${ORCH}/settings/client`)).json();
        const url = d.links?.[(b as HTMLElement).dataset.link || ""];
        if (url) api.openExternal(url);
      } catch {
        toast("RiRA orchestrator is not reachable");
      }
    })
  );
  api.onAppTab((tab) => showTab(tab));
  const initialTab = new URLSearchParams(location.search).get("tab");

  // ---------------- Activity ----------------
  function renderActivity(): void {
    const list = $("activity-list");
    const sorted = [...items.values()].sort((a, b) => b.ts - a.ts);
    if (!sorted.length) {
      list.innerHTML = `<div class="empty">No requests yet. Press <b>⌥ Space</b> and talk to RiRA, or type in RiRA Studio.</div>`;
      return;
    }
    list.innerHTML = sorted
      .map((it) => {
        const when = new Date(it.ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
        const dur = it.duration_s != null ? ` · ${it.duration_s}s` : "";
        const en = it.english && it.english.trim() !== it.transcript.trim() ? `<div class="en" dir="auto">${esc(it.english)}</div>` : "";
        const links: string[] = [];
        if (it.view_url) links.push(`<a data-url="${esc(it.view_url)}">Open session on H Platform ↗</a>`);
        if (it.share_url) links.push(`<a data-url="${esc(it.share_url)}">Replay data ↗</a>`);
        return `<div class="item ${it.status === "running" ? "running" : ""}">
          <div class="row">
            <span class="src" title="${esc(it.source)}">${it.source === "voice" ? "🎙" : "⌨︎"}</span>
            <span class="tx" dir="auto">${esc(it.transcript)}</span>
            <span class="chip intent">${esc(it.intent_label || it.intent)}</span>
            <span class="chip ${esc(it.status)}">${esc(STATUS_TEXT[it.status] || it.status)}</span>
            <span class="chip">${when}${dur}</span>
          </div>
          ${en}
          ${it.summary ? `<div class="summary" dir="auto">${esc(it.summary)}</div>` : ""}
          ${links.length ? `<div class="links">${links.join("")}</div>` : ""}
        </div>`;
      })
      .join("");
  }
  $("activity-list").addEventListener("click", (ev) => {
    const a = (ev.target as HTMLElement).closest("a[data-url]") as HTMLElement | null;
    if (a?.dataset.url) api.openExternal(a.dataset.url);
  });
  $("clear-activity").addEventListener("click", async () => {
    await fetch(`${ORCH}/activity`, { method: "DELETE" }).catch(() => undefined);
    items.clear();
    renderActivity();
  });

  async function loadActivity(): Promise<void> {
    try {
      const r = await fetch(`${ORCH}/activity?limit=150`);
      const d = await r.json();
      items.clear();
      for (const it of d.items as ActivityItem[]) items.set(it.id, it);
      renderActivity();
    } catch {
      $("activity-list").innerHTML = `<div class="empty">Can't reach the RiRA orchestrator at ${esc(ORCH)}.</div>`;
    }
  }

  // ---------------- Live updates ----------------
  function connectWs(): void {
    const ws = new WebSocket(api.orchWs);
    ws.onopen = () => {
      $("ws-dot").classList.add("live");
      $("ws-text").textContent = "Connected";
      void loadActivity();
    };
    ws.onclose = () => {
      $("ws-dot").classList.remove("live");
      $("ws-text").textContent = "Reconnecting…";
      window.setTimeout(connectWs, 1500);
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "activity" && msg.item) {
          items.set(msg.item.id, msg.item);
          renderActivity();
        } else if (msg.type === "state") {
          const labels: Record<string, string> = {
            idle: "ready", listening: "listening", working: "working (cloud)", desktop: "driving your Mac",
            confirm: "waiting for your yes/no", incident: "on an incident", success: "done ✦",
          };
          $("rira-state").textContent = labels[msg.state] || msg.state;
        }
      } catch {
        /* ignore */
      }
    };
  }

  // ---------------- Settings ----------------
  let audio: HTMLAudioElement | null = null;

  function renderStatus(st: Record<string, any>): void {
    const chip = (ok: boolean, text: string, warn = false) =>
      `<span class="chip ${ok ? (warn ? "needs_user" : "done") : "error"}">${ok ? (warn ? "⚠︎" : "✓") : "✕"} ${esc(text)}</span>`;
    $("status-chips").innerHTML = [
      chip(st.h_company, "H Company"),
      chip(st.public_demo_url, "Public demo URL"),
      chip(st.openai, "OpenAI (understanding)"),
      chip(st.elevenlabs, st.elevenlabs_blocked ? "ElevenLabs — blocked" : "ElevenLabs", st.elevenlabs_blocked),
      `<span class="chip">Memory: ${esc(String(st.memory))}</span>`,
      `<span class="chip">Incidents: ${esc(String(st.incidents))}</span>`,
    ].join("");
    const banner = $("voice-banner");
    if (st.elevenlabs_blocked) {
      banner.className = "banner warn";
      banner.textContent =
        "ElevenLabs has disabled Free-tier access on this account (unusual activity — VPN / shared venue Wi-Fi). RiRA uses the free neural voice until you activate the hackathon Creator voucher (or any paid plan) on elevenlabs.io; the same key then works.";
    } else if (banner.classList.contains("warn")) {
      banner.className = "banner";
    }
  }

  async function saveSetting(key: string, value: string): Promise<void> {
    try {
      const r = await fetch(`${ORCH}/settings`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ values: { [key]: value } }),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || `HTTP ${r.status}`);
      renderStatus(d.status);
      toast("Saved ✓");
    } catch (err) {
      toast(`Not saved: ${(err as Error).message}`);
    }
  }

  async function preview(engine: string, voice: string, lang: string): Promise<void> {
    toast("Generating preview…");
    try {
      const r = await fetch(`${ORCH}/settings/voice-preview`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ engine, voice, lang }),
      });
      const d = await r.json();
      if (d.status) renderStatus(d.status);
      if (!d.ok || !d.audio_url) {
        const banner = $("voice-banner");
        banner.className = "banner err";
        banner.textContent = d.error || "Preview failed.";
        return;
      }
      if (audio) audio.pause();
      audio = new Audio(d.audio_url);
      void audio.play();
    } catch (err) {
      toast(`Preview failed: ${(err as Error).message}`);
    }
  }

  async function loadSettings(): Promise<void> {
    let d: any;
    try {
      d = await (await fetch(`${ORCH}/settings`)).json();
    } catch {
      $("settings-groups").innerHTML = `<div class="empty">Can't reach the RiRA orchestrator at ${esc(ORCH)}.</div>`;
      return;
    }
    renderStatus(d.status);
    const groups: Record<string, string> = { voice: "Voice", mac: "Mac control", behaviour: "Behaviour" };
    const container = $("settings-groups");
    container.innerHTML = "";
    for (const [gid, gname] of Object.entries(groups)) {
      const sec = document.createElement("section");
      sec.className = "group";
      sec.innerHTML = `<h2>${gname}</h2>`;
      for (const f of (d.schema as FieldSpec[]).filter((x) => x.group === gid)) {
        const val = String(d.values[f.key] ?? "");
        const row = document.createElement("div");
        row.className = "field";
        let control = "";
        if (f.type === "select") {
          const opts = f.options.map((o) => `<option value="${esc(o.value)}" ${o.value === val ? "selected" : ""}>${esc(o.label)}</option>`);
          control = `<select data-key="${f.key}">${opts.join("")}</select>`;
        } else if (f.type === "textarea") {
          control = `<textarea data-key="${f.key}" dir="auto">${esc(val)}</textarea>`;
        } else {
          control = `<input data-key="${f.key}" value="${esc(val)}" />`;
        }
        const btn = f.preview
          ? `<button class="btn" data-preview="${f.preview}" data-for="${f.key}" data-lang="${f.preview_lang || "en"}">▶ Preview</button>`
          : "<span></span>";
        row.innerHTML = `<label>${esc(f.label)}</label>${control}${btn}${f.help ? `<div class="help">${esc(f.help)}</div>` : ""}`;
        sec.appendChild(row);
      }
      container.appendChild(sec);
    }
    container.querySelectorAll("[data-key]").forEach((el) => {
      el.addEventListener("change", () => {
        const input = el as HTMLInputElement;
        void saveSetting(input.dataset.key || "", input.value);
      });
    });
    container.querySelectorAll("button[data-preview]").forEach((el) => {
      el.addEventListener("click", () => {
        const b = el as HTMLButtonElement;
        const input = container.querySelector(`[data-key="${b.dataset.for}"]`) as HTMLInputElement | null;
        void preview(b.dataset.preview || "elevenlabs", input?.value || "", b.dataset.lang || "en");
      });
    });
  }

  renderActivity();
  void loadActivity();
  connectWs();
  if (initialTab) showTab(initialTab);
})();
