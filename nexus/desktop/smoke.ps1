param(
    [Parameter(Mandatory = $true)][string] $PythonPath,
    [Parameter(Mandatory = $true)][string] $OutputDirectory,
    [ValidateRange(6, 120)][int] $Seconds = 10
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..')).Path
$runRoot = Join-Path $OutputDirectory ([Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $runRoot | Out-Null
$runRoot = (Resolve-Path -LiteralPath $runRoot).Path
$program = ( & (Join-Path $PSScriptRoot 'build.ps1') -OutputPath (Join-Path $runRoot 'EOS.Nexus.exe') ).FullName
$python = (Resolve-Path -LiteralPath $PythonPath).Path
$observer = Join-Path $repo 'nexus\observer.py'
$engine = Join-Path $repo 'engine'

function Quote-Argument([string] $Value) {
    if ($Value.Contains('"') -or $Value.EndsWith('\')) {
        throw "Test argument cannot contain quotes or end in a trailing backslash."
    }
    return ('"' + $Value + '"')
}

# A private instance namespace keeps the smoke from forwarding to a NEXUS window the user already has open.
$instanceId = 'smoke' + [Guid]::NewGuid().ToString('N').Substring(0, 12)

function New-Nexus([string[]] $Arguments) {
    Start-Process -FilePath $program -ArgumentList (($Arguments + @('--instance', $instanceId)) | ForEach-Object { Quote-Argument $_ }) `
        -PassThru -WindowStyle Normal
}

function Close-Smoke($Process) {
    if (-not $Process.WaitForExit(($Seconds + 11) * 1000)) {
        $null = $Process.CloseMainWindow()
        throw "NEXUS smoke window did not exit after $Seconds seconds."
    }
    if ($Process.ExitCode -ne 0) { throw "NEXUS exit code $($Process.ExitCode)." }
}

function Read-Measurement([string] $FilePath) {
    Get-Content -LiteralPath $FilePath -Raw | ConvertFrom-Json
}

function Get-ShortHash([string] $Value) {
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $bytes = $algorithm.ComputeHash([Text.Encoding]::UTF8.GetBytes($Value))
        return [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant().Substring(0, 24)
    }
    finally { $algorithm.Dispose() }
}

function Write-HostEvent([string] $LogPath, [hashtable] $Fields) {
    $Fields.schema = 1
    $Fields.ts = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ss.fffZ')
    if (-not $Fields.host) { $Fields.host = 'opencode' }
    $line = $Fields | ConvertTo-Json -Compress
    [IO.File]::AppendAllText($LogPath, "$line`n", [Text.UTF8Encoding]::new($false))
}

$emptyHome = Join-Path $runRoot 'empty'
New-Item -ItemType Directory -Path $emptyHome | Out-Null
$idle = Join-Path $runRoot 'idle.json'
$config = @('--python', $python, '--observer', $observer, '--engine', $engine)
$benchmark = @('--smoke-seconds', "$Seconds")

$blocked = New-Nexus ($config + @('--eos-home', $emptyHome, '--auto', '--session', 'idle-opt-out', '--host', 'opencode') +
    @('--smoke-seconds', '2', '--perf-output', (Join-Path $runRoot 'unexpected.json')))
Close-Smoke $blocked
if (Test-Path -LiteralPath (Join-Path $runRoot 'unexpected.json')) { throw 'Auto-open default opt-out failed.' }

$idleRun = New-Nexus ($config + @('--eos-home', $emptyHome, '--perf-output', $idle) + $benchmark)
Close-Smoke $idleRun
$idleMeasurement = Read-Measurement $idle
if ($idleMeasurement.mode -ne 'DISCONNECTED' -or $idleMeasurement.animatedFrames -ne 0) {
    throw 'Disconnected desktop rendered a live animation.'
}

# With no session in scope, session-scoped values are unreported, not zero. Catalog and stream values are real.
foreach ($card in $idleMeasurement.cards) {
    foreach ($line in $card.lines) {
        $parts = $line -split '\|', 3
        if (($parts[0] -eq 'SES' -or $parts[0] -eq 'ALL') -and $parts[2] -ne 'UNKNOWN') {
            throw "Card $($card.key) shows '$($parts[2])' for a session-scoped value with no session ($line)."
        }
    }
}

$demoFile = Join-Path $runRoot 'demo.json'
$demo = New-Nexus ($config + @('--eos-home', $emptyHome, '--demo', '--perf-output', $demoFile,
    '--screenshot', (Join-Path $runRoot 'demo.png')) + $benchmark)
Close-Smoke $demo
$demoMeasurement = Read-Measurement $demoFile
if ($demoMeasurement.mode -ne 'DEMO' -or $demoMeasurement.animatedFrames -le 0) {
    throw 'Simulation must show its own mode and animate observed fake events only there.'
}

$homePath = Join-Path $runRoot 'test-eos'
$preferences = Join-Path $homePath 'nexus\preferences.json'
New-Item -ItemType Directory -Path (Split-Path $preferences -Parent) -Force | Out-Null
[IO.File]::WriteAllText($preferences, '{"autoOpen":true,"closeToTray":false,"retentionDays":1}')
$workspace = Join-Path $runRoot 'one'
$workspaceTwo = Join-Path $runRoot 'two'
New-Item -ItemType Directory -Path $workspace, $workspaceTwo | Out-Null
$workspaceRegistry = [ordered] @{ workspaces = @( @{ path = $workspaceTwo; name = 'Second project' } ) }
[IO.File]::WriteAllText((Join-Path $homePath 'workspaces.json'), ($workspaceRegistry | ConvertTo-Json -Depth 4))
$projectId = Get-ShortHash ($workspace.Replace('\', '/').ToLowerInvariant())
$otherId = Get-ShortHash ($workspaceTwo.Replace('\', '/').ToLowerInvariant())
$sessionName = 'desktop-smoke-opencode'
$targetLog = Join-Path $homePath "evidence\nexus\$projectId\$sessionName.jsonl"
$otherLog = Join-Path $homePath "evidence\nexus\$otherId\unrelated-claude.jsonl"
New-Item -ItemType Directory -Path (Split-Path $targetLog -Parent), (Split-Path $otherLog -Parent) -Force | Out-Null
Write-HostEvent $targetLog @{ kind = 'session.started' }
Write-HostEvent $targetLog @{ kind = 'agent.started'; agent = 'reviewer'; correlation = 'review-a' }
Write-HostEvent $targetLog @{ kind = 'skill.selected'; skill = 'code-quality' }
Write-HostEvent $targetLog @{ kind = 'security.denied'; severity = 'HIGH'; reason = 'omitted' }
Write-HostEvent $otherLog @{ kind = 'session.started'; host = 'claude' }
Write-HostEvent $otherLog @{ kind = 'tool.started'; host = 'claude'; tool = 'read' }

$autoFlags = @('--workspace', $workspace, '--auto', '--session', $sessionName, '--host', 'opencode')
$file = Join-Path $runRoot 'transport.json'
$transport = New-Nexus ($config + @('--eos-home', $homePath, '--perf-output', $file) + $benchmark + $autoFlags)
Start-Sleep -Milliseconds 2000
$duplicate = New-Nexus ($config + @('--eos-home', $homePath, '--smoke-seconds', '2') + $autoFlags)
Close-Smoke $duplicate
if ($transport.HasExited) { throw 'Duplicate launch stopped the first instance.' }
Write-HostEvent $targetLog @{ kind = 'agent.completed'; agent = 'reviewer'; correlation = 'review-a' }
Close-Smoke $transport
$transportMeasurement = Read-Measurement $file
$projectedSession = Get-ShortHash ($projectId + "`0opencode`0" + $sessionName)
if ($transportMeasurement.mode -ne 'LIVE' -or $transportMeasurement.observedSessions -ne 2 -or
    $transportMeasurement.selectedSession -ne $projectedSession -or $transportMeasurement.selectedEvents -ne 5 -or
    $transportMeasurement.securityDenials -ne 1 -or $transportMeasurement.animatedFrames -le 0 -or
    $transportMeasurement.activeNodesAtExit -ne 0) {
    throw "Observer handshake, isolation, denial projection, or lifecycle rendering failed. Inspect $file."
}
$once = Join-Path $runRoot 'unexpected-duplicate.json'
$again = New-Nexus ($config + @('--eos-home', $homePath, '--smoke-seconds', '2', '--perf-output', $once) + $autoFlags)
Close-Smoke $again
if (Test-Path -LiteralPath $once) { throw 'Once-per-session preference did not persist across exit.' }
function Get-CardValue($Measurement, [string] $Key, [string] $Label) {
    $card = @($Measurement.cards | Where-Object { $_.key -eq $Key })[0]
    if (-not $card) { throw "Card '$Key' missing from the native window." }
    $line = @($card.lines | Where-Object { ($_ -split '\|')[1] -eq $Label })[0]
    if (-not $line) { throw "Card '$Key' has no '$Label' line." }
    return ($line -split '\|', 3)[2]
}

function Assert-Card($Measurement, [string] $Key, [string] $Label, [string] $Expected) {
    $actual = Get-CardValue $Measurement $Key $Label
    if ($actual -ne $Expected) { throw "Card $Key / $Label expected '$Expected' but was '$actual'." }
}

# A second, independent scenario: Mission Control inventory, Skill Intelligence and ledger panels.
$invHome = Join-Path $runRoot 'inventory-eos'
$invWorkspace = Join-Path $runRoot 'inventory-project'
New-Item -ItemType Directory -Path (Join-Path $invHome 'nexus') -Force | Out-Null
New-Item -ItemType Directory -Path $invWorkspace | Out-Null
[IO.File]::WriteAllText((Join-Path $invHome 'nexus\preferences.json'), '{"autoOpen":true,"closeToTray":false,"retentionDays":0}')
$invId = Get-ShortHash ($invWorkspace.Replace('\', '/').ToLowerInvariant())
$invSession = 'inventory-smoke'
$invLog = Join-Path $invHome "evidence\nexus\$invId\$invSession.jsonl"
New-Item -ItemType Directory -Path (Split-Path $invLog -Parent) -Force | Out-Null
$policyPath = Join-Path $engine 'skills\fable-5-1\core\activation-discipline.md'
$policyText = ([IO.File]::ReadAllText($policyPath, [Text.Encoding]::UTF8)).Replace("`r`n", "`n").Trim()
$revision = [regex]::Match($policyText, '^<!-- eos-discipline revision=(\d+) -->').Groups[1].Value
$policyBody = $policyText.Substring($policyText.IndexOf("`n") + 1).Trim()
$sha = [Security.Cryptography.SHA256]::Create()
$policyHash = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($policyBody))).Replace('-', '').ToLowerInvariant()
$sha.Dispose()
$gateDir = Join-Path $invWorkspace '.agents\evidence\gates\p1'
New-Item -ItemType Directory -Path $gateDir -Force | Out-Null
$gateFile = Join-Path $gateDir 'gate-unit-1.json'
[IO.File]::WriteAllText($gateFile, '{"kind":"quality_gate","verdict":"PASS","suite":"unit","created_at":"2026-11-28T04:00:00Z"}')
$artifact = (Get-FileHash -LiteralPath $gateFile -Algorithm SHA256).Hash.ToLowerInvariant()
$hostEvents = @(
    @{ kind = 'session.started' },
    @{ kind = 'query.routed'; duration_seconds = 0.42 },
    @{ kind = 'discipline.injected'; version = "revision-$revision"; content_sha256 = $policyHash; mechanism = 'opencode-system-context'; model = 'test-model' },
    @{ kind = 'model.reported'; model = 'test-model'; provider = 'test-provider' },
    @{ kind = 'skill.selected'; skill = 'code-quality'; reason = 'routing-map'; task = 'smoke-task' },
    @{ kind = 'skill.selected'; skill = 'fable-5-1'; reason = 'shared-methodology' },
    @{ kind = 'skill.loaded'; skill = 'fable-5-1'; mechanism = 'native-skill-tool' },
    @{ kind = 'skill.rejected'; skill = 'ai-inventor'; reason = 'not-applicable' },
    @{ kind = 'agent.selected'; agent = 'architect' },
    @{ kind = 'agent.started'; agent = 'reviewer' },
    @{ kind = 'agent.started'; agent = 'implementer' },
    @{ kind = 'agent.completed'; agent = 'implementer' },
    @{ kind = 'agent.failed'; agent = 'verifier'; reason = 'tool-error' },
    @{ kind = 'tool.completed'; tool = 'read' },
    @{ kind = 'tool.failed'; tool = 'write' },
    @{ kind = 'mcp.reported'; server = 'graph'; tool = 'query'; connection_status = 'connected' },
    @{ kind = 'security.allowed' },
    @{ kind = 'security.asked' },
    @{ kind = 'security.denied'; severity = 'HIGH' },
    @{ kind = 'gate.started'; correlation = 'gate-running' },
    @{ kind = 'gate.verified'; verdict = 'PASS'; artifact_sha256 = $artifact; correlation = 'gate-passed' },
    @{ kind = 'gate.verified'; verdict = 'PASS'; artifact_sha256 = ('e' * 64); correlation = 'gate-forged' }
)
foreach ($item in $hostEvents) { Write-HostEvent $invLog $item }
$workDir = Join-Path $invWorkspace '.agents\evidence\work\p1'
New-Item -ItemType Directory -Path $workDir -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $workDir 'objective.json'), '{"kind":"objective","status":"open","task":"PRIVATE-PROMPT-TEXT","items":[{"text":"private one","done":true},{"text":"private two","done":false}]}')
[IO.File]::WriteAllText((Join-Path $workDir 'state.json'), '{"status":"blocked"}')
New-Item -ItemType Directory -Path (Join-Path $invWorkspace '.agents\backups\baseline_2026-11-01') -Force | Out-Null

$invFlags = @('--workspace', $invWorkspace, '--auto', '--session', $invSession, '--host', 'opencode', '--eos-home', $invHome)
$inventory = Join-Path $runRoot 'inventory.json'
$inventoryRun = New-Nexus ($config + $invFlags + @('--perf-output', $inventory, '--size', '1900x1040',
    '--screenshot', (Join-Path $runRoot 'mission-control-100.png'),
    '--screenshot-bottom', (Join-Path $runRoot 'mission-control-100-bottom.png')) + $benchmark)
Close-Smoke $inventoryRun
$m = Read-Measurement $inventory
if ($m.cardsFocusable -ne 8) { throw 'Inventory cards are not all keyboard focusable with accessible names.' }
if ($m.cardClippedLines -ne 0) { throw "Inventory cards clip $($m.cardClippedLines) text items at 100% scale." }
if ($m.mode -ne 'LIVE' -or $m.cardCount -ne 8) { throw "Inventory scenario is not live with eight cards. Inspect $inventory." }
$expected = @(
    @('skills', 'selected', '2'), @('skills', 'loaded (host)', '1'), @('skills', 'used (host)', '0'), @('skills', 'completed', '0'),
    @('agents', 'selected', '1'), @('agents', 'started/running', '1'), @('agents', 'completed', '1'), @('agents', 'failed / denied', '1 / 0'),
    @('tools', 'servers connected', '1'), @('tools', 'tools observed', '3'), @('tools', 'real calls', '2'), @('tools', 'failed calls', '1'),
    @('projects', 'total', '1'), @('projects', 'active (live session)', '1'), @('projects', 'pending (no session)', '0'),
    @('hosts', 'total observed', '1'), @('hosts', 'active', '1'), @('hosts', 'hosts', 'opencode 1'), @('hosts', 'models', 'test-model 1'),
    @('objectives', 'open', '1'), @('objectives', 'in progress', '1'), @('objectives', 'blocked', '1'), @('objectives', 'completed', '0'),
    @('gates', 'PASS', '1'), @('gates', 'FAIL', '0'), @('gates', 'BLOCKED', '0'), @('gates', 'RUNNING', '1'), @('gates', 'UNVERIFIED', '1'),
    @('events', 'security decisions', '3'), @('events', 'allow/ask/deny', '1/1/1')
)
foreach ($row in $expected) { Assert-Card $m $row[0] $row[1] $row[2] }
foreach ($key in 'skills', 'agents') {
    $catalogTotal = Get-CardValue $m $key ($(if ($key -eq 'skills') { 'catalog ws / global / unique' } else { 'registered' }))
    if ($catalogTotal -eq 'UNKNOWN' -or [int](($catalogTotal -split ' / ')[0] -replace ',', '') + [int](($catalogTotal -split ' / ')[-1] -replace ',', '') -lt 1) { throw "Registry catalog for $key was not read." }
}
$liveHist = (Get-CardValue $m 'events' 'live / hist') -split ' / '
if (([int]($liveHist[0] -replace ',', '') + [int]($liveHist[1] -replace ',', '')) -lt $hostEvents.Count) { throw 'Event counters lag the receipts written.' }
if ([int]($liveHist[1] -replace ',', '') -lt 1) { throw 'Receipts already on disk at attach were not labelled historical.' }
if ($m.gates -notmatch 'UNVERIFIED') { throw 'Gate panel does not separate unverified PASS claims.' }
if ($m.skillRows -lt 1 -or $m.skillHeader -notmatch 'selected 2' -or $m.skillHeader -notmatch 'loaded 1' -or $m.skillHeader -notmatch 'showing') {
    throw "Skill Intelligence header is inconsistent: $($m.skillHeader)"
}
if ($m.skillTop[0] -notmatch '^LOADED\s+EOS Unified Engineering Discipline' -or $m.skillTop[1] -notmatch '^SELECTED\s+code-quality') {
    throw "Loaded and selected skills are not pinned on top: $($m.skillTop -join ' / ')"
}
if ($m.skillProbe.searchRows -ne 1) { throw 'Skill search did not narrow the list.' }
if ($m.skillEmpty -ne '') { throw 'Skill empty state shown despite pinned skills.' }
if ($m.discipline -notmatch '(?m)^VERIFIED
?$') { throw 'Discipline digest from the host did not verify against the installed policy.' }
if ($m.discipline -notmatch '#fable-52' -or $m.discipline -notmatch '#gpt-62-astra') { throw 'Core discipline sources are missing.' }
if ($m.coreStatus -ne 'COORDINATING') { throw "Core status should follow a started agent, was $($m.coreStatus)." }
if (@($m.agents | Where-Object { $_ -match 'reviewer\s+·\s+STARTED' }).Count -ne 1 -or
    @($m.agents | Where-Object { $_ -match 'verifier\s+·\s+FAILED' }).Count -ne 1 -or
    @($m.agents | Where-Object { $_ -match 'architect\s+·\s+SELECTED' }).Count -ne 1) {
    throw "Agent lifecycle tree is wrong: $($m.agents -join ' / ')"
}
if ($m.brain -notmatch 'open 1' -or $m.brain -notmatch 'blocked 1' -or $m.brain -notmatch 'baseline_2026-11-01' -or $m.brain -match 'PRIVATE-PROMPT-TEXT|private one') {
    throw 'Work ledger panel is wrong or leaks private text.'
}
if ($m.gates -notmatch 'PASS' -or $m.gates -notmatch 'recorded') { throw 'Quality gate panel is missing recorded evidence.' }
if ($m.runtimeFooter -notmatch 'MEASURED' -or $m.runtimeFooter -notmatch 'sampled every' -or $m.runtimeFooter -notmatch '0\.42') {
    throw "Runtime footer is missing measured fields: $($m.runtimeFooter)"
}
if ($m.security -notmatch 'ALLOW 1' -or $m.security -notmatch 'ASK 1' -or $m.security -notmatch 'DENY 1') { throw 'Security radar outcomes are wrong.' }
foreach ($shot in 'mission-control-100.png', 'mission-control-100-bottom.png') {
    if (-not (Test-Path -LiteralPath (Join-Path $runRoot $shot)) -or (Get-Item -LiteralPath (Join-Path $runRoot $shot)).Length -lt 20000) {
        throw "Screenshot $shot was not captured."
    }
}

# Activation is claimed once per session, so the scaled runs open the same session explicitly.
$manualFlags = @('--workspace', $invWorkspace, '--session', $invSession, '--host', 'opencode', '--eos-home', $invHome)
$scaled = @()
foreach ($scale in '1.25', '1.5') {
    $name = 'scale-' + ($scale -replace '\.', '')
    $scaleFile = Join-Path $runRoot "$name.json"
    Write-HostEvent $invLog @{ kind = 'session.heartbeat' }
    $run = New-Nexus ($config + $manualFlags + @('--perf-output', $scaleFile, '--dpi-scale', $scale, '--size', '1900x1040',
        '--screenshot', (Join-Path $runRoot "$name.png"), '--screenshot-bottom', (Join-Path $runRoot "$name-bottom.png")) + $benchmark)
    Close-Smoke $run
    $s = Read-Measurement $scaleFile
    if ($s.uiScale -ne [double] $scale -or $s.cardCount -ne 8 -or $s.scrollMinHeight -lt $m.scrollMinHeight) {
        throw "Scaled layout $scale did not apply. Inspect $scaleFile."
    }
    $scaled += $s
}

foreach ($shot in 'skills-tab-selected', 'skills-tab-loaded') {
    $wanted = if ($shot -eq 'skills-tab-selected') { 'code-quality' } else { 'fable-5-1' }
    $file = Join-Path $runRoot "$shot.json"
    Write-HostEvent $invLog @{ kind = 'session.heartbeat' }
    $run = New-Nexus ($config + $manualFlags + @('--perf-output', $file, '--show', "skills:$wanted", '--size', '1900x1040',
        '--screenshot', (Join-Path $runRoot "$shot.png")) + $benchmark)
    Close-Smoke $run
    $detail = (Read-Measurement $file).skillDetail
    if ($detail -notmatch 'Canonical ID\s+' + [regex]::Escape($wanted)) { throw "Skill detail for $wanted is missing its canonical ID: $detail" }
    if ($wanted -eq 'code-quality') {
        foreach ($needle in 'SELECTION ONLY', 'routing-map', 'smoke-task', 'none \(a selection is never shown as loaded\)', 'UNKNOWN') {
            if ($detail -notmatch $needle) { throw "Selection-only skill detail lacks '$needle': $detail" }
        }
        if ($detail -match 'HOST-OBSERVED LOAD') { throw 'A router selection was shown as a host load.' }
    } else {
        foreach ($needle in 'HOST-OBSERVED LOAD', 'native-skill-tool', 'EOS Unified Engineering Discipline', 'fable5-thinking', 'shared-methodology') {
            if ($detail -notmatch $needle) { throw "Loaded skill detail lacks '$needle': $detail" }
        }
    }
}

Write-HostEvent $invLog @{ kind = 'session.heartbeat' }
$defaultFile = Join-Path $runRoot 'default-size.json'
$run = New-Nexus ($config + $manualFlags + @('--perf-output', $defaultFile, '--screenshot', (Join-Path $runRoot 'default-size.png')) + $benchmark)
Close-Smoke $run
$d = Read-Measurement $defaultFile
if ($d.cardClippedLines -ne 0) { throw "Cards clip text at the default window size: $($d.cardClippedText)" }

foreach ($variant in @(@{ name = 'reduced-motion'; prefs = '{"autoOpen":true,"closeToTray":false,"retentionDays":0,"reducedMotion":true}' },
                       @{ name = 'low-resource'; prefs = '{"autoOpen":true,"closeToTray":false,"retentionDays":0,"lowResource":true}' })) {
    [IO.File]::WriteAllText((Join-Path $invHome 'nexus\preferences.json'), $variant.prefs)
    $file = Join-Path $runRoot ($variant.name + '.json')
    Write-HostEvent $invLog @{ kind = 'session.heartbeat' }
    $run = New-Nexus ($config + $manualFlags + @('--perf-output', $file, '--size', '1900x1040') + $benchmark)
    Close-Smoke $run
    $v = Read-Measurement $file
    if ($v.mode -ne 'LIVE' -or $v.activeNodesAtExit -lt 1) { throw "$($variant.name): evidence did not reach the window." }
    if ($variant.name -eq 'reduced-motion' -and ($v.animatedFrames -ne 0 -or -not $v.reducedMotion)) { throw 'Reduced motion still animated.' }
    if ($variant.name -eq 'low-resource' -and (-not $v.lowResource -or $v.animatedFramesDuringMeasurement / $v.measurementSeconds -gt 25)) {
        throw 'Low-resource mode did not cap the animation rate.'
    }
    $scaled += $v
}

# Test-only options are rejected outside smoke mode or when malformed.
foreach ($bad in @(@('--dpi-scale', 'NaN', '--smoke-seconds', '2'), @('--dpi-scale', 'Infinity', '--smoke-seconds', '2'),
                   @('--instance', 'abc'))) {
    $probe = Start-Process -FilePath $program -ArgumentList (($config + $bad) | ForEach-Object { Quote-Argument $_ }) -PassThru -WindowStyle Hidden
    if (-not $probe.WaitForExit(15000)) { $probe.Kill(); throw "Malformed option $($bad -join ' ') was accepted." }
    if ($probe.ExitCode -ne 2) { throw "Option $($bad -join ' ') exited $($probe.ExitCode), expected 2." }
}

# More live sessions than carry detailed telemetry: the overview scope must say it is partial.
$manyHome = Join-Path $runRoot 'many-eos'
$manyWorkspace = Join-Path $runRoot 'many-project'
New-Item -ItemType Directory -Path (Join-Path $manyHome 'nexus'), $manyWorkspace -Force | Out-Null
[IO.File]::WriteAllText((Join-Path $manyHome 'nexus\preferences.json'), '{"retentionDays":0}')
$manyId = Get-ShortHash ($manyWorkspace.Replace('\', '/').ToLowerInvariant())
for ($n = 0; $n -lt 27; $n++) {
    $manyLog = Join-Path $manyHome ("evidence\nexus\$manyId\many-$n.jsonl")
    New-Item -ItemType Directory -Path (Split-Path $manyLog -Parent) -Force | Out-Null
    Write-HostEvent $manyLog @{ kind = 'session.started' }
    Write-HostEvent $manyLog @{ kind = 'skill.loaded'; skill = 'fable-5-1'; mechanism = 'native-skill-tool' }
}
$manyFile = Join-Path $runRoot 'many.json'
$run = New-Nexus ($config + @('--workspace', $manyWorkspace, '--eos-home', $manyHome, '--perf-output', $manyFile, '--show', 'overview', '--size', '1900x1040') + $benchmark)
Close-Smoke $run
$many = Read-Measurement $manyFile
if ((Get-CardValue $many 'skills' 'loaded (host)') -ne '1+' -or $many.skillHeader -notmatch 'reporting') {
    throw "Partial ALL scope is not marked: $((Get-CardValue $many 'skills' 'loaded (host)')) / $($many.skillHeader)"
}

[ordered] @{
    directory = $runRoot
    optOut = 'PASS'
    demo = $demoMeasurement
    disconnected = $idleMeasurement
    authenticatedObserverWithTwoFixtureSessions = $transportMeasurement
    firstInstancePreserved = 'PASS'
    activationOnlyOnce = 'PASS'
    missionControlInventory = $m
    scaledLayouts = $scaled
} | ConvertTo-Json -Depth 5
