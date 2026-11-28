<div align="center">

<img src="docs/images/hero-cover.jpg" alt="RiRA — your voice agent for the Mac & the web" width="100%" />

# RiRA

### Your voice companion for the Mac & the web

**RiRA lives in your Mac's notch, gets things done on any website or app, in English or Persian, and turns every place a customer gets stuck into a fix the developer sees in seconds.**

![H Company Agents API](https://img.shields.io/badge/H%20Company-Agents%20API-111111?style=for-the-badge)
![ElevenLabs](https://img.shields.io/badge/Voice-ElevenLabs-000000?style=for-the-badge)
![Cognee](https://img.shields.io/badge/Memory-Cognee%20Cloud-6C47FF?style=for-the-badge)
![MCP](https://img.shields.io/badge/Tools-MCP-0A7EA4?style=for-the-badge)
![incident.io](https://img.shields.io/badge/Incidents-incident.io%20%2B%20Slack-F25533?style=for-the-badge)

![macOS](https://img.shields.io/badge/macOS-Apple%20silicon-999999?logo=apple&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-orchestrator-009688?logo=fastapi&logoColor=white)
![Electron](https://img.shields.io/badge/Electron-notch%20app-47848F?logo=electron&logoColor=white)

*Built at the Computer Use Agents Hackathon · London · 28 Nov 2026*

</div>

---

## Why RiRA

When a button on a website silently breaks (an endless spinner, a control a screen reader can't see, a page that isn't in your language), customers give up. The backend still says `200 OK`, so support closes the ticket as *"cannot reproduce"* and the bug never reaches a developer.

**RiRA closes that loop from both sides:**

- **For the customer:** say what you want, in your own language. RiRA does it in a cloud browser while your cursor stays free, and asks before anything irreversible.
- **For the developer:** the moment three customers hit the same wall, RiRA reproduces it, links it to the exact commit, and fixes the stuck orders through a 2009-era admin panel it has turned into an MCP tool. It closes the loop only after an independent check.

---

<p align="center"><img src="docs/images/rira-capsule.png" alt="The RiRA capsule under the notch" width="500" /><br/><sub>The capsule sits under the notch: <code>⌥ Space</code> to talk, right-click for Activity &amp; Settings.</sub></p>

---

## The 3-minute story

### Act 1 · The customer

> 🎙 *"Open my order on NorthStar and change the delivery address."*

RiRA pulls the new address from **Cognee** memory and opens the order in an **H cloud browser** (`h/web-surfer-pro`). It fills the form, then pauses on an orange card: *"Should I update Order #1042?"*

You say **"Yes"**, the agent clicks, and the button freezes on an endless spinner.

RiRA tells you it's not your fault, files a bug report with the exact steps, the accessibility defect and the session replay, and, since this is the third report in 30 minutes, declares a **SEV-2 in incident.io**, which posts straight to **Slack**.

| The bug, live | Three reports → SEV-2 |
| :---: | :---: |
| <img src="docs/images/order-frozen.png" alt="Update Address frozen on an endless spinner" /> | <img src="docs/images/desk-incident.png" alt="Tickets and the SEV-2 incident with the suspect commit" /> |

### Act 2 · The developer

> 🎙 *"RiRA, where are we and what just fired?"*

> *"You're in VS Code, in OrderSettings.tsx. A SEV-2 just fired: 3 customers hit a frozen Update Address spinner. **Cognee Cloud links it to commit 0bab676** — it awaits a promise that never resolves — plus a div with no button role. I've already reproduced it in a clean browser. Want me to unblock their orders through the legacy admin panel?"*

> 🎙 *"Yes."*

1. RiRA runs the MCP tool `legacy_force_update_address` against the **no-API 2009 backoffice**.
2. A **separate, read-only H session** (text mode, `h/web-surfer-flash`) independently verifies the new address.
3. Only then does RiRA solve the tickets and resolve the incident in incident.io and Slack.
4. The customer's order page turns green.

| No API, just 2009 HTML | Verified and live |
| :---: | :---: |
| <img src="docs/images/admin-2009.png" alt="The 2009 admin panel RiRA drives as an MCP tool" /> | <img src="docs/images/order-fixed.png" alt="Order page updated by operations" /> |

---

## Features

| | |
| :--- | :--- |
| 🎙 **Voice in, voice out** | Press `⌥ Space` once and just talk. RiRA hears where your sentence ends and sends it on its own. Speech is auto-detected (English / Persian) with **ElevenLabs Scribe**, and RiRA replies with **ElevenLabs v3** voices you pick in Settings. |
| 🌐 **Any website, in the cloud** | Web tasks run in **H cloud browsers**, with live-view windows on your screen, so your own cursor and tabs are never touched. |
| 💻 **Your own Mac, when you ask** | *"Open Notes and write a shopping list"* runs on **H's desktop agent** (a custom `rira-mac` agent on top of `h/holo-desktop`) through the SDK's local bridge. A flowing violet glow marks the screen, the active app ("RiRA is using Safari") and the pointer while RiRA drives. It turns **amber** while RiRA waits for your OK, flashes **green** when done, and follows the pointer across displays. |
| 🧠 **Understands any phrasing** | A fast LLM router (~1 s) sends each request to the right place: a website, your Mac, a question about your screen, or the demo flows. It falls back to keywords when offline. |
| 🕸 **Memory that connects the dots** | **Cognee Cloud** holds customer profiles, past tickets and the git history, so it can link three support tickets to one line of code. |
| 🚨 **Incidents, for real** | Three matching reports in 30 minutes declare a SEV-2 through **incident.io** (straight into **Slack**). Its alert resolves automatically after a verified fix. |
| 🧩 **Legacy portals → MCP tools** | RiRA learns a no-API admin panel once and exposes it as an **MCP tool**. The tool is callable from RiRA, from any MCP client (stdio server), or by voice. |
| ✅ **Trust, but verify** | The agent that writes never gets to say it worked. A separate read-only session checks the result before anything is closed. |
| 🪟 **A real Mac app** | Right-click the capsule for **Activity**: every request with its route, status, timing, summary and H session link, live. **Settings** covers voice, Mac control, glow, runner mode, incidents and live-view size, all applied instantly. |

<div align="center">

| Activity: every request, live | Settings: ElevenLabs voices & more |
| :---: | :---: |
| <img src="docs/images/app-activity.png" alt="RiRA Activity window" /> | <img src="docs/images/app-settings.png" alt="RiRA Settings window" /> |

</div>

### 💻 Drives your own Mac, with H's desktop agent

> 🎙 *"On my Mac, open Calculator and compute 25 plus 17."*

RiRA hands Mac tasks to **`rira-mac`**, its own custom agent registered on the H platform. It is built on `h/holo-desktop`, runs the `holo4-27b` model, and its environment is `host: user_device`.

- **How it runs:** the H SDK starts a **local bridge** inside RiRA that takes screenshots and moves the real mouse and keyboard, while Holo decides what to do next. It is a normal H session, with live status and a replay link.
- **Real run:** Spotlight → Calculator → `25+17` → **42**, in **43 s**.

<img src="docs/images/mac-glow-driving.jpg" alt="RiRA driving the Mac: violet glow around the screen, a frame around Calculator labelled 'RiRA is using Calculator', and a ring around the pointer" />

| Waiting for your OK | Done |
| :---: | :---: |
| <img src="docs/images/mac-glow-waiting.jpg" alt="Amber glow while RiRA waits for confirmation" /> | <img src="docs/images/mac-glow-done.jpg" alt="Green glow when the task is done" /> |

<sub>RiRA's own glow overlay and capsule over a real Calculator window, shown on a clean background.</sub>

- **Always know who's in control.**
  - **Violet:** RiRA is driving. You see a flowing border on the screen edge, a frame around the app it's using (*"RiRA is using Calculator"*), and a ring around the pointer.
  - **Amber:** RiRA is waiting for your OK.
  - **Green:** done.

  The glow is click-through, follows the pointer across displays, and the agent is told to ignore it.
- **Safe by default:**
  - Sending, deleting, buying or changing settings goes through RiRA's confirm card first.
  - RiRA never types passwords or one-time codes.
  - **`⌘⇧.`** cancels the H session and trips H's local kill switch immediately.
- **Works on anything on your Mac:** *"Open Notes and write a shopping list"*, *"Turn on dark mode"*, *"Play some jazz on Spotify"*, «یه یادداشت تو Notes بساز». An LLM router decides in about a second whether a request belongs on your Mac or in a cloud browser.
- **Setup:**
  - Install with `uv pip install "hai-agents[desktop]"`.
  - Grant **Accessibility** and **Screen Recording** to the app that runs RiRA.
  - Choose the agent with `H_AGENT_DESKTOP` (`rira-mac` or `h/holo-desktop`).
  - Switch the whole feature off with `MAC_CONTROL=off`, or from Settings.

### 🚨 Real incidents: incident.io → Slack

RiRA doesn't just log bugs. When the **third** customer hits the same wall within 30 minutes, it declares a real **SEV-2** in **incident.io**, which announces it in **Slack** with everything an engineer needs. When the fix is verified, RiRA resolves the alert itself. Slack shows ✅ *"The attached alert was resolved"*, and the incident stays open for the team's review and post-mortem.

```mermaid
sequenceDiagram
    autonumber
    participant C as Customer (voice)
    participant R as RiRA
    participant H as H cloud browser
    participant I as incident.io
    participant S as Slack #incidents
    participant D as Developer (voice)
    C->>R: "Open my order on NorthStar and change the address"
    R->>H: fill form · confirm · click
    H-->>R: blocked_by_bug (endless spinner)
    R->>R: ticket #3 for "update-address-freeze" in 30 min
    R->>I: alert event · status=firing · SEV-2 · suspect commit · session replay
    I->>S: 🚨 new SEV-2 incident + dedicated channel
    D->>R: "Where are we?" … "Yes"
    R->>H: MCP fix on /admin2009 + independent read-only verify
    R->>I: same deduplication_key · status=resolved
    I->>S: ✅ "The attached alert was resolved"
```

**From the live run** (straight from Slack and incident.io):

<img src="docs/images/slack-incident.png" alt="Slack: the incident bot posts RiRA's SEV-2 with the suspect commit and the H session replay, then the alert is resolved" />

| The alert RiRA sent | Received → incident → resolved |
| :---: | :---: |
| <img src="docs/images/incidentio-alert.png" alt="incident.io alert with suspect commit and H session replay" /> | <img src="docs/images/incidentio-timeline.png" alt="incident.io timeline: alert received, incident created, alert resolved" /> |

**What RiRA sends** (HTTP alert event, real shape):

```json
{
  "deduplication_key": "rira-update-address-freeze-ecc9e3",
  "status": "firing",
  "title": "SEV-2: Checkout / Order Update Address button frozen on spinner",
  "description": "3 customers hit an infinite spinner on Update Address (plus missing role='button' accessibility defect). Latest order: #1042.\nSuspect Commit: 0bab676 (src/OrderSettings.tsx)\nH Cloud Session Replay: https://agp.eu.hcompany.ai/share/…",
  "source_url": "https://agp.eu.hcompany.ai/share/…",
  "metadata": {
    "severity": "SEV-2",
    "tag": "update-address-freeze",
    "affected_customers": 3,
    "suspect_commit": "0bab676 (src/OrderSettings.tsx)"
  }
}
```

After the independent check confirms the fix, RiRA sends the same `deduplication_key` with `"status": "resolved"`. In the live end-to-end run, the incident was declared about **80 s** after the customer spoke, and the alert was resolved right after the verified fix. incident.io answered `202 Accepted` both times.

<details>
<summary><b>Set it up in 3 minutes (works on incident.io's free plan)</b></summary>

1. **incident.io → On-call → Alerts → Sources → New source → HTTP.** Name it `RiRA`. Copy its URL and token into `.env`:
   ```bash
   INCIDENTS=auto
   INCIDENTIO_ALERT_URL=https://api.incident.io/v2/alert_events/http/<source-id>
   INCIDENTIO_ALERT_TOKEN=<token>
   ```
2. **Alert route:** route the `RiRA` source to *Create an incident from all alerts*, set **Send alerts to Slack** to your `#incidents` channel, and don't group alerts.
3. **Settings → Announcements:** announce triage incidents too, so the first alert shows up in Slack immediately.
4. Invite the `@incident` bot to the channel.

On Team or Pro plans, `INCIDENTIO_API_KEY` uses the REST API (`POST /v2/incidents`) instead. With no keys at all, RiRA uses its local **MiniDesk / MiniIncident** stand-in at `/mock/desk`, which also mirrors every real ticket and incident.

</details>

### Safety by design

- **A human approves every irreversible step:** sending, deleting, buying, submitting, or changing settings goes through RiRA's `confirm` tool (an orange card; answer by voice or click).
- **Credentials stay with you:** RiRA never types passwords, one-time codes or card numbers, and never solves CAPTCHAs. It stops and hands those back to you.
- **Stop anytime:** double-tap **Esc**, or press **`⌘⇧.`** at any time. On your Mac this also trips H's local kill switch.
- **Local-only control API:** only this Mac can drive RiRA. Requests from other websites are rejected, so a page open in your browser can't approve a confirmation.

---

## Architecture

```mermaid
flowchart LR
  subgraph Mac["Your Mac"]
    A["Notch capsule · Activity & Settings (Electron)"]
    G["Violet glow overlay"]
    B["H local bridge (mouse · keyboard · screen)"]
  end
  subgraph O["RiRA orchestrator (FastAPI · :8000)"]
    R["LLM intent router"]
    F["Flows: customer · incident · where-are-we · unblock · Mac task · web task"]
    C["Confirm gate · limiter · kill switch"]
    M["MCP server: legacy_force_update_address"]
  end
  subgraph H["H Company Agents API"]
    H1["h/web-surfer-pro (visual)"]
    H2["h/web-surfer-flash (text verify)"]
    H3["rira-mac / h/holo-desktop (user_device)"]
  end
  subgraph S["Services"]
    V["ElevenLabs (Scribe + v3)"]
    K["Cognee Cloud"]
    I["incident.io → Slack"]
  end
  W["NorthStar demo shop + 2009 admin panel (:8001, public tunnel)"]

  A <-->|WebSocket| R --> F --> C --> H
  M --> C
  H3 <--> B
  H1 --> W
  H2 --> W
  F <--> V
  F <--> K
  F <--> I
```

---

## Quick start

**You need:**
- macOS on Apple silicon
- Python 3.12
- Node.js 20+
- [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)
- An H Company API key

ElevenLabs, OpenAI, Cognee Cloud and incident.io are optional; each has a local fallback.

```bash
# 1. Python backend
uv venv --python 3.12 .venv && source .venv/bin/activate
uv pip install -r requirements.txt
uv pip install "hai-agents[desktop]"   # only needed to let RiRA drive your own Mac

# 2. Configure
cp .env.example .env                   # add HAI_API_KEY, ELEVENLABS_API_KEY, OPENAI_API_KEY, ...

# 3. Public URL so H's cloud browsers can reach the demo shop
cloudflared tunnel --url http://localhost:8001   # put the https://… URL in DEMO_BASE_URL

# 4. Check everything, then start
python scripts/check_apis.py --live
./scripts/start_all.sh                 # demo shop :8001 + orchestrator :8000

# 5. The notch app
cd avatar && npm install && npm start
```

**First time on stage:**
- Press `⌘⇧H` once to sign in to H in the live-view window.
- Grant **Microphone**, **Screen Recording** and **Accessibility** when macOS asks.

---

## Talk to RiRA

| Say | What happens |
| :--- | :--- |
| *"Open my order on NorthStar and change the delivery address"* · «سفارشم رو تو سایت نورث‌استار باز کن و آدرس رو عوض کن» | Act 1 in an H cloud browser |
| *"Yes"* / «بله» | Approves the pending step (or unblocks the orders in Act 2) |
| *"RiRA, where are we and what just fired?"* | Developer briefing: screen, memory, commit, repro |
| *"Show me the order"* · *"Open the admin panel"* · *"Show me the tickets"* | Opens that page on your screen |
| *"On my Mac, open Calculator and compute 25 plus 17"* | H desktop agent drives your Mac |
| *"Summarize the top story on Hacker News"* | Any website, in an H cloud browser |
| *"What's this error on my screen?"* | Screenshot + context → answer |
| *"Stop"* · double-Esc · `⌘⇧.` | Stops everything |
| *"Reset"* · `⌘⇧R` | Resets the stage |

**Shortcuts:**

| Shortcut | Action |
| :--- | :--- |
| `⌥ Space` | Talk |
| Right-click the capsule (or `⌘⇧,`) | RiRA app: Activity & Settings |
| `⌘⇧H` | Sign in to H |

---

## Rehearse without spending credits

In **Settings → Behaviour**:
- set **Web agent runner** to **Replay**
- set **Incidents** to **Local only**

The whole 3-minute loop then runs locally in about 10 seconds, with no H credits and no Slack posts:

```bash
python scripts/rehearse_cli.py
```

Previews for the stage:

```bash
curl -X POST "http://127.0.0.1:8000/debug/live-view-preview?seconds=8"   # live-view window layout
curl -X POST "http://127.0.0.1:8000/debug/halo-preview?seconds=6"        # the "RiRA is driving" glow
```

---

## Configuration

Every switch lives in `.env` (see `.env.example`). Most can also be changed live in **Settings**.

| Variable | What it does |
| :--- | :--- |
| `HAI_API_KEY` | H Company Agents API (cloud browsers + desktop agent) |
| `DEMO_BASE_URL` | Public tunnel URL of the demo shop, so H's cloud browsers can reach it |
| `AGENT_RUNNER` | `auto` · `h` · `replay` (offline rehearsal) · `browser` (local Chrome) |
| `H_AGENT_DESKTOP` | `rira-mac` (custom agent) or `h/holo-desktop` |
| `ELEVENLABS_API_KEY`, `VOICE_TTS` | Voice engine (`elevenlabs` → free neural voice → macOS `say`) |
| `VOICE_AUTO_STOP`, `VOICE_END_SILENCE_MS` | Hands-free end of speech |
| `OPENAI_API_KEY`, `LLM_ROUTER_MODEL` | Intent router + screen understanding |
| `COGNEE_SERVICE_URL`, `COGNEE_API_KEY` | Cognee Cloud memory (falls back to local memory) |
| `INCIDENTIO_ALERT_URL`, `INCIDENTIO_ALERT_TOKEN` | incident.io HTTP alert source → Slack |
| `MAC_CONTROL`, `CURSOR_HALO`, `LIVE_VIEW_SIZE` | Mac control, glow, size of the live-view windows |

---

## Project structure

```text
orchestrator/        FastAPI brain: router, flows, adapters (H, voice, memory, incidents), MCP server, settings & activity API
  flows/             customer_task · on_incident · where_are_we · unblock_orders · mac_task · general_task · legacy_discover
  adapters/          runner_h (H SDK) · voice (ElevenLabs) · memory (Cognee) · incidents (incident.io) · tickets · llm
  console.html       RiRA Studio, a web console for testing and keys
avatar/              Electron notch app: capsule, Activity & Settings window, glow overlay
demo_app/            NorthStar shop (/shop) and the no-API 2009 admin panel (/admin2009)
demo_company_repo/   The app's source; commit 0bab676 introduces the frozen-spinner bug
seed/                Customer profiles, prior tickets, demo repo history
scripts/             start_all · check_apis · rehearse_cli · setup_demo_repo
```

<div align="center">

**RiRA** · built with the H Company Agents API, ElevenLabs, Cognee, MCP and incident.io

</div>
