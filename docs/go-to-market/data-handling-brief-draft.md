# Orbyn data handling — owner review draft

**Status:** Draft for product, security and legal review. Rewritten from this checkout on 17 December 2026 (the 28 October draft predated D191-D202). Do not publish as a privacy policy or customer contract yet: it describes observed code paths and makes no promise about a third party's retention or a future release.

Orbyn is a Windows desktop guide. Its workspace listens on `127.0.0.1` behind a per-launch token. Personal Brain, Company Brain, work history, saved research, routines, cases, the audit log and crash logs are stored on the PC under `%LOCALAPPDATA%\GhostCursor`; the Personal Brain and the private-word list are sealed with Windows DPAPI. Nothing syncs, except what the person explicitly shares (below). Local storage does not mean all processing is local: a cloud model may receive request text.

## Defaults that limit what leaves

- **Private details hidden by default** (D192): before text goes to a cloud model, Jev or a web search, private details and the person's private words (plus the organisation's `PrivateTerms` and this PC's Office author/company) are swapped for placeholders; originals are put back in the answer locally. A local preview shows what a model would get; a receipt lists what left.
- **Offline switch** (D192): only a local model (Ollama) answers; it lowers, never raises, the organisation's level.
- **Organisation policy** (D180, D187): `MaxEgress`, `AllowedProviders`, `AllowedApps`, `DisableAct`, `PrivateTerms` only ever lower what Orbyn may do or send.
- **Never leaves** (CLAUDE.md rule 6): window handles, process ids, credentials, keys, executable paths, screenshots (one exception below). Screen text is scrubbed (`Tainted.of`) before any model sees it.

## Data paths

| When | What may leave the PC, and to whom | Control |
|---|---|---|
| Chat, Plan, Ideate, research, Teach and Act planning | Request text and selected context to the configured model: a cloud provider, the company gateway (D187), or the person's own ChatGPT plan (D177). Ollama keeps it on the PC. Hidden-by-default applies. | Provider choice; offline switch; policy |
| Teach/Act control choice | Scrubbed names and types of on-screen controls to Jev. Typed text is never read; only a field's text length is, and never for password fields. | Offline switch; policy |
| Optional window pictures (D179) | After a text-only choice fails, a picture of a bound window with only chrome controls kept to Jev. Off by default; never stored by Orbyn. | Settings; `MaxEgress` |
| Web research, routines, Ask a link | Search queries and page requests to the configured research services and the named site. Routines run on schedule while the PC is awake. | Start/pause/delete in Work |
| Background web task (D202) | Orbyn's own hidden Chrome visits the address the person approved; page text (scrubbed) goes to Jev to choose clicks. Throwaway profile, never signed in, downloads blocked. | Per-task approval; Stop |
| Calendar and mail views | Fetched from the calendar address / mailbox the person connected; kept nowhere. Calendar titles used in "Ideas for you" are scrubbed and quoted. | Connect/disconnect; policy |
| GitHub (read-only) | Bounded GET requests with the person's token (Windows Credential Manager). | Disconnect |
| Tools from other apps (D197) | A tool server the person adds gets the arguments they see and approve; it may send them anywhere. Refused when offline or at `MaxEgress` local. | Person starts every call |
| Other agents reading Orbyn (MCP server) | Reviewed Company Brain facts and saved workflows, scrubbed, to an agent the person allowed. Off by default; audited. | Brain › Setup |
| Sharing a case, sending a letter (D194) | An encrypted case file to a folder the person names; a letter to the address they enter. Teamwork is off by default; each has its own last look. | Settings; per send |
| Team bundle (D187) | A bundle the owner signs and publishes to the team folder. Off until the owner turns teamwork on. | Owner only |
| Crash reports (D191) | Exception type names, Orbyn package frames and versions only (never messages, locals, paths or names) to a Sentry-compatible address IT names. Off by default; needs both IT policy and the person's switch. | Privacy setting; policy |
| Check for updates | One GET to GitHub's public releases API, generic User-Agent, only when pressed. | Offline switch; policy |

## On the PC only

- **Audit log** (D187): append-only, hash-chained; event names and allow-listed fields only, never goals, screen or page text. Readable in Settings ("What Orbyn did"); exportable with its verification.
- **Crash logs**: local traceback after secret redaction; file paths can remain. Inspect before sharing.
- **Retention and deletion**: memories can be paused, corrected, forgotten or erased in Brain; company facts have review and retirement states; Work keeps bounded recent lists. There is still no single erase-everything control with a guaranteed retention period for every local file.

## Before customer use (owner)

Approve the exact provider and subprocessor list with their retention terms; a contact and deletion process; legal terms; and the claims about the optional picture path and the background browser.
