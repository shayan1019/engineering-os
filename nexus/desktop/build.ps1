param([string] $OutputPath = (Join-Path $PSScriptRoot 'bin\EOS.Nexus.exe'))

$ErrorActionPreference = 'Stop'
$framework = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319'
$compiler = Join-Path $framework 'csc.exe'
if (-not (Test-Path -LiteralPath $compiler -PathType Leaf)) {
    throw '.NET Framework 4.x x64 C# compiler is required to build EOS NEXUS.'
}

$OutputPath = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputPath)
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $OutputPath) | Out-Null
$sources = Get-ChildItem -LiteralPath $PSScriptRoot -Filter '*.cs' -File | Sort-Object Name
$icon = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\installer\eos.ico')).Path
$versionFile = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..\..\VERSION')).Path
$productVersion = (Get-Content -LiteralPath $versionFile -Raw).Trim()
if ($productVersion -notmatch '^(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.]+?(\d+)?)?(?:\+.*)?$') { throw "Unsupported VERSION '$productVersion'." }
$numeric = '{0}.{1}.{2}.{3}' -f $Matches[1], $Matches[2], $Matches[3], $(if ($Matches[4]) { $Matches[4] } else { '0' })
$infoPath = Join-Path (Split-Path -Parent $OutputPath) 'AssemblyInfo.generated.cs'
@"
using System.Reflection;
[assembly: AssemblyTitle("EOS NEXUS")]
[assembly: AssemblyProduct("Engineering OS")]
[assembly: AssemblyCompany("EOS")]
[assembly: AssemblyVersion("$numeric")]
[assembly: AssemblyFileVersion("$numeric")]
[assembly: AssemblyInformationalVersion("$productVersion")]
"@ | Set-Content -LiteralPath $infoPath -Encoding UTF8
& $compiler /nologo /target:winexe /platform:x64 /optimize+ /codepage:65001 /warnaserror+ /reference:System.dll /reference:System.Core.dll /reference:System.Drawing.dll /reference:System.Windows.Forms.dll /reference:System.Web.Extensions.dll "/out:$OutputPath" "/win32icon:$icon" $infoPath $sources.FullName
if ($LASTEXITCODE -ne 0) {
    throw "NEXUS compilation failed with exit code $LASTEXITCODE."
}
Get-Item -LiteralPath $OutputPath
