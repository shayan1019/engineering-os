$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or !$env:RUNNER_TEMP) {
    throw 'Run the shell integration acceptance in the disposable GitHub Actions profile.'
}
$base = $env:RUNNER_TEMP
$directory = Join-Path $base ('eos-nexus-' + [Guid]::NewGuid().ToString('N'))
$homePath = Join-Path $env:USERPROFILE '.eos'
$launcher = Join-Path $homePath 'bin/eos.exe'
$menu = Join-Path ([Environment]::GetFolderPath('Programs')) 'EngineeringOS'
$runKey = 'HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run'
if ((Test-Path -LiteralPath $launcher) -or (Test-Path -LiteralPath $menu)) {
    throw 'The acceptance run requires a fresh EOS profile.'
}
if ($env:EOS_HOME) { throw 'Use the disposable Windows profile default EOS home.' }
$setup = Get-ChildItem (Join-Path $PSScriptRoot 'out') -Filter 'EngineeringOS-Setup-*.exe' | Select-Object -First 1
if (!$setup) { throw 'The Windows installer is missing.' }
Get-FileHash -LiteralPath $setup.FullName -Algorithm SHA256
function Run-Silent([string]$File, [string[]]$Arguments) {
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -WindowStyle Hidden -PassThru -Wait
    if ($process.ExitCode -ne 0) { throw "Installer command exited $($process.ExitCode)" }
}
Run-Silent $setup.FullName @('/S', "/D=$directory")
try {
    $verified = & $launcher nexus --print | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or !$verified.verified) { throw 'Installed NEXUS manifest verification failed.' }
    $fixtures = @(
        @{ Name = 'invoice-sums'; Marker = 'pyproject.toml'; Body = '[project]'; Tech = 'python' },
        @{ Name = 'reading-list'; Marker = 'package.json'; Body = '{"name":"reading-list","private":true}'; Tech = 'javascript' },
        @{ Name = 'counter-lib'; Marker = 'Cargo.toml'; Body = '[package]'; Tech = 'rust' }
    )
    $fixtureRoot = Join-Path $base ('eos-projects-' + [Guid]::NewGuid().ToString('N'))
    foreach ($fixture in $fixtures) {
        $work = Join-Path $fixtureRoot $fixture.Name
        New-Item -ItemType Directory -Force $work | Out-Null
        Set-Content -LiteralPath (Join-Path $work $fixture.Marker) -Value $fixture.Body
        & $launcher workspace add $work
        if ($LASTEXITCODE) { throw "Cannot register fresh project: $($fixture.Name)" }
        Push-Location -LiteralPath $work
        try {
            $route = & $launcher route --task 'Review the existing source for a simple defect. Read only.' | ConvertFrom-Json
            if ($LASTEXITCODE -or $route.resolved.source -ne 'discovered' -or
                $route.resolved.tech -notcontains $fixture.Tech -or
                $route.skills.primary -contains 'ai-inventor' -or $route.skills.primary -contains 'skill-creator') {
                throw "Fresh-project discovery or route mismatch: $($fixture.Name)"
            }
            Write-Output "Installed CLI discovered $($fixture.Tech) in $($fixture.Name)."
        } finally { Pop-Location }
    }
    $shortcut = Join-Path $menu 'EOS NEXUS.lnk'
    if (!(Test-Path -LiteralPath $shortcut)) { throw 'Start Menu shortcut is missing.' }
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($shortcut)
    if ($link.TargetPath -ne $launcher -or $link.Arguments -ne 'nexus') { throw 'Start Menu shortcut points to an unexpected command.' }
    # Invoke the same registration method used by the desktop preference.
    $env:EOS_TEST_NEXUS_EXE = $verified.program
    & powershell.exe -NoProfile -NonInteractive -Command {
        $ErrorActionPreference = 'Stop'
        $assembly = [Reflection.Assembly]::LoadFrom($env:EOS_TEST_NEXUS_EXE)
        $method = $assembly.GetType('Eos.Nexus.Preferences', $true).GetMethod('ApplyStartup', [Reflection.BindingFlags]'NonPublic,Static')
        $applyStartup = $method.CreateDelegate([Action[bool,string]])
        $eosHome = Join-Path $env:USERPROFILE '.eos'
        $applyStartup.Invoke($false, $eosHome)
        $applyStartup.Invoke($true, $eosHome)
        $applyStartup.Invoke($false, $eosHome)
        if ($null -ne [Microsoft.Win32.Registry]::GetValue('HKEY_CURRENT_USER\Software\Microsoft\Windows\CurrentVersion\Run', 'EOS NEXUS', $null)) {
            throw 'Disabling Windows startup left the NEXUS registration.'
        }
        $applyStartup.Invoke($true, $eosHome)
    }
    if ($LASTEXITCODE) { throw 'Native NEXUS startup registration failed.' }
    $startup = [Microsoft.Win32.Registry]::GetValue($runKey, 'EOS NEXUS', $null)
    if ($startup -ne ('"{0}" nexus --startup --eos-home "{1}"' -f $launcher, $homePath)) { throw 'Unexpected startup command.' }
    $evidence = Join-Path $homePath 'evidence/installer-acceptance.txt'
    New-Item -ItemType Directory -Force (Split-Path $evidence) | Out-Null
    Set-Content -LiteralPath $evidence -Value 'EOS evidence preservation marker'
    Write-Output "Verified installed version $($verified.version) and Start Menu target."
} finally {
    Run-Silent (Join-Path $directory 'uninstall.exe') @('/S')
}
foreach ($item in @($launcher,(Join-Path $menu 'EOS NEXUS.lnk'),(Join-Path $directory 'EngineeringOS.cmd'))) {
    if (Test-Path -LiteralPath $item) { throw "Uninstall left $item behind." }
}
if (!(Test-Path -LiteralPath $evidence)) { throw 'Uninstall removed EOS evidence.' }
if ($null -ne [Microsoft.Win32.Registry]::GetValue($runKey, 'EOS NEXUS', $null)) { throw 'Uninstall left the owned startup registration.' }
Write-Output 'NSIS install, Start Menu and startup registration, uninstall and evidence retention passed.'
