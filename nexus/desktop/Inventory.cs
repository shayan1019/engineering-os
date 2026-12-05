using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.Linq;
using System.Text;
using System.Windows.Forms;

namespace Eos.Nexus
{
    // Layout metrics. Windows scales point-sized fonts itself; pixel constants go through Px().
    // A simulated factor (--dpi-scale) scales both so layout can be checked on a 100% display.
    internal static class UiScale
    {
        internal static float Factor = 1f;
        internal static float FontRatio = 1f;

        internal static float SystemFactor()
        {
            using (var graphics = Graphics.FromHwnd(IntPtr.Zero)) return graphics.DpiX / 96f;
        }

        internal static void Configure(float simulated)
        {
            float system = SystemFactor();
            Factor = simulated > 0 ? simulated : system;
            FontRatio = simulated > 0 ? simulated / system : 1f;
            Palette.Body = new Font("Segoe UI", 9.5f * FontRatio);
            Palette.Small = new Font("Segoe UI", 8.5f * FontRatio);
            Palette.Label = new Font("Segoe UI Semibold", 9.5f * FontRatio);
            Palette.Mono = new Font("Consolas", 9.5f * FontRatio);
            Palette.Title = new Font("Segoe UI Semibold", 13.0f * FontRatio);
            Palette.Core = new Font("Segoe UI Semibold", 36.0f * FontRatio);
            Palette.Big = new Font("Segoe UI Semibold", 26.0f * FontRatio);
            Palette.Huge = new Font("Segoe UI Semibold", 34.0f * FontRatio);
        }

        internal static int Px(int value) { return (int)Math.Round(value * Factor); }
        internal static Size Px(int width, int height) { return new Size(Px(width), Px(height)); }
        internal static Padding Px(int left, int top, int right, int bottom)
        {
            return new Padding(Px(left), Px(top), Px(right), Px(bottom));
        }

        // Topology text lives in world units that the topology scales itself; cancel the DPI and simulation factors.
        internal static float WorldFont(Graphics graphics) { return 96f / graphics.DpiY / FontRatio; }
    }

    internal sealed class CardLine
    {
        internal string Tag, Label, Value;
        internal Color Tone = Palette.Text;
    }

    internal sealed class CardData
    {
        internal string Key, Title, Scope, Detail;
        internal Color Accent = Palette.Cyan;
        internal readonly List<CardLine> Lines = new List<CardLine>();

        internal CardLine Add(string tag, string label, string value, Color? tone = null)
        {
            var line = new CardLine { Tag = tag, Label = label, Value = value,
                Tone = value == Inventory.Unknown ? Palette.Muted : tone ?? Palette.Text };
            Lines.Add(line);
            return line;
        }
    }

    // One evidence scope: either the selected session, or every live session when no session is selected.
    internal sealed class ScopeInfo
    {
        internal string Tag, Label;
        internal List<SessionInfo> Sessions = new List<SessionInfo>();
        internal bool Single, Partial;
        internal bool Available { get { return Sessions.Count > 0; } }
    }

    internal sealed class SkillObservation
    {
        internal string Id, State, Host, Session, Evidence, Mechanism, Task, Failure;
        internal string SelectedReason, SelectedTask, SelectedEvidence, LoadedMechanism, LoadedEvidence;
        internal DateTime Timestamp, SelectedAt, LoadedAt;
        internal bool WasSelected, WasLoaded;
    }

    internal static class Inventory
    {
        internal const string Unknown = "UNKNOWN";
        private static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;

        internal static readonly Dictionary<string, string> LegacyAlias = new Dictionary<string, string>
            { { "fable5-thinking", "fable-5-1" }, { "graph-engineering", "fable-5-1" } };

        internal static string Short(string value)
        {
            return value.Length > 12 ? value.Substring(0, 12) : value;
        }

        internal static string Number(long? value, bool lowerBound = false)
        {
            return value.HasValue ? value.Value.ToString("N0", Invariant) + (lowerBound ? "+" : "") : Unknown;
        }

        internal static ScopeInfo Scope(Snapshot snapshot, SessionInfo selected)
        {
            var scope = new ScopeInfo();
            if (selected != null)
            {
                scope.Tag = "SES";
                scope.Single = true;
                scope.Label = "session " + Short(selected.Id) + " (" + (selected.Host.Length == 0 ? "host unknown" : selected.Host) + ")";
                var current = snapshot.Sessions.FirstOrDefault(x => x.Key == selected.Key);
                if (current != null && current.Stats != null) scope.Sessions.Add(current);
            }
            else
            {
                scope.Tag = "ALL";
                var live = snapshot.Sessions.Where(x => x.Mode == "live").ToList();
                scope.Sessions = live.Where(x => x.Stats != null).ToList();
                scope.Partial = scope.Sessions.Count < live.Count;
                scope.Label = "all live sessions (" + (scope.Partial ? scope.Sessions.Count.ToString(Invariant) + "/"
                    + live.Count.ToString(Invariant) + " reporting" : live.Count.ToString(Invariant)) + ")";
            }
            return scope;
        }

        private static Dictionary<string, object> Group(SessionInfo session, string name)
        {
            return Wire.Map(Wire.Get(session.Stats, name));
        }

        private static long? Sum(ScopeInfo scope, string group, string key)
        {
            if (!scope.Available) return null;
            long total = 0;
            foreach (var session in scope.Sessions)
                total += Wire.Count(group == null ? session.Stats : Group(session, group), key) ?? 0;
            return total;
        }

        // Latest observation per skill id across the scope, from the bounded per-session rows.
        internal static Dictionary<string, SkillObservation> SkillRows(ScopeInfo scope, out bool truncated)
        {
            truncated = false;
            var result = new Dictionary<string, SkillObservation>(StringComparer.Ordinal);
            foreach (var session in scope.Sessions)
            {
                long total = Wire.Count(session.Stats, "skillTotal") ?? 0;
                var rows = Wire.Array(session.Stats, "skills").Select(Wire.Map).ToList();
                if (total > rows.Count) truncated = true;
                foreach (var row in rows)
                {
                    string id = Wire.String(row, "id");
                    if (id.Length == 0) continue;
                    var item = new SkillObservation { Id = id, State = Wire.String(row, "state"),
                        Host = Wire.String(row, "host"), Session = session.Id, Evidence = Wire.String(row, "evidence"),
                        Mechanism = Wire.String(row, "mechanism"), Task = Wire.String(row, "task"),
                        Failure = Wire.String(row, "failure"), Timestamp = Wire.Time(row, "ts") };
                    var selected = Wire.Get(row, "selected") as Dictionary<string, object>;
                    if (selected != null)
                    {
                        item.WasSelected = true;
                        item.SelectedReason = Wire.String(selected, "reason");
                        item.SelectedTask = Wire.String(selected, "task");
                        item.SelectedEvidence = Wire.String(selected, "evidence");
                        item.SelectedAt = Wire.Time(selected, "ts");
                    }
                    var loaded = Wire.Get(row, "loaded") as Dictionary<string, object>;
                    if (loaded != null)
                    {
                        item.WasLoaded = true;
                        item.LoadedMechanism = Wire.String(loaded, "mechanism");
                        item.LoadedEvidence = Wire.String(loaded, "evidence");
                        item.LoadedAt = Wire.Time(loaded, "ts");
                    }
                    SkillObservation previous;
                    if (!result.TryGetValue(id, out previous)) { result[id] = item; continue; }
                    // Merge across live sessions: evidence of selection or load in any session is kept, and the
                    // furthest lifecycle state wins, so a skill loaded anywhere stays loaded and pinned.
                    var keep = StateRank(item.State) < StateRank(previous.State) ? item
                        : StateRank(item.State) > StateRank(previous.State) ? previous
                        : (previous.Timestamp <= item.Timestamp ? item : previous);
                    var other = keep == item ? previous : item;
                    keep.WasSelected |= other.WasSelected;
                    keep.WasLoaded |= other.WasLoaded;
                    if (other.WasSelected && keep.SelectedEvidence.Length == 0)
                    { keep.SelectedReason = other.SelectedReason; keep.SelectedTask = other.SelectedTask; keep.SelectedEvidence = other.SelectedEvidence; keep.SelectedAt = other.SelectedAt; }
                    if (other.WasLoaded && keep.LoadedEvidence.Length == 0)
                    { keep.LoadedMechanism = other.LoadedMechanism; keep.LoadedEvidence = other.LoadedEvidence; keep.LoadedAt = other.LoadedAt; }
                    if (other.Timestamp > keep.Timestamp) keep.Timestamp = other.Timestamp;
                    result[id] = keep;
                }
            }
            return result;
        }

        internal static int StateRank(string state)
        {
            switch (state)
            {
                case "IN_USE": return 0;
                case "LOADED": return 1;
                case "RECOMMENDED": return 2;
                case "COMPLETED": return 3;
                case "NOT_USED": return 3;
                case "FAILED": return 4;
                case "REJECTED": return 5;
                case "UNAVAILABLE": return 6;
                case "DISCOVERED": return 8;
                default: return 7;
            }
        }

        private static string FormatCounts(IEnumerable<KeyValuePair<string, long>> pairs)
        {
            var text = String.Join(" · ", pairs.Where(x => x.Value > 0).OrderByDescending(x => x.Value)
                .ThenBy(x => x.Key, StringComparer.Ordinal).Take(2).Select(x => x.Key + " " + x.Value.ToString(Invariant)));
            return text.Length == 0 ? Unknown : text;
        }

        private static long CountAt(Dictionary<string, object> map, params string[] keys)
        {
            long total = 0;
            foreach (string key in keys) total += Wire.Count(map, key) ?? 0;
            return total;
        }

        internal static List<CardData> Build(Snapshot snapshot, SessionInfo selected, string mode, Func<string, string, string> t)
        {
            bool connected = snapshot != Snapshot.Empty;
            var scope = Scope(snapshot, selected);
            string scopeName = scope.Single ? "SESSION" : "LIVE SESSIONS";
            var cards = new List<CardData>();

            // SKILLS
            var skills = new CardData { Key = "skills", Title = t("SKILLS", "BECERİLER"), Accent = Palette.Violet,
                Scope = "catalog + " + scopeName.ToLowerInvariant() };
            var skillIndex = Wire.Map(Wire.Get(snapshot.Registries, "SKILL_INDEX"));
            bool catalogKnown = Wire.String(skillIndex, "state") == "discovered";
            // Global and workspace catalogs are different scopes; one number would hide which it counts.
            var counters = Wire.Map(Wire.Get(skillIndex, "counters"));
            if (catalogKnown && counters != null && Wire.Count(counters, "entries") != null)
            {
                // One row (the card has five lines): each number is labelled by its scope. Collisions and the
                // host-loadable state are in the detail panel.
                skills.Add("CAT", t("catalog ws / global / unique", "katalog çalışma/genel/benzersiz"),
                    Number(Wire.Count(counters, "workspace")) + " / " + Number(Wire.Count(counters, "global")) + " / " + Number(Wire.Count(counters, "unique")));
            }
            else
                skills.Add("CAT", t("catalog total", "katalog toplam"), catalogKnown ? Number(snapshot.Items("SKILL_INDEX").Count()) : Unknown);
            bool truncated = false;
            Dictionary<string, SkillObservation> union = null;
            if (scope.Available && !scope.Single) union = SkillRows(scope, out truncated);
            Func<string, long?> tally = key =>
            {
                if (!scope.Available) return null;
                if (scope.Single) return Wire.Count(Wire.Map(Wire.Get(scope.Sessions[0].Stats, "skillTally")), key);
                return union.Values.Count(x => key == "selected" ? x.WasSelected || x.State == "RECOMMENDED"
                    : key == "loaded" ? x.WasLoaded : key == "used" ? x.State == "IN_USE" || x.State == "COMPLETED"
                    : x.State == "COMPLETED");
            };
            bool bound = truncated && !scope.Single;
            skills.Add(scope.Tag, t("selected", "seçili"), Number(tally("selected"), bound));
            skills.Add(scope.Tag, t("loaded (host)", "yüklü (host)"), Number(tally("loaded"), bound));
            skills.Add(scope.Tag, t("used (host)", "kullanılan (host)"), Number(tally("used"), bound));
            skills.Add(scope.Tag, t("completed", "tamamlanan"), Number(tally("completed"), bound));
            skills.Detail = DetailSkills(snapshot, scope, skills, t);
            cards.Add(skills);

            // AGENTS
            var agents = new CardData { Key = "agents", Title = t("AGENTS", "AJANLAR"), Accent = Palette.Cyan,
                Scope = "registry + " + scopeName.ToLowerInvariant() };
            var agentRegistry = Wire.Map(Wire.Get(snapshot.Registries, "AGENT_REGISTRY"));
            agents.Add("CAT", t("registered", "kayıtlı"), Wire.String(agentRegistry, "state") == "discovered"
                ? Number(snapshot.Items("AGENT_REGISTRY").Count()) : Unknown);
            Func<string[], long?> agentCount = states => scope.Available
                ? scope.Sessions.Sum(x => CountAt(Group(x, "agentCounts"), states)) : (long?)null;
            agents.Add(scope.Tag, t("selected", "seçili"), Number(agentCount(new[] { "SELECTED" })));
            agents.Add(scope.Tag, t("started/running", "başladı/çalışıyor"), Number(agentCount(new[] { "STARTED", "RUNNING" })));
            agents.Add(scope.Tag, t("completed", "tamamlanan"), Number(agentCount(new[] { "COMPLETED" })));
            var failedCount = agentCount(new[] { "FAILED" });
            var failed = agents.Add(scope.Tag, t("failed / denied", "başarısız / red"),
                failedCount.HasValue ? Number(failedCount) + " / " + Number(agentCount(new[] { "DENIED" })) : Unknown);
            if (failedCount.HasValue && failedCount.Value > 0) failed.Tone = Palette.Red;
            agents.Detail = DetailAgents(snapshot, scope, agents, t);
            cards.Add(agents);

            // MCP / TOOLS
            var tools = new CardData { Key = "tools", Title = t("MCP / TOOLS", "MCP / ARAÇLAR"), Accent = Palette.Violet,
                Scope = scopeName.ToLowerInvariant() };
            string sigma = scope.Single ? "" : " Σ";
            long? serverCount = Sum(scope, null, "serverCount");
            long? connectedServers = !scope.Available ? (long?)null
                : scope.Sessions.Sum(x => CountAt(Group(x, "servers"), "connected"));
            tools.Add(scope.Tag, t("servers connected", "bağlı sunucu") + sigma,
                serverCount.HasValue && serverCount.Value > 0 ? Number(connectedServers) : Unknown);
            long? names = Sum(scope, "tools", "names");
            tools.Add(scope.Tag, t("tools observed", "gözlenen araç") + sigma, names.HasValue && names.Value > 0 ? Number(names) : Unknown);
            long? done = Sum(scope, "tools", "completed"), failedCalls = Sum(scope, "tools", "failed");
            long? calls = done.HasValue ? done.Value + (failedCalls ?? 0) : (long?)null;
            tools.Add(scope.Tag, t("real calls", "gerçek çağrı"), Number(calls));
            var failedLine = tools.Add(scope.Tag, t("failed calls", "başarısız çağrı"), Number(failedCalls));
            if (failedCalls.HasValue && failedCalls.Value > 0) failedLine.Tone = Palette.Red;
            tools.Add(scope.Tag, t("denied", "reddedilen"), Number(Sum(scope, "tools", "denied")));
            tools.Detail = DetailTools(snapshot, scope, tools, t);
            cards.Add(tools);

            // PROJECTS (global)
            var projects = new CardData { Key = "projects", Title = t("PROJECTS", "PROJELER"), Accent = Palette.Cyan,
                Scope = "global" };
            int total = snapshot.Projects.Count;
            int active = snapshot.Projects.Keys.Count(id => snapshot.Sessions.Any(x => x.Project == id && x.Mode == "live"));
            int pending = snapshot.Projects.Keys.Count(id => !snapshot.Sessions.Any(x => x.Project == id));
            projects.Add("GLB", t("total", "toplam"), connected ? Number(total) : Unknown);
            projects.Add("GLB", t("active (live session)", "etkin (canlı oturum)"), connected ? Number(active) : Unknown);
            projects.Add("GLB", t("pending (no session)", "bekleyen (oturum yok)"), connected ? Number(pending) : Unknown);
            projects.Detail = DetailProjects(snapshot, projects, t);
            cards.Add(projects);

            // HOST SESSIONS (global)
            var hosts = new CardData { Key = "hosts", Title = t("HOST SESSIONS", "HOST OTURUMLARI"), Accent = Palette.Violet,
                Scope = "global" };
            hosts.Add("GLB", t("total observed", "gözlenen toplam"), connected ? Number(snapshot.Sessions.Count) : Unknown);
            hosts.Add("GLB", t("active", "etkin"), connected ? Number(snapshot.Sessions.Count(x => x.Mode == "live")) : Unknown);
            hosts.Add("GLB", t("hosts", "hostlar"), connected ? FormatCounts(snapshot.Sessions.Where(x => x.Host.Length > 0)
                .GroupBy(x => x.Host).Select(x => new KeyValuePair<string, long>(x.Key, x.Count()))) : Unknown);
            var models = snapshot.Sessions.Where(x => x.Stats != null && Wire.String(x.Stats, "model").Length > 0)
                .GroupBy(x => Wire.String(x.Stats, "model")).Select(x => new KeyValuePair<string, long>(x.Key, x.Count()));
            hosts.Add("GLB", t("models", "modeller"), connected ? FormatCounts(models) : Unknown);
            hosts.Detail = DetailHosts(snapshot, hosts, t);
            cards.Add(hosts);

            // OBJECTIVES (global, from workspace ledgers)
            var objectives = new CardData { Key = "objectives", Title = t("OBJECTIVES", "HEDEFLER"), Accent = Palette.Cyan,
                Scope = "global ledgers" };
            var reporting = snapshot.Ledgers.Values.Select(x => Wire.Get(x, "objectives") as Dictionary<string, object>)
                .Where(x => x != null).ToList();
            Func<string, string> objective = key => reporting.Count == 0 ? Unknown
                : Number(reporting.Sum(x => Wire.Count(x, key) ?? 0));
            objectives.Add("GLB", t("open", "açık"), objective("open"));
            objectives.Add("GLB", t("in progress", "sürüyor"), objective("inProgress"));
            var blocked = objectives.Add("GLB", t("blocked", "engelli"), objective("blocked"));
            if (blocked.Value != Unknown && blocked.Value != "0") blocked.Tone = Palette.Amber;
            objectives.Add("GLB", t("completed", "tamamlanan"), objective("completed"));
            objectives.Detail = DetailObjectives(snapshot, objectives, reporting.Count, t);
            cards.Add(objectives);

            // QUALITY GATES (PASS only when the digest matches an on-disk artifact)
            var gates = new CardData { Key = "gates", Title = t("QUALITY GATES", "KALİTE KAPILARI"), Accent = Palette.Green,
                Scope = scopeName.ToLowerInvariant() };
            bool gateEvidence = scope.Available && scope.Sessions.Any(x => Group(x, "gates").Count > 0);
            Func<string, string> gate = key => gateEvidence ? Number(Sum(scope, "gates", key)) : Unknown;
            gates.Add(scope.Tag, "PASS", gate("PASS"), Palette.Green);
            var gateFail = gates.Add(scope.Tag, "FAIL", gate("FAIL"));
            if (gateFail.Value != Unknown && gateFail.Value != "0") gateFail.Tone = Palette.Red;
            var gateBlocked = gates.Add(scope.Tag, "BLOCKED", gate("BLOCKED"));
            if (gateBlocked.Value != Unknown && gateBlocked.Value != "0") gateBlocked.Tone = Palette.Amber;
            gates.Add(scope.Tag, "RUNNING", gate("RUNNING"), Palette.Cyan);
            gates.Add(scope.Tag, "UNVERIFIED", gate("UNVERIFIED"), Palette.Amber);
            gates.Detail = DetailGates(snapshot, scope, gates, t);
            cards.Add(gates);

            // LIVE EVENTS (stream + session security decisions)
            var live = new CardData { Key = "events", Title = t("LIVE EVENTS", "CANLI OLAYLAR"), Accent = Palette.Cyan,
                Scope = "stream + " + scopeName.ToLowerInvariant() };
            var stream = snapshot.Stream;
            live.Add("STR", t("live / hist", "canlı / geçmiş"), stream == null ? Unknown
                : Number(Wire.Count(stream, "live")) + " / " + Number(Wire.Count(stream, "historical")));
            live.Add("STR", t("pending files", "bekleyen dosya"), stream == null ? Unknown : Number(Wire.Count(stream, "pendingFiles")));
            long? lost = stream == null ? (long?)null
                : Wire.Map(Wire.Get(stream, "rejected")).Values.Sum(x => Wire.Number(x) ?? 0)
                  + Wire.Map(Wire.Get(stream, "dropped")).Values.Sum(x => Wire.Number(x) ?? 0);
            var lostLine = live.Add("STR", t("dropped / rejected", "düşen / reddedilen"), Number(lost));
            if (lost.HasValue && lost.Value > 0) lostLine.Tone = Palette.Amber;
            string decisions = Unknown, split = Unknown;
            if (scope.Available)
            {
                long allow = Sum(scope, "security", "ALLOW") ?? 0, ask = Sum(scope, "security", "ASK") ?? 0,
                    deny = Sum(scope, "security", "DENY") ?? 0;
                decisions = (allow + ask + deny).ToString("N0", Invariant);
                split = allow + "/" + ask + "/" + deny;
            }
            live.Add(scope.Tag, t("security decisions", "güvenlik kararları"), decisions);
            live.Add(scope.Tag, t("allow/ask/deny", "izin/sor/ret"), split);
            live.Detail = DetailEvents(snapshot, scope, live, t);
            cards.Add(live);
            if (!scope.Single && scope.Partial)
                foreach (var card in cards)
                    foreach (var line in card.Lines)
                        // Only plain numeric counts are lower bounds; strings and pair values are left as reported.
                        if (line.Tag == "ALL" && line.Value.Length > 0 && line.Value.All(c => Char.IsDigit(c) || c == ','))
                            line.Value += "+";
            return cards;
        }

        private static string Header(CardData card, ScopeInfo scope, Func<string, string, string> t)
        {
            var sb = new StringBuilder(card.Title).AppendLine();
            sb.AppendLine(t("Scope tags: WSP = workspace catalog · CAT = global catalog/registry · HST = host loader evidence · GLB = global observation · ",
                "Kapsam: WSP = çalışma alanı kataloğu · CAT = genel katalog/kayıt · HST = host yükleyici kanıtı · GLB = genel gözlem · ")
                + "SES = " + t("selected session", "seçili oturum") + " · ALL = "
                + t("all live sessions", "tüm canlı oturumlar") + " · STR = " + t("observer stream", "gözlemci akışı"));
            sb.AppendLine(t("Session scope in view", "Görünümdeki oturum kapsamı") + ": " + scope.Label);
            sb.AppendLine();
            foreach (var line in card.Lines)
                sb.AppendLine("[" + line.Tag + "] " + line.Label + "  " + line.Value);
            sb.AppendLine();
            if (scope.Partial) sb.AppendLine(t("Partial scope: only sessions with detailed telemetry are included; values with + are lower bounds.",
                "Kısmi kapsam: yalnızca ayrıntılı telemetrisi olan oturumlar dahildir; + işaretli değerler alt sınırdır."));
            sb.AppendLine(t("Session tallies include receipts already on disk when NEXUS attached (historical tail).",
                "Oturum sayımları NEXUS bağlanırken diskte olan (geçmiş) makbuzları da içerir."));
            sb.AppendLine(t("UNKNOWN means the source did not report the value; it is never shown as 0.",
                "UNKNOWN, kaynağın değeri bildirmediği anlamına gelir; asla 0 olarak gösterilmez."));
            return sb.ToString();
        }

        private static string DetailSkills(Snapshot snapshot, ScopeInfo scope, CardData card, Func<string, string, string> t)
        {
            var sb = new StringBuilder(Header(card, scope, t));
            sb.AppendLine(t("RECOMMENDED is advice from the router. LOADED, IN_USE and COMPLETED require host evidence; NOT_USED is an observation, not an error.",
                "RECOMMENDED yönlendirici önerisidir. LOADED, IN_USE ve COMPLETED host kanıtı gerektirir; NOT_USED hata değil gözlemdir."));
            var counters = Wire.Map(Wire.Get(Wire.Map(Wire.Get(snapshot.Registries, "SKILL_INDEX")), "counters"));
            if (counters != null && Wire.Count(counters, "entries") != null)
            {
                sb.AppendLine(t("Workspace catalog (project skills)", "Çalışma alanı kataloğu (proje becerileri)") + ": " + Number(Wire.Count(counters, "workspace")));
                sb.AppendLine(t("Global catalog (user-level roots)", "Genel katalog (kullanıcı kökleri)") + ": " + Number(Wire.Count(counters, "global")));
                sb.AppendLine(t("Unique skill names", "Benzersiz beceri adı") + ": " + Number(Wire.Count(counters, "unique"))
                    + " (" + t("entries", "kayıt") + " " + Number(Wire.Count(counters, "entries")) + ")");
                sb.AppendLine(t("Name collisions", "Ad çakışmaları") + ": " + Number(Wire.Count(counters, "collisions")));
                sb.AppendLine(t("Host-loadable", "Host'ta yüklenebilir") + ": " + Unknown + " — " + (Wire.String(counters, "hostLoadableReason") ?? ""));
            }
            sb.AppendLine(t("Open the Skills tab for the searchable list and per-skill evidence.",
                "Aranabilir liste ve beceri başına kanıt için Beceriler sekmesini açın."));
            return sb.ToString();
        }

        private static string DetailAgents(Snapshot snapshot, ScopeInfo scope, CardData card, Func<string, string, string> t)
        {
            var sb = new StringBuilder(Header(card, scope, t));
            sb.AppendLine(t("Lifecycle: DISCOVERED (registry) → SELECTED → STARTED → RUNNING → COMPLETED or FAILED.",
                "Yaşam döngüsü: DISCOVERED (kayıt) → SELECTED → STARTED → RUNNING → COMPLETED veya FAILED."));
            sb.AppendLine(t("Context resolution is not coordination; running needs a host execution event.",
                "Bağlam çözümleme koordinasyon değildir; çalışıyor durumu host yürütme olayı gerektirir."));
            return sb.ToString();
        }

        private static string DetailTools(Snapshot snapshot, ScopeInfo scope, CardData card, Func<string, string, string> t)
        {
            var sb = new StringBuilder(Header(card, scope, t));
            sb.AppendLine(t("Servers come from host MCP reports. Tools observed are distinct names reported or called.",
                "Sunucular host MCP raporlarından gelir. Gözlenen araçlar bildirilen veya çağrılan ayrı adlardır."));
            sb.AppendLine(t("Real calls = completed + failed tool events; denied calls are counted separately.",
                "Gerçek çağrı = tamamlanan + başarısız araç olayları; reddedilenler ayrı sayılır."));
            return sb.ToString();
        }

        private static string DetailProjects(Snapshot snapshot, CardData card, Func<string, string, string> t)
        {
            var sb = new StringBuilder(card.Title).AppendLine().AppendLine();
            foreach (var line in card.Lines) sb.AppendLine("[" + line.Tag + "] " + line.Label + "  " + line.Value);
            sb.AppendLine();
            foreach (var project in snapshot.Projects.Take(48))
            {
                var sessions = snapshot.Sessions.Where(x => x.Project == project.Key).ToList();
                string state = sessions.Count == 0 ? "PENDING" : sessions.Any(x => x.Mode == "live") ? "ACTIVE" : "IDLE";
                sb.AppendLine((project.Value.Length > 0 ? project.Value : Short(project.Key)) + "  ·  " + state
                    + "  ·  " + sessions.Count.ToString(Invariant) + " " + t("sessions", "oturum"));
            }
            return sb.ToString();
        }

        private static string DetailHosts(Snapshot snapshot, CardData card, Func<string, string, string> t)
        {
            var sb = new StringBuilder(card.Title).AppendLine().AppendLine();
            foreach (var line in card.Lines) sb.AppendLine("[" + line.Tag + "] " + line.Label + "  " + line.Value);
            sb.AppendLine().AppendLine(t("Models are known only for sessions with detailed telemetry (most recent sessions).",
                "Modeller yalnızca ayrıntılı telemetrisi olan (en yeni) oturumlar için bilinir."));
            foreach (var session in snapshot.Sessions.OrderByDescending(x => x.LastSeen).Take(24))
                sb.AppendLine(Short(session.Id) + "  " + (session.Host.Length == 0 ? "?" : session.Host) + "  "
                    + session.Mode + "  " + (session.Stats == null ? Unknown : Wire.String(session.Stats, "model")));
            return sb.ToString();
        }

        private static string DetailObjectives(Snapshot snapshot, CardData card, int reporting, Func<string, string, string> t)
        {
            var sb = new StringBuilder(card.Title).AppendLine().AppendLine();
            foreach (var line in card.Lines) sb.AppendLine("[" + line.Tag + "] " + line.Label + "  " + line.Value);
            sb.AppendLine().AppendLine(reporting.ToString(Invariant) + " / " + snapshot.Projects.Count.ToString(Invariant)
                + " " + t("projects report a work ledger. Integrity is not re-verified by NEXUS.",
                "proje iş defteri bildiriyor. Bütünlüğü NEXUS yeniden doğrulamaz."));
            return sb.ToString();
        }

        private static string DetailGates(Snapshot snapshot, ScopeInfo scope, CardData card, Func<string, string, string> t)
        {
            var sb = new StringBuilder(Header(card, scope, t));
            sb.AppendLine(t("Counts are host-reported gate receipts. PASS is counted only when its artifact digest matches a gate artifact on disk for the project; otherwise it is UNVERIFIED.",
                "Sayımlar host tarafından bildirilen kapı makbuzlarıdır. PASS yalnızca artifact özeti diskteki kapı artifactiyle eşleşirse sayılır; aksi halde UNVERIFIED."));
            sb.AppendLine(t("RUNNING appears only when the host reports a gate start.",
                "RUNNING yalnızca host bir kapı başlangıcı bildirirse görünür."));
            return sb.ToString();
        }

        private static string DetailEvents(Snapshot snapshot, ScopeInfo scope, CardData card, Func<string, string, string> t)
        {
            var sb = new StringBuilder(Header(card, scope, t));
            var stream = snapshot.Stream;
            if (stream != null)
            {
                sb.AppendLine(t("Processed since the observer started", "Gözlemci başladığından beri işlenen") + ": "
                    + Number(Wire.Count(stream, "processed")) + "  (live " + Number(Wire.Count(stream, "live"))
                    + ", historical tail " + Number(Wire.Count(stream, "historical")) + ")");
                foreach (var pair in Wire.Map(Wire.Get(stream, "rejected")))
                    sb.AppendLine("rejected  " + pair.Key + "  " + Number(Wire.Number(pair.Value)));
                foreach (var pair in Wire.Map(Wire.Get(stream, "dropped")))
                    sb.AppendLine("dropped  " + pair.Key + "  " + Number(Wire.Number(pair.Value)));
            }
            sb.AppendLine(t("Historical tail events were already on disk when NEXUS attached; they are not new live events.",
                "Geçmiş kuyruk olayları NEXUS bağlanırken diskte vardı; yeni canlı olay sayılmaz."));
            return sb.ToString();
        }
    }

    internal sealed class InventoryCard : Control
    {
        private CardData data = new CardData { Key = "", Title = "" };
        private bool hover;
        internal int ClippedLines { get; private set; }
        internal string ClippedText { get; private set; }
        internal event Action<string> Activated;

        internal InventoryCard()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer
                | ControlStyles.ResizeRedraw | ControlStyles.Selectable | ControlStyles.StandardClick, true);
            TabStop = true;
            Cursor = Cursors.Hand;
            BackColor = Palette.Panel;
            Margin = new Padding(UiScale.Px(3), 0, UiScale.Px(3), 0);
            AccessibleRole = AccessibleRole.PushButton;
        }

        internal CardData Data { get { return data; } }

        private static int SummaryLines { get { return UiScale.Px(100) > 100 ? 3 : 2; } }

        internal static int RequiredHeight()
        {
            return UiScale.Px(20) + Palette.Small.Height + Palette.Big.Height + UiScale.Px(4) + Palette.Small.Height * SummaryLines;
        }

        internal void Show(CardData next)
        {
            bool paintChanged = data.Title != next.Title || data.Scope != next.Scope || data.Accent != next.Accent
                || data.Lines.Count != next.Lines.Count || data.Lines.Where((row, i) =>
                    row.Tag != next.Lines[i].Tag || row.Label != next.Lines[i].Label
                    || row.Value != next.Lines[i].Value || row.Tone != next.Lines[i].Tone).Any();
            data = next;
            if (!paintChanged) return;
            AccessibleName = next.Title + ". " + String.Join(". ", next.Lines.Select(x => x.Label + " " + x.Value));
            Invalidate();
        }

        protected override void OnMouseEnter(EventArgs args) { hover = true; Invalidate(); base.OnMouseEnter(args); }
        protected override void OnMouseLeave(EventArgs args) { hover = false; Invalidate(); base.OnMouseLeave(args); }
        protected override void OnGotFocus(EventArgs args) { Invalidate(); base.OnGotFocus(args); }
        protected override void OnLostFocus(EventArgs args) { Invalidate(); base.OnLostFocus(args); }

        protected override void OnClick(EventArgs args)
        {
            base.OnClick(args);
            Focus();
            if (Activated != null) Activated(data.Key);
        }

        protected override bool IsInputKey(Keys keyData)
        {
            return keyData == Keys.Enter || keyData == Keys.Space || base.IsInputKey(keyData);
        }

        protected override void OnKeyDown(KeyEventArgs args)
        {
            if (args.KeyCode == Keys.Enter || args.KeyCode == Keys.Space)
            {
                args.Handled = true;
                if (Activated != null) Activated(data.Key);
                return;
            }
            base.OnKeyDown(args);
        }

        protected override void OnPaint(PaintEventArgs args)
        {
            var g = args.Graphics;
            g.Clear(Parent != null ? Parent.BackColor : Palette.Obsidian);
            Shape.Panel(g, ClientRectangle, hover ? Color.FromArgb(17, 33, 50) : Palette.Panel,
                Focused ? Palette.Cyan : Palette.With(data.Accent, hover ? 210 : 105), Shape.Radius, Focused ? 2f : 1f);
            var flags = TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.VerticalCenter;
            int clipped = 0;
            var names = new StringBuilder();
            int pad = UiScale.Px(16);
            int y = UiScale.Px(11);
            // Reference design: small caption, one large coloured number, a short summary. The full
            // evidence rows stay in Data.Lines (inspector, accessible name, measurements).
            var caption = ((data.Title ?? "") + (string.IsNullOrEmpty(data.Scope) ? "" : "  ·  " + data.Scope)).ToUpperInvariant();
            int captionWidth = Width - pad * 2;
            if (TextRenderer.MeasureText(g, data.Title ?? "", Palette.Small, Size.Empty, TextFormatFlags.NoPadding).Width > captionWidth) clipped++;
            TextRenderer.DrawText(g, caption, Palette.Small, new Rectangle(pad, y, captionWidth, Palette.Small.Height), Palette.Muted, flags);
            y += Palette.Small.Height;
            string headline = data.Lines.Count > 0 ? data.Lines[0].Value : "";
            bool headlineUnknown = headline == Inventory.Unknown;
            if (headlineUnknown) headline = "—";   // honest "no evidence", not a number-sized word
            var headlineTone = headlineUnknown ? Palette.Muted : data.Accent;
            var bigFlags = TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.EndEllipsis | TextFormatFlags.Left;
            var bigFont = TextRenderer.MeasureText(g, headline, Palette.Big, Size.Empty, TextFormatFlags.NoPadding).Width > captionWidth
                ? Palette.Label : Palette.Big;
            TextRenderer.DrawText(g, headline, bigFont, new Rectangle(pad, y, captionWidth, Palette.Big.Height), headlineTone, bigFlags | TextFormatFlags.VerticalCenter);
            y += Palette.Big.Height + UiScale.Px(4);
            var parts = new List<string>();
            int unknown = headlineUnknown ? 1 : 0;
            for (int i = 1; i < data.Lines.Count; i++)
            {
                var row = data.Lines[i];
                if (row.Value == Inventory.Unknown) { unknown++; continue; }
                bool numeric = row.Value.Length > 0 && (char.IsDigit(row.Value[0]) || row.Value[0] == '≥');
                parts.Add(numeric ? row.Value + " " + row.Label : row.Label + " " + row.Value);
            }
            if (unknown > 0) parts.Add(unknown + " " + (unknown == 1 ? "value" : "values") + " unknown (no session evidence)");
            string summary = string.Join("  ·  ", parts);
            var summaryBox = new Rectangle(pad, y, captionWidth, Palette.Small.Height * SummaryLines);
            var wrap = TextFormatFlags.WordBreak | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix | TextFormatFlags.NoPadding | TextFormatFlags.Left | TextFormatFlags.Top;
            var need = TextRenderer.MeasureText(g, summary, Palette.Small, new Size(captionWidth, 0), TextFormatFlags.WordBreak | TextFormatFlags.NoPadding);
            if (need.Height > summaryBox.Height) { clipped++; names.Append(data.Title).Append(';'); }
            TextRenderer.DrawText(g, summary, Palette.Small, summaryBox, Palette.Muted, wrap);
            ClippedLines = clipped;
            ClippedText = names.ToString();
        }
    }

    internal sealed class SkillItem
    {
        internal string Id, Display, Legacy, State, Source, Scope, Revision;
        internal SkillObservation Observed;
        internal bool Pinned;

        public override string ToString()
        {
            return State.Replace('_', ' ').PadRight(10) + "  " + Display + (Source.Length > 0 && Source != Inventory.Unknown ? "  ·  " + Source : "");
        }
    }

    internal sealed class SkillModel
    {
        internal static readonly string[] Filters = { "ALL", "DISCOVERED", "RECOMMENDED", "LOADED", "IN_USE", "NOT_USED", "COMPLETED",
            "REJECTED", "FAILED", "UNAVAILABLE", "UNKNOWN" };
        private static readonly string[] Known = { "DISCOVERED", "RECOMMENDED", "LOADED", "IN_USE", "NOT_USED", "COMPLETED", "REJECTED",
            "FAILED", "UNAVAILABLE" };
        internal readonly List<SkillItem> Items = new List<SkillItem>();
        internal string Label = "", Mode = "session";
        internal int Catalog;
        internal bool CatalogKnown, Truncated, SessionEvidence;
        internal int Selected, Loaded, InUse, Completed;

        internal static string DisplayName(string id)
        {
            return id == "fable-5-1" ? "EOS Unified Engineering Discipline" : id;
        }

        internal static SkillModel Build(Snapshot snapshot, SessionInfo selected, string kind)
        {
            var model = new SkillModel { Mode = kind };
            var catalog = new Dictionary<string, string[]>(StringComparer.Ordinal);
            foreach (var row in snapshot.SkillCatalog) catalog[row[0]] = row;
            var names = new HashSet<string>(snapshot.Items("SKILL_INDEX"), StringComparer.Ordinal);
            names.UnionWith(catalog.Keys);
            model.CatalogKnown = names.Count > 0;
            model.Catalog = names.Count;
            Dictionary<string, SkillObservation> observed = new Dictionary<string, SkillObservation>(StringComparer.Ordinal);
            var scope = kind == "catalog" ? new ScopeInfo { Tag = "CAT", Label = "catalog (global)" }
                : kind == "all" ? Inventory.Scope(snapshot, null) : Inventory.Scope(snapshot, selected);
            if (kind == "catalog") model.Label = "CATALOG (global, no session evidence)";
            else
            {
                bool truncated;
                observed = Inventory.SkillRows(scope, out truncated);
                model.Truncated = truncated || scope.Partial;
                model.Label = (kind == "all" ? "ALL PROJECTS · " : "SCOPE ") + scope.Label;
                model.SessionEvidence = scope.Available;
            }
            names.UnionWith(observed.Keys);
            foreach (string name in names)
            {
                SkillObservation seen;
                observed.TryGetValue(name, out seen);
                string[] meta;
                catalog.TryGetValue(name, out meta);
                string state = seen == null ? "DISCOVERED" : seen.State;
                if (!Known.Contains(state)) state = "UNKNOWN";
                string alias;
                var aliases = Inventory.LegacyAlias.Where(x => x.Value == name).Select(x => x.Key)
                    .Where(x => names.Contains(x)).OrderBy(x => x, StringComparer.Ordinal).ToList();
                if (Inventory.LegacyAlias.TryGetValue(name, out alias)) aliases.Insert(0, "legacy alias of " + alias);
                var item = new SkillItem { Id = name, Display = DisplayName(name), State = state,
                    Legacy = String.Join(", ", aliases),
                    Source = meta == null ? "UNKNOWN" : meta[1],
                    Scope = meta == null ? "UNKNOWN" : meta[2], Revision = meta == null || meta[3].Length == 0 ? "UNKNOWN" : meta[3],
                    Observed = seen };
                item.Pinned = state == "RECOMMENDED" || state == "LOADED" || state == "IN_USE";
                model.Items.Add(item);
            }
            model.Items.Sort(Compare);
            if (kind != "catalog")
            {
                model.Selected = model.Items.Count(x => x.Observed != null && (x.Observed.WasSelected || x.State == "RECOMMENDED"));
                model.Loaded = model.Items.Count(x => x.Observed != null && x.Observed.WasLoaded);
                model.InUse = model.Items.Count(x => x.State == "IN_USE" || x.State == "COMPLETED");
                model.Completed = model.Items.Count(x => x.State == "COMPLETED");
            }
            return model;
        }

        private static int Rank(SkillItem item)
        {
            switch (item.State)
            {
                case "IN_USE": return 0;
                case "LOADED": return 1;
                case "RECOMMENDED": return 2;
                case "COMPLETED": return 3;
                case "NOT_USED": return 3;
                case "FAILED": return 4;
                case "REJECTED": return 5;
                case "UNAVAILABLE": return 6;
                case "UNKNOWN": return 7;
                default: return 8;
            }
        }

        private static int Compare(SkillItem left, SkillItem right)
        {
            int order = Rank(left).CompareTo(Rank(right));
            if (order != 0) return order;
            order = String.Compare(left.Display, right.Display, StringComparison.OrdinalIgnoreCase);
            return order != 0 ? order : String.CompareOrdinal(left.Id, right.Id);
        }

        internal int Count(string filter)
        {
            return filter == "ALL" ? Items.Count : Items.Count(x => x.State == filter);
        }

        internal static string Detail(SkillItem item, Func<string, string, string> t)
        {
            var sb = new StringBuilder(item.Display).AppendLine();
            sb.AppendLine(t("Canonical ID", "Kanonik kimlik") + "  " + item.Id);
            sb.AppendLine(t("Legacy alias", "Eski takma ad") + "  " + (item.Legacy.Length == 0 ? t("none", "yok") : item.Legacy));
            sb.AppendLine(t("State", "Durum") + "  " + item.State);
            var seen = item.Observed;
            string level = seen == null ? t("CATALOG ONLY (no host evidence in this scope)", "YALNIZCA KATALOG (bu kapsamda host kanıtı yok)")
                : seen.WasLoaded ? t("HOST-OBSERVED LOAD", "HOST GÖZLEMİ: YÜKLENDİ")
                : t("SELECTION ONLY (router/host choice, not loaded)", "YALNIZCA SEÇİM (yönlendirici/host seçimi, yüklenmedi)");
            sb.AppendLine(t("Evidence level", "Kanıt düzeyi") + "  " + level);
            sb.AppendLine(t("Source", "Kaynak") + "  " + item.Source + "  (" + item.Scope + ")");
            sb.AppendLine(t("Revision", "Revizyon") + "  " + item.Revision);
            if (seen != null)
            {
                sb.AppendLine(t("Selection reason", "Seçim gerekçesi") + "  " + Fallback(seen.SelectedReason, t("not reported", "bildirilmedi")));
                sb.AppendLine(t("Task", "Görev") + "  " + Fallback(seen.SelectedTask.Length > 0 ? seen.SelectedTask : seen.Task, t("not reported", "bildirilmedi")));
                sb.AppendLine(t("Host", "Host") + "  " + Fallback(seen.Host, Inventory.Unknown));
                sb.AppendLine(t("Session", "Oturum") + "  " + Inventory.Short(seen.Session));
                sb.AppendLine(t("Loading evidence", "Yükleme kanıtı") + "  " + (seen.WasLoaded
                    ? Fallback(seen.LoadedMechanism, t("mechanism not reported", "mekanizma bildirilmedi")) + "  @ " + seen.LoadedAt.ToLocalTime().ToString("G")
                      + "  " + seen.LoadedEvidence
                    : t("none (a selection is never shown as loaded)", "yok (seçim asla yüklü olarak gösterilmez)")));
                if (seen.SelectedEvidence.Length > 0)
                    sb.AppendLine(t("Selection evidence", "Seçim kanıtı") + "  " + seen.SelectedEvidence);
                sb.AppendLine(t("Last activity", "Son etkinlik") + "  " + (seen.Timestamp == DateTime.MinValue
                    ? Inventory.Unknown : seen.Timestamp.ToLocalTime().ToString("G")));
                if (seen.Failure.Length > 0) sb.AppendLine(t("Failure / rejection reason", "Hata / ret gerekçesi") + "  " + seen.Failure);
            }
            else
            {
                sb.AppendLine(t("Selection reason", "Seçim gerekçesi") + "  " + Inventory.Unknown);
                sb.AppendLine(t("Last activity", "Son etkinlik") + "  " + Inventory.Unknown);
            }
            return sb.ToString();
        }

        private static string Fallback(string value, string fallback) { return value.Length == 0 ? fallback : value; }
    }

    internal sealed class SkillPanel : TableLayoutPanel
    {
        private sealed class FilterChoice
        {
            internal string Key; internal int Count; internal bool Bound;
            public override string ToString() { return Key.Replace('_', ' ') + " (" + Count + (Bound ? "+" : "") + ")"; }
        }

        private sealed class ScopeChoice
        {
            internal string Key, Text;
            public override string ToString() { return Text; }
        }

        private readonly bool compact;
        private readonly Func<string, string, string> t;
        private readonly ComboBox scope = new NexusCombo();
        private readonly ComboBox filter = new NexusCombo();
        private readonly TextBox search = new TextBox();
        private readonly Label header = new Label();
        private readonly Label empty = new Label();
        private readonly ListBox list = new ListBox();
        private readonly RichTextBox detail = new RichTextBox();
        private SkillModel model = new SkillModel();
        private bool updating;
        private string pickedId = "";
        internal event Action<SkillItem, bool> Picked;
        internal event Action ScopeChanged;
        internal ListBox List { get { return list; } }
        internal TextBox Search { get { return search; } }
        internal string Header { get { return header.Text; } }
        internal string EmptyState { get { return empty.Visible ? empty.Text : ""; } }
        internal int VisibleCount { get { return list.Items.Count; } }
        internal string ScopeKey { get { return (scope.SelectedItem as ScopeChoice ?? new ScopeChoice { Key = "session" }).Key; } }
        internal string FilterKey { get { return (filter.SelectedItem as FilterChoice ?? new FilterChoice { Key = "ALL" }).Key; } }

        internal SkillPanel(bool compact, Func<string, string, string> translate)
        {
            this.compact = compact;
            t = translate;
            Dock = DockStyle.Fill;
            ColumnCount = 1;
            RowCount = compact ? 4 : 5;
            Margin = new Padding(0);
            BackColor = Palette.Panel;
            RowStyles.Add(new RowStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.AutoSize));
            RowStyles.Add(new RowStyle(SizeType.Percent, compact ? 100 : 50));
            if (!compact) RowStyles.Add(new RowStyle(SizeType.Percent, 50));

            var tools = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, WrapContents = true, Margin = new Padding(0) };
            Setup(scope, compact ? 104 : 128, t("Skill scope", "Beceri kapsamı"));
            scope.Items.Add(new ScopeChoice { Key = "session", Text = t("Selected session", "Seçili oturum") });
            scope.Items.Add(new ScopeChoice { Key = "catalog", Text = t("Catalog (global)", "Katalog (genel)") });
            scope.Items.Add(new ScopeChoice { Key = "all", Text = t("All projects", "Tüm projeler") });
            scope.SelectedIndex = 0;
            scope.SelectedIndexChanged += (sender, args) => { if (!updating && ScopeChanged != null) ScopeChanged(); };
            tools.Controls.Add(scope);
            search.Width = UiScale.Px(compact ? 92 : 130);
            search.Margin = new Padding(UiScale.Px(3), UiScale.Px(4), UiScale.Px(6), 0);
            search.BorderStyle = BorderStyle.FixedSingle;
            search.BackColor = Palette.Obsidian;
            search.ForeColor = Palette.Text;
            search.AccessibleName = t("Search skills", "Becerilerde ara");
            search.TextChanged += (sender, args) => Fill();
            tools.Controls.Add(search);
            Setup(filter, compact ? 112 : 132, t("Skill state filter", "Beceri durum süzgeci"));
            foreach (string key in SkillModel.Filters) filter.Items.Add(new FilterChoice { Key = key });
            filter.SelectedIndex = 0;
            filter.SelectedIndexChanged += (sender, args) => { if (!updating) Fill(); };
            tools.Controls.Add(filter);
            Controls.Add(tools, 0, 0);

            header.Dock = DockStyle.Fill;
            header.AutoSize = true;
            header.MaximumSize = new Size(0, 0);
            header.Font = Palette.Small;
            header.ForeColor = Palette.Muted;
            header.Margin = new Padding(UiScale.Px(3), UiScale.Px(2), 0, UiScale.Px(2));
            header.AccessibleName = t("Skill counts", "Beceri sayıları");
            Controls.Add(header, 0, 1);
            empty.AutoSize = true;
            empty.Font = Palette.Small;
            empty.ForeColor = Palette.Amber;
            empty.Margin = new Padding(UiScale.Px(3), 0, 0, UiScale.Px(2));
            Controls.Add(empty, 0, 2);
            Resize += (sender, args) =>
            {
                int width = Math.Max(UiScale.Px(60), Width - UiScale.Px(10));
                header.MaximumSize = new Size(width, 0);
                empty.MaximumSize = new Size(width, 0);
            };

            list.Dock = DockStyle.Fill;
            list.BackColor = Palette.Panel;
            list.ForeColor = Palette.Text;
            list.BorderStyle = BorderStyle.None;
            list.IntegralHeight = false;
            list.HorizontalScrollbar = true;
            list.DrawMode = DrawMode.OwnerDrawFixed;
            list.ItemHeight = Palette.Mono.Height + UiScale.Px(4);
            list.AccessibleName = t("Skills and lifecycle", "Beceriler ve yaşam döngüsü");
            list.DrawItem += DrawRow;
            list.SelectedIndexChanged += (sender, args) => Pick(true);
            list.KeyDown += (sender, args) =>
            {
                if (args.KeyCode == Keys.Enter) { args.Handled = true; Pick(true); }
            };
            Controls.Add(list, 0, 3);
            if (!compact)
            {
                detail.ReadOnly = true;
                detail.BackColor = Palette.Obsidian;
                detail.ForeColor = Palette.Text;
                detail.Font = Palette.Body;
                detail.DetectUrls = false;
                detail.Dock = DockStyle.Fill;
                detail.BorderStyle = BorderStyle.None;
                detail.AccessibleName = t("Skill evidence and provenance", "Beceri kanıtı ve kaynağı");
                Controls.Add(detail, 0, 4);
            }
        }

        private static void Setup(ComboBox box, int width, string name)
        {
            box.DropDownStyle = ComboBoxStyle.DropDownList;
            box.FlatStyle = FlatStyle.Flat;
            box.DrawMode = DrawMode.OwnerDrawFixed;
            box.Width = UiScale.Px(width);
            box.Margin = new Padding(UiScale.Px(3), UiScale.Px(3), UiScale.Px(6), 0);
            box.AccessibleName = name;
            box.BackColor = Palette.Panel;
            box.ForeColor = Palette.Text;
            box.Font = Palette.Body;
            box.ItemHeight = Palette.Body.Height + UiScale.Px(2);
            box.DrawItem += (sender, args) =>
            {
                if (args.Index < 0 || args.Index >= box.Items.Count) return;
                bool selected = (args.State & DrawItemState.Selected) != 0;
                using (var fill = new SolidBrush(selected ? Color.FromArgb(26, 52, 72) : Palette.Panel))
                    args.Graphics.FillRectangle(fill, args.Bounds);
                TextRenderer.DrawText(args.Graphics, box.Items[args.Index].ToString(), Palette.Body, args.Bounds,
                    Palette.Text, TextFormatFlags.EndEllipsis | TextFormatFlags.VerticalCenter | TextFormatFlags.NoPrefix);
            };
        }

        private void DrawRow(object sender, DrawItemEventArgs args)
        {
            if (args.Index < 0 || args.Index >= list.Items.Count) return;
            var item = list.Items[args.Index] as SkillItem;
            using (var fill = new SolidBrush((args.State & DrawItemState.Selected) != 0 ? Color.FromArgb(28, 53, 70) : Palette.Panel))
                args.Graphics.FillRectangle(fill, args.Bounds);
            var bounds = new Rectangle(args.Bounds.Left + UiScale.Px(4), args.Bounds.Top, args.Bounds.Width - UiScale.Px(6), args.Bounds.Height);
            var flags = TextFormatFlags.VerticalCenter | TextFormatFlags.EndEllipsis | TextFormatFlags.NoPrefix;
            if (item == null)
            {
                TextRenderer.DrawText(args.Graphics, list.Items[args.Index].ToString(), Palette.Mono, bounds, Palette.Muted, flags);
            }
            else
            {
                int badge = TextRenderer.MeasureText(args.Graphics, "UNAVAILABLE  ", Palette.Mono, Size.Empty, TextFormatFlags.NoPadding).Width;
                TextRenderer.DrawText(args.Graphics, item.State.Replace('_', ' '), Palette.Mono,
                    new Rectangle(bounds.Left, bounds.Top, badge, bounds.Height), Palette.Status(item.State), flags);
                TextRenderer.DrawText(args.Graphics, item.Display + (item.Source != Inventory.Unknown ? "  ·  " + item.Source : ""),
                    Palette.Mono, new Rectangle(bounds.Left + badge, bounds.Top, Math.Max(0, bounds.Width - badge), bounds.Height),
                    item.Pinned ? Palette.Text : Palette.Muted, flags);
            }
            args.DrawFocusRectangle();
        }

        internal void Update(SkillModel next)
        {
            model = next;
            updating = true;
            int index = Math.Max(0, filter.SelectedIndex);
            filter.BeginUpdate();
            for (int n = 0; n < filter.Items.Count; n++)
            {
                var choice = (FilterChoice)filter.Items[n];
                choice.Count = model.Count(choice.Key);
                choice.Bound = model.Truncated && choice.Key != "ALL" && choice.Key != "DISCOVERED";
                filter.Items[n] = choice;
            }
            filter.SelectedIndex = index;
            filter.EndUpdate();
            updating = false;
            Fill();
        }

        private void Fill()
        {
            if (updating) return;
            string key = FilterKey;
            string query = search.Text.Trim();
            var shown = model.Items.Where(x => (key == "ALL" || x.State == key) && (query.Length == 0
                || (x.Display + " " + x.Id + " " + x.Legacy + " " + x.Source).IndexOf(query, StringComparison.OrdinalIgnoreCase) >= 0)).ToList();
            string previous = pickedId;
            updating = true;
            int top = list.TopIndex;
            list.BeginUpdate();
            list.Items.Clear();
            foreach (var item in shown) list.Items.Add(item);
            if (shown.Count == 0) list.Items.Add(t("No skills match this filter", "Bu süzgece uyan beceri yok"));
            int selected = shown.FindIndex(x => x.Id == previous);
            if (selected >= 0) list.SelectedIndex = selected;
            if (top > 0 && top < list.Items.Count) list.TopIndex = top;
            list.EndUpdate();
            updating = false;

            string counts;
            if (model.Mode == "catalog")
                counts = model.Label + " · " + (model.CatalogKnown ? Inventory.Number(model.Catalog) : Inventory.Unknown) + " "
                    + t("skills · lifecycle needs a session scope", "beceri · yaşam döngüsü için oturum kapsamı gerekir");
            else
            {
                string bound = model.Truncated ? "+" : "";
                counts = model.Label + " · " + t("catalog", "katalog") + " " + (model.CatalogKnown ? Inventory.Number(model.Catalog) : Inventory.Unknown);
                counts += model.SessionEvidence
                    ? " · " + t("selected", "seçili") + " " + model.Selected + bound + " · " + t("loaded", "yüklü") + " " + model.Loaded + bound
                      + " · " + t("in use", "kullanımda") + " " + model.InUse + bound + " · " + t("completed", "tamamlanan") + " " + model.Completed + bound
                    : " · " + t("selected / loaded / used", "seçili / yüklü / kullanılan") + " " + Inventory.Unknown;
            }
            header.Text = counts + "\n" + t("showing", "gösterilen") + " " + shown.Count + " / " + model.Count("ALL")
                + " (" + key.Replace('_', ' ') + (query.Length > 0 ? ", \"" + query + "\"" : "") + ")";
            bool observedAny = model.Items.Any(x => x.Observed != null);
            empty.Visible = model.Mode != "catalog" && !observedAny;
            empty.Text = !empty.Visible ? "" : model.SessionEvidence
                ? t("No skill has been selected or loaded in this scope yet. The catalog is listed below.",
                    "Bu kapsamda henüz seçilen veya yüklenen beceri yok. Katalog aşağıda listelenir.")
                : t("No session evidence in this scope (select a live session). The catalog is listed below.",
                    "Bu kapsamda oturum kanıtı yok (canlı bir oturum seçin). Katalog aşağıda listelenir.");
            if (!compact)
            {
                string text = selected >= 0 ? SkillModel.Detail(shown[selected], t)
                    : t("Select a skill to see its evidence, selection reason and provenance.",
                        "Kanıtını, seçim gerekçesini ve kaynağını görmek için bir beceri seçin.");
                if (detail.Text != text.Replace("\r\n", "\n")) detail.Text = text;
            }
        }

        private void Pick(bool user)
        {
            if (updating) return;
            var item = list.SelectedItem as SkillItem;
            if (item == null) return;
            pickedId = item.Id;
            if (!compact) detail.Text = SkillModel.Detail(item, t);
            if (Picked != null) Picked(item, compact);
        }

        internal void ShowDetail(SkillItem item)
        {
            if (!compact) detail.Text = SkillModel.Detail(item, t);
        }

        internal string DetailText { get { return compact ? "" : detail.Text; } }

        internal void SelectItem(string id)
        {
            for (int n = 0; n < list.Items.Count; n++)
            {
                var item = list.Items[n] as SkillItem;
                if (item != null && item.Id == id) { list.SelectedIndex = n; return; }
            }
        }
    }

    // Structural, redaction-safe summaries of the workspace ledgers carried by the observer snapshot.
    internal static class LedgerView
    {
        private static readonly CultureInfo Invariant = CultureInfo.InvariantCulture;

        private static Dictionary<string, object> Obj(Dictionary<string, object> map, string key)
        {
            return Wire.Get(map, key) as Dictionary<string, object>;
        }

        private static string Num(Dictionary<string, object> map, string key)
        {
            return map == null ? Inventory.Unknown : Inventory.Number(Wire.Count(map, key));
        }

        private static IEnumerable<KeyValuePair<string, Dictionary<string, object>>> InScope(Snapshot snapshot, SessionInfo selected)
        {
            return snapshot.Ledgers.Where(x => selected == null || x.Key == selected.Project);
        }

        private static string Label(Snapshot snapshot, string id)
        {
            string label;
            return snapshot.Projects.TryGetValue(id, out label) && label.Length > 0 ? label : Inventory.Short(id);
        }

        private static string Age(DateTime when)
        {
            if (when == DateTime.MinValue) return Inventory.Unknown;
            var span = DateTime.UtcNow - when;
            return span.TotalMinutes < 1 ? "<1 min ago" : span.TotalHours < 1 ? ((int)span.TotalMinutes) + " min ago"
                : span.TotalDays < 1 ? ((int)span.TotalHours) + " h ago" : ((int)span.TotalDays) + " d ago";
        }

        internal static string Brain(Snapshot snapshot, SessionInfo selected, Func<string, string, string> t)
        {
            var sb = new StringBuilder();
            sb.AppendLine(selected == null ? t("Scope: all registered projects", "Kapsam: tüm kayıtlı projeler")
                : t("Scope: selected project", "Kapsam: seçili proje"));
            if (snapshot == Snapshot.Empty) return sb.AppendLine(Inventory.Unknown + "  (" + t("no observer connection", "gözlemci bağlantısı yok") + ")").ToString();
            int shown = 0;
            foreach (var pair in InScope(snapshot, selected).Take(8))
            {
                shown++;
                var ledger = pair.Value;
                var objectives = Obj(ledger, "objectives");
                sb.AppendLine().AppendLine(Label(snapshot, pair.Key));
                if (objectives == null) sb.AppendLine("  " + t("Objective", "Hedef") + "  " + Inventory.Unknown + " (" + t("no work ledger reported", "iş defteri bildirilmedi") + ")");
                else
                {
                    sb.AppendLine("  " + t("Objectives", "Hedefler") + "  " + t("open", "açık") + " " + Num(objectives, "open")
                        + " · " + t("in progress", "sürüyor") + " " + Num(objectives, "inProgress") + " · " + t("blocked", "engelli")
                        + " " + Num(objectives, "blocked") + " · " + t("completed", "tamamlanan") + " " + Num(objectives, "completed"));
                    var current = Obj(objectives, "current");
                    if (current != null)
                        sb.AppendLine("  " + t("Current", "Güncel") + "  " + Num(current, "done") + "/" + Num(current, "items")
                            + " " + t("items done", "öğe tamam") + " · " + Wire.String(current, "workState"));
                    var gate = Obj(current, "gate");
                    if (gate != null)
                    {
                        sb.AppendLine("  " + t("Completion gate", "Tamamlama kapısı") + "  " + t("rounds without progress", "ilerlemesiz tur") + " "
                            + Num(gate, "stalls") + " · " + t("tests", "test") + " " + Wire.String(gate, "tests")
                            + (Wire.Bool(gate, "ended") ? " · " + t("chain ended", "zincir bitti") : ""));
                        string specialist = Wire.String(gate, "specialist");
                        if (specialist.Length > 0)
                            sb.AppendLine("  " + t("CEO", "CEO") + "  " + specialist + " (" + Wire.String(gate, "reason") + ") · "
                                + (Wire.String(gate, "delegation") == "ran" ? t("started by the host", "host başlattı") : t("requested, not seen started", "istendi, başladığı görülmedi")));
                    }
                    string blocker = Wire.String(current, "blocker");
                    if (blocker.Length > 0) sb.AppendLine("  " + t("Blocker", "Engel") + "  " + blocker);
                    sb.AppendLine("  " + t("Ledger integrity", "Defter bütünlüğü") + "  " + Wire.String(objectives, "integrity")
                        + " (" + t("not checked by NEXUS", "NEXUS denetlemez") + ")");
                }
                string hub = Wire.String(ledger, "hub");
                sb.AppendLine("  " + t("Hub", "Hub") + "  " + (hub.Length == 0 ? Inventory.Unknown : hub));
                string strict = Wire.String(ledger, "strict");
                sb.AppendLine("  " + t("Strict mode (declared)", "Katı mod (bildirilen)") + "  " + (strict.Length == 0 ? Inventory.Unknown : strict));
                var review = Obj(ledger, "review");
                sb.AppendLine("  " + t("Review records", "İnceleme kayıtları") + "  " + (review == null ? Inventory.Unknown
                    : Num(review, "total") + "  " + String.Join(" ", Wire.Map(Wire.Get(review, "states"))
                        .Select(x => x.Key + ":" + Inventory.Number(Wire.Number(x.Value))))));
                Observation graph;
                sb.AppendLine("  " + t("Graph", "Graf") + "  " + (snapshot.Graphify.TryGetValue(pair.Key, out graph)
                    ? t("build observed", "yapı gözlendi") + " " + Age(graph.Timestamp) : Inventory.Unknown));
                var recovery = Obj(ledger, "recovery");
                sb.AppendLine("  " + t("Recovery", "Kurtarma") + "  " + t("baselines", "temel") + " " + Num(recovery, "baselines")
                    + " · " + t("latest", "son") + " " + (recovery == null || Wire.String(recovery, "latest").Length == 0 ? Inventory.Unknown
                        : Wire.String(recovery, "latest")) + " · " + t("attempts", "deneme") + " " + Num(recovery, "attempts"));
            }
            if (shown == 0) sb.AppendLine().AppendLine(Inventory.Unknown);
            return sb.ToString();
        }

        private static void Records(StringBuilder sb, Dictionary<string, object> record, Func<string, string, string> t)
        {
            if (record == null) { sb.AppendLine("  " + Inventory.Unknown + " (" + t("no records reported", "kayıt bildirilmedi") + ")"); return; }
            sb.AppendLine("  " + t("recorded", "kayıtlı") + " " + Num(record, "total") + "  "
                + String.Join(" ", Wire.Map(Wire.Get(record, "verdicts")).Select(x => x.Key + ":" + Inventory.Number(Wire.Number(x.Value)))));
            var latest = Obj(record, "latest");
            if (latest != null)
                sb.AppendLine("  " + t("latest", "son") + "  " + Wire.String(latest, "suite") + " " + Wire.String(latest, "verdict")
                    + " " + Age(Wire.Time(latest, "ts")));
        }

        internal static string Gates(Snapshot snapshot, SessionInfo selected, List<CardData> cards, Func<string, string, string> t)
        {
            var sb = new StringBuilder();
            var gate = cards.FirstOrDefault(x => x.Key == "gates");
            sb.AppendLine(t("Host-reported receipts (PASS only if the digest matches an on-disk artifact)", "Host bildirimli makbuzlar (PASS yalnızca özet diskteki artifactle eşleşirse)") + " ("
                + Inventory.Scope(snapshot, selected).Label + ")");
            if (gate != null) foreach (var line in gate.Lines) sb.AppendLine("  " + line.Label + "  " + line.Value);
            var scope = Inventory.Scope(snapshot, selected);
            long unverified = scope.Sessions.Sum(x => Wire.Count(Wire.Map(Wire.Get(x.Stats, "gates")), "UNVERIFIED") ?? 0);
            if (scope.Available) sb.AppendLine("  " + t("UNVERIFIED (no artifact digest; not a pass)", "UNVERIFIED (artifact özeti yok; geçiş değil)") + "  " + unverified);
            sb.AppendLine().AppendLine(t("Recorded gate artifacts (NEXUS does not re-verify)", "Kaydedilen kapı artifactleri (NEXUS yeniden doğrulamaz)"));
            if (snapshot == Snapshot.Empty) sb.AppendLine("  " + Inventory.Unknown);
            foreach (var pair in InScope(snapshot, selected).Take(6))
            {
                sb.AppendLine(Label(snapshot, pair.Key));
                Records(sb, Obj(pair.Value, "gates"), t);
            }
            if (snapshot.HomeGates != null)
            {
                sb.AppendLine("EOS home");
                Records(sb, snapshot.HomeGates, t);
            }
            return sb.ToString();
        }

        internal static string Promotion(Snapshot snapshot, SessionInfo selected, Func<string, string, string> t)
        {
            var sb = new StringBuilder();
            if (snapshot == Snapshot.Empty) return sb.AppendLine(Inventory.Unknown).ToString();
            var scope = Inventory.Scope(snapshot, selected);
            sb.AppendLine(t("Host-reported events", "Host tarafından bildirilen olaylar") + " (" + scope.Label + ")");
            sb.AppendLine("  " + t("promotions", "terfiler") + "  " + (scope.Available ? Inventory.Number(scope.Sessions.Sum(x => Wire.Count(x.Stats, "promotions") ?? 0)) : Inventory.Unknown));
            sb.AppendLine("  " + t("rollbacks", "geri almalar") + "  " + (scope.Available ? Inventory.Number(scope.Sessions.Sum(x => Wire.Count(x.Stats, "rollbacks") ?? 0)) : Inventory.Unknown));
            sb.AppendLine().AppendLine(t("Recorded promotions and recovery points", "Kaydedilen terfiler ve kurtarma noktaları"));
            foreach (var pair in InScope(snapshot, selected).Take(6))
            {
                sb.AppendLine(Label(snapshot, pair.Key));
                Records(sb, Obj(pair.Value, "promotions"), t);
                var recovery = Obj(pair.Value, "recovery");
                sb.AppendLine("  " + t("recovery baselines", "kurtarma temelleri") + "  " + Num(recovery, "baselines") + " · "
                    + (recovery == null || Wire.String(recovery, "latest").Length == 0 ? Inventory.Unknown : Wire.String(recovery, "latest")));
            }
            return sb.ToString();
        }
    }

    // Samples this process only, on a fixed interval, without polling anything else.
    internal sealed class RuntimeSampler
    {
        private readonly Process self = Process.GetCurrentProcess();
        private readonly Stopwatch clock = Stopwatch.StartNew();
        private double lastWall, lastCpu;
        private long lastFrames;
        internal double CpuOfMachine = -1, CpuOfCore = -1, Fps = -1, Interval;
        internal long WorkingSet = -1;
        internal double ObserverCpu = -1;
        internal long ObserverWorkingSet = -1;
        private double lastObserverCpu = -1;

        internal bool Due(bool lowResource)
        {
            return clock.Elapsed.TotalSeconds - lastWall >= (lowResource ? 4.0 : 2.0);
        }

        internal void Sample(long frames, KeyValuePair<double, long> observer)
        {
            double now = clock.Elapsed.TotalSeconds;
            self.Refresh();
            double cpu = self.TotalProcessorTime.TotalSeconds;
            double wall = now - lastWall;
            if (lastWall > 0 && wall > 0.2)
            {
                CpuOfCore = (cpu - lastCpu) * 100 / wall;
                CpuOfMachine = CpuOfCore / Environment.ProcessorCount;
                Fps = (frames - lastFrames) / wall;
                Interval = wall;
                if (observer.Value > 0 && lastObserverCpu >= 0)
                    ObserverCpu = Math.Max(0, observer.Key - lastObserverCpu) * 100 / wall / Environment.ProcessorCount;
            }
            lastWall = now;
            lastCpu = cpu;
            lastFrames = frames;
            lastObserverCpu = observer.Value > 0 ? observer.Key : -1;
            WorkingSet = ProcessMemory.WorkingSet(self);
            ObserverWorkingSet = observer.Value > 0 ? observer.Value : -1;
        }

        internal string Text(bool animating, string latency, Func<string, string, string> t)
        {
            string cpu = CpuOfMachine < 0 ? Inventory.Unknown : CpuOfMachine.ToString("0.0", CultureInfo.InvariantCulture) + "% "
                + t("of machine", "makine") + " (" + CpuOfCore.ToString("0.0", CultureInfo.InvariantCulture) + "% " + t("of one core", "tek çekirdek") + ")";
            string ram = WorkingSet < 0 ? Inventory.Unknown : (WorkingSet / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MiB " + t("working set", "çalışma kümesi");
            string fps = Fps < 0 ? Inventory.Unknown : Fps.ToString("0", CultureInfo.InvariantCulture) + " fps ("
                + (animating ? t("animating", "animasyonlu") : t("static scene, no animation", "durağan sahne, animasyon yok")) + ")";
            string observer = ObserverWorkingSet < 0 ? Inventory.Unknown : (ObserverCpu < 0 ? "CPU " + Inventory.Unknown
                : "CPU " + ObserverCpu.ToString("0.0", CultureInfo.InvariantCulture) + "%") + ", "
                + (ObserverWorkingSet / 1048576.0).ToString("0.0", CultureInfo.InvariantCulture) + " MiB";
            return "MEASURED  NEXUS process, " + t("sampled every", "örnekleme") + " "
                + (Interval <= 0 ? Inventory.Unknown : Interval.ToString("0.0", CultureInfo.InvariantCulture) + " s")
                + "  ·  CPU " + cpu + "  ·  RAM " + ram + "  ·  " + t("render", "çizim") + " " + fps
                + "  ·  " + t("observer child (separate process)", "gözlemci alt süreci (ayrı süreç)") + " " + observer
                + "  ·  " + t("EOS activation latency", "EOS etkinleştirme gecikmesi") + " " + latency;
        }
    }
}
