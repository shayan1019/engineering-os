# EOS NEXUS — Ultimate Mission Control design reference

![Animated Mission Control design preview](assets/eos-nexus-mission-control.svg)

This is a visual acceptance target, not a claim of implemented or verified functionality. All displayed values, hosts, states and activity in the SVG are illustrative. The native desktop implementation must use actual runtime evidence.

## Layout and interaction

- Dark obsidian surfaces, cyan/violet rotating CEO rings, directional event packets, and green security radar. Preserve reduced motion and low-resource settings.
- Header: selected project, host/session, actual engine/build identity, mode, connection state, current model/provider, host switching and All Projects.
- Eight inventory cards: Skill Catalog (total/selected/loaded/in use/completed), Specialist Agents (registered/selected/running/completed), MCP/Tools (servers/tools/calls), Projects (active/registered), Host Sessions (active/total), Objectives (open/completed), Quality Gates (pass/fail/blocked/running), Live Events (processed/dropped/security decisions). Count distinct IDs at a clearly labeled scope; do not mix global catalog counts with per-session execution counts. Unavailable fields are UNKNOWN or not reported, not zero.
- Center: EOS Core / Chief Architect, task/risk/project router, evidence-driven edges and packets. Context resolution alone is not agent execution. Show actual execution, selection and idle states separately.
- Left: Discipline Intelligence, Skill Intelligence, MCP/Tools, Model/Provider, Project Context, Graphify, Guardian/EDR and Orchestrators. Right: dynamically discovered actual specialist roles and lifecycle; do not hardcode a fixed roster or force every agent to run.
- Below topology: clickable inspector with project/session scope, timestamps, revision, digest, reason and evidence reference. Every node and counter opens details. Preserve fit/zoom/pan/fullscreen, replay, event filters, export with redaction and accessible keyboard navigation.
- Lower panels: Discipline & Skills, Live Operation Stream, Security Radar (real ALLOW/ASK/DENY and other outcomes), Project Brain / Work Ledger (objective, hub, strict mode, review, graph, recovery), Quality Gate/Evidence and Promotion/Recovery.
- Runtime footer: measured NEXUS process CPU, memory, render FPS and EOS activation latency, clearly labeled scope and sampling interval. If unavailable, show UNKNOWN. Do not infer hardware metrics from design numbers.
- Responsive native layout at ordinary desktop resolutions and Windows DPI scaling, with scroll/collapse/detail views rather than clipped text. Auto-follow new authorized live sessions; user can pin a session. Panel close/tray/exit never stops coding hosts. Auto-open honors preferences.

## Evidence semantics

Discipline status: AVAILABLE, CONTEXT_EMITTED, INJECTED, VERIFIED, UNAVAILABLE, UNKNOWN. Use the actual installed revision and digest. The Fable 5.2 and GPT-6.2 Astra labels refer to methodology inspirations, not claims that these model providers are running or that their proprietary instructions are present. No extra model calls for the observer.

Skills: DISCOVERED, SELECTED, LOADED, IN_USE, COMPLETED, FAILED, UNAVAILABLE, UNKNOWN as evidence permits. Agents: discovery, selection, actual execution start, active, completion and failure are distinct. Guardian observations are not blanket enforcement claims. Gate PASS requires verified, scoped evidence. Historical/replayed events are labeled and never counted as new live events. Unsupported providers/adapters remain honestly classified. Animation follows actual observed events; do not synthesize execution to fill the screen.

## Native acceptance criteria

1. All eight cards, graph, inspector and lower sections present in the actual native executable, with live values derived from registry/observer/runtime contracts and consistent scope.
2. Fresh host task demonstrates actual discipline receipt, selection, tool/agent lifecycle where supported, security and verified gate events; missing host coverage remains visibly unknown.
3. Multi-session follow/pin, session isolation, deduplication, replay, backpressure and privacy redaction are tested; old history cannot crowd out live events.
4. Desktop screenshots at ordinary 100/125/150% DPI and measured CPU/RAM/FPS/activation latency. Reduced motion, tray, single-instance, auto-open and exit tested.
5. Preserve all existing engine, permission, ledger, recovery, installer and host behaviors. Validate installed build identity, upgrade/repair/rollback and independent regression; source-only or mock demonstration does not prove installed acceptance.

See [Windows desktop documentation](EOS_NEXUS_WINDOWS.md) for the existing native implementation and its evidence limitations.

## Mandatory Skill Intelligence inspector (keep the existing skill list)

The existing Skills tab/list is a required feature, not replaced by the eight overview cards. Make it available beside the live topology and as a full detail view. Default to the selected live session, with clearly labeled catalog and All Projects scopes. Show a searchable, scrollable list of actual skill names and lifecycle states; provide filters for All, Selected, Loaded, In use, Completed, Rejected, Failed and Unknown. Pin selected/loaded/in-use skills above the catalog so the user immediately sees which skills were chosen. Each row shows the canonical display name, optional legacy ID, lifecycle badge, source/revision, selection reason, task/session association and last observed time where available. Clicking opens evidence, selection reason, loading provenance and rejection or failure reason; no raw prompts, secrets or private payloads. Preserve the existing Agents, Inspector, Runtime and Discipline tabs. Show actual total, selected, loaded and used counts in the header and keep counts consistent with the filtered scope. A router recommendation is SELECTED only, never LOADED or IN_USE without corresponding evidence. If there is no selection, show a clear empty state rather than hiding the catalog. Test both selection-only and real native loading, session switches, long catalogs, filtering, keyboard navigation and DPI clipping.
