# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# Lumogis setup for Windows 10 and 11. Paste this line into an ordinary PowerShell window:
#
#   irm https://github.com/lumogis/lumogis/releases/latest/download/install.ps1 | iex
#
# It checks the computer, sets up WSL 2 and Docker Desktop when they are missing, downloads
# the release files into %USERPROFILE%\Lumogis, starts Lumogis and opens it in the browser.
# Pasting the line again carries on an unfinished setup. On a finished install it only starts
# what is there: it never updates.
#
# Rules for this file (the release tests check several of them):
# * ASCII only and LF line ends. Windows PowerShell 5.1 and PowerShell 7 both run it.
# * The person's window is never closed. A stop is an exception that Install-Lumogis catches.
# * The script often runs from text, so it has no param block, no $PSScriptRoot and nothing
#   outside its functions except the last line.
# * Files are read and written as UTF-8 without a byte order mark, through [IO.File].

# ---------------------------------------------------------------------------
# Plain decisions: no side effects
# ---------------------------------------------------------------------------

function Get-GuideUrl {
    param([string]$Page)
    return "https://github.com/lumogis/lumogis/blob/main/docs/$Page"
}

function Get-WindowsProblem {
    param([int]$Build, [int]$ProductType, [bool]$Is64BitOS, [string]$Arch)
    if ($ProductType -ne 1) {
        return 'Lumogis setup does not work on Windows Server. Use a computer with Windows 10 or 11.'
    }
    if ($Arch -eq 'ARM64') {
        return 'Lumogis setup does not work on Windows computers with an ARM processor yet.'
    }
    if (-not $Is64BitOS) {
        return 'Lumogis needs a 64-bit version of Windows.'
    }
    if ($Build -lt 19045) {
        return 'This Windows is too old. Lumogis needs Windows 10 version 22H2, or Windows 11 version 23H2 or later. Install the Windows updates and paste the line again.'
    }
    if ($Build -ge 22000 -and $Build -lt 22631) {
        return 'This Windows 11 is too old. Lumogis needs version 23H2 or later. Install the Windows updates and paste the line again.'
    }
    return $null
}

# The install folder as Docker Desktop's engine may see it. Which one works is tried.
function Get-HostDirCandidates {
    param([string]$Folder)
    $drive = $Folder.Substring(0, 1).ToLowerInvariant()
    $rest = $Folder.Substring(2).Replace('\', '/').TrimEnd('/')
    return @(
        "/run/desktop/mnt/host/$drive$rest",
        "/host_mnt/$drive$rest",
        "/mnt/host/$drive$rest"
    )
}

function Get-FolderProblem {
    param([string]$Folder)
    $path = $Folder.Replace('/', '\').TrimEnd('\')
    if ($path -notmatch '^[A-Za-z]:\\[^\\]') {
        return 'Lumogis needs a folder on a drive of this computer, such as C:\Users\Anna\Lumogis. A network folder or a whole drive does not work.'
    }
    if ($env:OneDrive) {
        $cloud = $env:OneDrive.Replace('/', '\').TrimEnd('\')
        if (($path + '\').StartsWith($cloud + '\', [StringComparison]::OrdinalIgnoreCase)) {
            return 'Lumogis cannot live in a OneDrive folder.'
        }
    }
    $rest = $path.Substring(3)
    # The same characters as Lumogis accepts later (stack-control's folder check).
    if ($rest -notmatch '^[\p{L}\p{Nd}_.@+\- \\]+$' -or ($rest.Split('\') -contains '..')) {
        return 'The folder name has a character Lumogis cannot use. Letters, digits, spaces and . _ @ + - work.'
    }
    return $null
}

function Split-Lines {
    param([string]$Text)
    if (-not $Text) { return @() }
    return @([regex]::Split($Text, '(?<=\n)') | Where-Object { $_ -ne '' })
}

function Set-EnvLine {
    param([string]$Text, [string]$Key, [string]$Value)
    if ($Value -match '[\r\n]') { throw "A setting cannot hold a line break: $Key" }
    $eol = "`n"
    if ($Text -and $Text.Contains("`r`n")) { $eol = "`r`n" }
    $pattern = '^[ \t]*' + [regex]::Escape($Key) + '[ \t]*='
    $result = ''
    $done = $false
    foreach ($line in (Split-Lines $Text)) {
        if ($line -cmatch $pattern) {
            if (-not $done) {
                $ending = ''
                if ($line -match '(\r?\n)$') { $ending = $Matches[1] }
                $result += "$Key=$Value$ending"
                $done = $true
            }
        } else {
            $result += $line
        }
    }
    if (-not $done) {
        if ($result -and -not $result.EndsWith("`n")) { $result += $eol }
        $result += "$Key=$Value$eol"
    }
    return $result
}

# The value Compose would read: the last uncommented line wins.
function Get-EnvValue {
    param([string]$Text, [string]$Key)
    $pattern = '^[ \t]*' + [regex]::Escape($Key) + '[ \t]*=(.*)$'
    $value = $null
    foreach ($line in (Split-Lines $Text)) {
        if ($line.TrimEnd("`r", "`n") -cmatch $pattern) {
            $value = $Matches[1].Trim().Trim('"', "'")
        }
    }
    return $value
}

function Set-WslMemory {
    param([string]$Text, [int]$GB)
    # A Windows file: CRLF, unless it already ends its lines the other way.
    $eol = "`r`n"
    if ($Text -and $Text.Contains("`n") -and -not $Text.Contains("`r`n")) { $eol = "`n" }
    $lines = @(Split-Lines $Text)
    $setting = "memory=${GB}GB"
    $section = ''
    $header = -1
    $done = $false
    $result = New-Object 'System.Collections.Generic.List[string]'
    foreach ($line in $lines) {
        if ($line -match '^\s*\[([^\]]*)\]') {
            $section = $Matches[1].Trim()
            if ($section -eq 'wsl2' -and $header -lt 0) { $header = $result.Count }
        } elseif ($section -eq 'wsl2' -and $line -match '^\s*memory\s*=') {
            if (-not $done) {
                $ending = ''
                if ($line -match '(\r?\n)$') { $ending = $Matches[1] }
                $result.Add($setting + $ending)
                $done = $true
            }
            continue
        }
        $result.Add($line)
    }
    if (-not $done) {
        if ($header -ge 0) {
            if (-not $result[$header].EndsWith("`n")) { $result[$header] = $result[$header] + $eol }
            $result.Insert($header + 1, $setting + $eol)
        } else {
            if ($result.Count -gt 0 -and -not $result[$result.Count - 1].EndsWith("`n")) {
                $result[$result.Count - 1] = $result[$result.Count - 1] + $eol
            }
            $result.Add('[wsl2]' + $eol)
            $result.Add($setting + $eol)
        }
    }
    return ($result -join '')
}

# The memory limit in .wslconfig in GB, or $null when none is set.
function Get-WslMemory {
    param([string]$Text)
    $section = ''
    $found = $null
    foreach ($line in (Split-Lines $Text)) {
        $clean = ($line -replace '#.*$', '').Trim()
        if ($clean -match '^\[([^\]]*)\]') {
            $section = $Matches[1].Trim()
        } elseif ($section -eq 'wsl2' -and $clean -match '^memory\s*=\s*([0-9]+)\s*(GB|MB|KB|B)?$') {
            $number = [double]$Matches[1]
            $unit = 'B'
            if ($Matches[2]) { $unit = $Matches[2].ToUpperInvariant() }
            if ($unit -eq 'GB') { $found = $number }
            elseif ($unit -eq 'MB') { $found = $number / 1024 }
            elseif ($unit -eq 'KB') { $found = $number / 1048576 }
            else { $found = $number / 1073741824 }
        }
    }
    return $found
}

# LowMemory: little room even without a local AI model. NoModel: the computer can't run the
# local AI model. RaiseTo: the GB to offer Docker, 0 for none.
# WSL gives Docker half of the memory unless .wslconfig says otherwise.
function Get-MemoryPlan {
    param($TotalGB, $CardMB, $CurrentLimitGB)
    $share = $TotalGB / 2
    if ($null -ne $CurrentLimitGB) { $share = $CurrentLimitGB }
    $raise = 0
    if ($TotalGB -ge 31 -and $CardMB -ge 7900 -and $share -lt 30) {
        $raise = 30
    } elseif ($share -lt 7) {
        # From 7 GB on (a computer with 16 GB reports a little less) it isn't worth a question.
        # 2 GB stay for Windows; an 8 GB computer reports a little less than 8.
        $target = [int][Math]::Max(5, [Math]::Min(8, [Math]::Floor($TotalGB) - 2))
        if ($target -gt $share) { $raise = $target }
    }
    $noModel = -not ($TotalGB -ge 31 -and $CardMB -ge 7900)
    return New-Object PSObject -Property @{ LowMemory = ($TotalGB -lt 15); NoModel = $noModel; RaiseTo = $raise }
}

# Whether the folder lies in the person's own user folder, which other accounts cannot open.
function Test-InsideProfile {
    param([string]$Folder)
    $own = "$env:USERPROFILE".Replace('/', '\').TrimEnd('\')
    if (-not $own) { return $false }
    return ($Folder.Replace('/', '\').TrimEnd('\') + '\').StartsWith($own + '\', [StringComparison]::OrdinalIgnoreCase)
}

function Get-CardFromSmi {
    param([string]$Text)
    $best = $null
    foreach ($line in (Split-Lines $Text)) {
        if ($line.Trim() -match '^(.+?),\s*([0-9]+)$') {
            if ($null -eq $best -or [int]$Matches[2] -gt $best.MB) {
                $best = New-Object PSObject -Property @{ Name = $Matches[1]; MB = [int]$Matches[2] }
            }
        }
    }
    return $best
}

# The ports to use, or $null when a whole group is taken.
function Get-FreePorts {
    param([int[]]$Used)
    $web = $null
    foreach ($pair in @(@(80, 443), @(8088, 8448), @(8089, 8449))) {
        if ($Used -notcontains $pair[0] -and $Used -notcontains $pair[1]) { $web = $pair; break }
    }
    $core = @(8000..8003 | Where-Object { $Used -notcontains $_ })
    $qdrant = @(6334..6337 | Where-Object { $Used -notcontains $_ })
    if ($null -eq $web -or $core.Count -eq 0 -or $qdrant.Count -eq 0) { return $null }
    return New-Object PSObject -Property @{
        Web = $web[0]; WebTls = $web[1]; Core = $core[0]; Qdrant = $qdrant[0]
    }
}

function Test-DockerSigner {
    param([string]$Subject)
    return $Subject -cmatch '(^|,\s*)O="?Docker Inc\.?"?\s*(,|$)'
}

# ---------------------------------------------------------------------------
# Windows itself: small wrappers, replaced by the tests
# ---------------------------------------------------------------------------

function Get-LanguageMode { return "$($ExecutionContext.SessionState.LanguageMode)" }

function Get-PowerShellVersion { return $PSVersionTable.PSVersion }

function Test-Administrator {
    $who = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    return $who.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-ComputerFacts {
    $os = Get-CimInstance Win32_OperatingSystem
    $system = Get-CimInstance Win32_ComputerSystem
    $processor = @(Get-CimInstance Win32_Processor)[0]
    $arch = 'x86'
    if ($processor.Architecture -eq 9) { $arch = 'AMD64' }
    if ($processor.Architecture -eq 12) { $arch = 'ARM64' }
    return New-Object PSObject -Property @{
        Build = [int]$os.BuildNumber
        ProductType = [int]$os.ProductType
        Is64BitOS = [Environment]::Is64BitOperatingSystem
        Is64BitProcess = [Environment]::Is64BitProcess
        Arch = $arch
        MemoryGB = [double]$system.TotalPhysicalMemory / 1GB
        HypervisorPresent = [bool]$system.HypervisorPresent
        FirmwareVirtualisation = [bool]$processor.VirtualizationFirmwareEnabled
    }
}

function Get-SmiText {
    $smi = $null
    if ($env:SystemRoot) {
        $system = Join-Path (Join-Path $env:SystemRoot 'System32') 'nvidia-smi.exe'
        if (Test-Path -LiteralPath $system) { $smi = $system }
    }
    if (-not $smi) {
        $command = Get-Command nvidia-smi.exe -ErrorAction SilentlyContinue
        if (-not $command) { return '' }
        $smi = $command.Source
    }
    $result = Invoke-Native $smi @('--query-gpu=name,memory.total', '--format=csv,noheader,nounits')
    if ($result.Code -ne 0) { return '' }
    return $result.Out
}

# Free space on the drive where Docker Desktop keeps its data.
function Get-FreeGB {
    $drive = New-Object IO.DriveInfo([IO.Path]::GetPathRoot($env:LOCALAPPDATA))
    return [double]$drive.AvailableFreeSpace / 1GB
}

# A Windows program by its full path, so that no other file of the same name is started.
function Get-SystemProgram {
    param([string]$Name)
    return [IO.Path]::Combine([Environment]::SystemDirectory, $Name)
}

function Get-UserSid { return [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }

# Starts a program with Windows' own permission prompt and returns its result.
function Start-Elevated {
    param([string]$File, [string]$Arguments)
    $start = New-Object Diagnostics.ProcessStartInfo($File, $Arguments)
    $start.Verb = 'runas'
    $start.UseShellExecute = $true
    # Not Start-Process: it loses the error number that tells a refused prompt apart.
    $process = [Diagnostics.Process]::Start($start)
    $process.WaitForExit()
    return $process.ExitCode
}

function Get-Signature {
    param([string]$Path)
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    $subject = ''
    if ($signature.SignerCertificate) { $subject = $signature.SignerCertificate.Subject }
    return New-Object PSObject -Property @{ Status = "$($signature.Status)"; Subject = $subject }
}

function Start-Installer {
    param([string]$Path, [string[]]$Arguments)
    $process = Start-Process -FilePath $Path -ArgumentList $Arguments -PassThru
    $null = $process.Handle  # without it 5.1 loses the result
    $process.WaitForExit()
    return $process.ExitCode
}

function Start-DockerApp {
    param([string]$Path)
    Start-Process -FilePath $Path | Out-Null
}

function Get-StartupFolder { return [Environment]::GetFolderPath('Startup') }

function Get-DesktopFolder { return [Environment]::GetFolderPath('Desktop') }

function Test-DockerRunEntry {
    foreach ($hive in @('HKCU:', 'HKLM:')) {
        $key = Get-ItemProperty -Path "$hive\Software\Microsoft\Windows\CurrentVersion\Run" -ErrorAction SilentlyContinue
        if ($key -and $key.'Docker Desktop') { return $true }
    }
    return $false
}

function New-Shortcut {
    param([string]$Path, [string]$Target)
    $shell = New-Object -ComObject WScript.Shell
    $shortcut = $shell.CreateShortcut($Path)
    $shortcut.TargetPath = $Target
    $shortcut.Save()
}

function Get-ListeningPorts {
    return @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | ForEach-Object { [int]$_.LocalPort })
}

function Get-UdpPorts {
    return @(Get-NetUDPEndpoint -ErrorAction SilentlyContinue | ForEach-Object { [int]$_.LocalPort })
}

function Get-LanAddress {
    try {
        $network = @(Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway })[0]
        return "$(@($network.IPv4Address)[0].IPAddress)"
    } catch {
        return ''
    }
}

function Open-Url {
    param([string]$Url)
    Start-Process $Url | Out-Null
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

function Write-Step {
    param([string]$Message)
    Write-Host $Message
}

function Stop-Setup {
    param([string]$Message, [switch]$NewWindow)
    # For a stop that sends the person to another window, which forgets LUMOGIS_DIR.
    if ($NewWindow -and $env:LUMOGIS_DIR) {
        $folder = (Get-InstallFolder).Replace("'", "''")
        $Message += "`nA new window forgets your folder. Run this line in it before you paste the setup line:`n  `$env:LUMOGIS_DIR = '$folder'"
    }
    $stop = New-Object System.Exception($Message)
    $stop.Data['LumogisStop'] = $true
    throw $stop
}

function Read-Answer {
    param([string]$Question)
    $answer = "$(Read-Host "$Question (Y/n)")".Trim()
    return ($answer -eq '' -or $answer -match '^(y|yes)$')
}

# Runs a program and gives back its result and its output. Never builds a command line.
function Invoke-Native {
    param([string]$Command, [string[]]$Arguments = @(), [switch]$Show)
    # In 5.1 a program's error output would otherwise end the script.
    $ErrorActionPreference = 'Continue'
    $encoding = $null
    try {
        $encoding = [Console]::OutputEncoding
        [Console]::OutputEncoding = New-Object Text.UTF8Encoding($false)
    } catch { $encoding = $null }
    $out = New-Object 'System.Collections.Generic.List[string]'
    $all = New-Object 'System.Collections.Generic.List[string]'
    $code = -1
    try {
        $global:LASTEXITCODE = $null
        & $Command @Arguments 2>&1 | ForEach-Object {
            if ($_ -is [Management.Automation.ErrorRecord]) {
                $line = "$($_.Exception.Message)"
            } else {
                $line = "$_"
                $out.Add($line)
            }
            $all.Add($line)
            if ($Show) { Write-Host $line }
        }
        if ($null -ne $global:LASTEXITCODE) { $code = $global:LASTEXITCODE }
    } catch {
        $all.Add("$($_.Exception.Message)")
    } finally {
        if ($encoding) { try { [Console]::OutputEncoding = $encoding } catch { $null = $_ } }
    }
    return New-Object PSObject -Property @{ Code = $code; Out = ($out -join "`n"); Text = ($all -join "`n") }
}

function Get-LastLines {
    param([string]$Text)
    return (@($Text -split "`n" | Where-Object { $_.Trim() } | Select-Object -Last 8) -join "`n")
}

# A docker command whose answer the setup depends on: no answer stops, it never counts as "nothing".
function Invoke-DockerQuery {
    param([string[]]$Arguments)
    $result = Invoke-Native 'docker' $Arguments
    if ($result.Code -ne 0) {
        Stop-Setup ("Docker did not answer, so the setup stopped. Check that Docker Desktop is running, then paste the line again.`n" + (Get-LastLines $result.Text))
    }
    return $result
}

function Read-TextFile {
    param([string]$Path)
    return [IO.File]::ReadAllText($Path, (New-Object Text.UTF8Encoding($false)))
}

function Write-TextFile {
    param([string]$Path, [string]$Text)
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}

function New-TempFolder {
    $path = Join-Path ([IO.Path]::GetTempPath()) ('lumogis-setup-' + [guid]::NewGuid().ToString('N'))
    New-Item -ItemType Directory -Path $path | Out-Null
    return $path
}

function Save-Url {
    param([string]$Url, [string]$File)
    try {
        Invoke-WebRequest -UseBasicParsing -Uri $Url -OutFile $File
    } catch {
        Stop-Setup "A download did not work: $Url`nCheck the internet connection, then paste the line again.`n$($_.Exception.Message)"
    }
}

function Test-Page {
    param([string]$Url)
    try {
        return (Invoke-WebRequest -UseBasicParsing -Uri $Url -TimeoutSec 5).StatusCode -eq 200
    } catch {
        return $false
    }
}

function Get-InstallFolder {
    $folder = $env:LUMOGIS_DIR
    if (-not $folder) { $folder = Join-Path $env:USERPROFILE 'Lumogis' }
    return $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($folder).TrimEnd('\', '/')
}

# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

function Test-PowerShell {
    if ((Get-PowerShellVersion) -lt [version]'5.1') {
        Stop-Setup 'This PowerShell is too old. Install the Windows updates, then paste the line again.' -NewWindow
    }
    if (Test-Administrator) {
        Stop-Setup "Please open an ordinary PowerShell window (not 'as administrator') and paste the line again. If every window of your account is an administrator window, sign in with an ordinary Windows account." -NewWindow
    }
}

# Step 1. Gives back what the later steps need to know about this computer.
function Test-Computer {
    param([string]$Folder)
    Write-Step 'Checking this computer...'
    $facts = Get-ComputerFacts
    $problem = Get-WindowsProblem -Build $facts.Build -ProductType $facts.ProductType -Is64BitOS $facts.Is64BitOS -Arch $facts.Arch
    if ($problem) { Stop-Setup $problem -NewWindow:($problem -like '*paste the line again*') }
    if (-not $facts.Is64BitProcess) {
        Stop-Setup "Please open the ordinary 'Windows PowerShell', not the one marked (x86), and paste the line again." -NewWindow
    }
    $problem = Get-FolderProblem -Folder $Folder
    if ($problem) {
        Stop-Setup ("$problem`nThe folder is $Folder. To use another one, run this first and then paste the line again:`n" + '  $env:LUMOGIS_DIR = ''C:\Lumogis''' + "`nThe setup makes a folder that it creates outside your user folder readable only for you and the computer's administrators.`nSee $(Get-GuideUrl 'deployment/quickstart.md#windows')")
    }
    if ($facts.MemoryGB -lt 7.5) {
        Stop-Setup 'This computer has less than 8 GB of memory. Lumogis needs at least 8 GB.'
    }
    $card = Get-CardFromSmi -Text (Get-SmiText)
    $cardMB = 0
    if ($card) { $cardMB = $card.MB }
    $plan = Get-MemoryPlan -TotalGB $facts.MemoryGB -CardMB $cardMB -CurrentLimitGB $null
    if ($plan.NoModel) {
        Write-Step "This computer can't run Lumogis's local AI model, which needs 32 GB of memory and an NVIDIA graphics card with at least 8 GB. Your documents and search work without it. For chat, add an online AI key after the setup and allow online AI in the privacy settings."
    }
    if ($plan.LowMemory) {
        Write-Step 'This computer has little memory, and Lumogis may be slow or stop.'
        if (-not (Read-Answer 'Continue?')) { Stop-Setup 'Stopped. Nothing was changed.' }
    }
    $need = 30
    if ($card) { $need = 35 }
    $free = Get-FreeGB
    if ($free -lt 5) {
        Stop-Setup 'There is less than 5 GB of free disk space. Make room and paste the line again.'
    }
    if ($free -lt $need) {
        Write-Step ("A complete install needs about $need GB of disk space. This drive has {0:N0} GB free." -f $free)
        if (-not (Read-Answer 'Continue anyway?')) { Stop-Setup 'Stopped. Nothing was changed.' }
    }
    $facts | Add-Member -MemberType NoteProperty -Name CardMB -Value $cardMB
    return $facts
}

# Only the newer WSL, which lives in Program Files, is asked for its version. The one built
# into older Windows does not know the question and can wait a minute for a key press.
function Get-WslVersion {
    if (-not $env:ProgramFiles) { return $null }
    $wsl = Join-Path (Join-Path $env:ProgramFiles 'WSL') 'wsl.exe'
    if (-not (Test-Path -LiteralPath $wsl)) { return $null }
    $result = Invoke-Native $wsl @('--version')
    if ($result.Code -ne 0) { return $null }
    if ($result.Text -match '([0-9]+\.[0-9]+\.[0-9]+(\.[0-9]+)?)') { return [version]$Matches[1] }
    return $null
}

function Test-WslReady {
    param($Facts, $Version)
    return ($null -ne $Version -and $Version -ge [version]'2.1.5' -and $Facts.HypervisorPresent)
}

function Find-DockerDesktop {
    $roots = @()
    if ($env:ProgramFiles) { $roots += Join-Path (Join-Path $env:ProgramFiles 'Docker') 'Docker' }
    if ($env:LOCALAPPDATA) { $roots += Join-Path (Join-Path $env:LOCALAPPDATA 'Programs') 'DockerDesktop' }
    foreach ($root in $roots) {
        $app = Join-Path $root 'Docker Desktop.exe'
        $bin = Join-Path (Join-Path $root 'resources') 'bin'
        if ((Test-Path -LiteralPath $app) -and (Test-Path -LiteralPath (Join-Path $bin 'docker.exe'))) {
            return New-Object PSObject -Property @{ App = $app; Bin = $bin }
        }
    }
    return $null
}

# Step 2.
function Confirm-Plan {
    param($Facts, [string]$Folder)
    Write-Step ''
    Write-Step 'The setup will now:'
    if (-not (Test-WslReady -Facts $Facts -Version (Get-WslVersion))) {
        Write-Step '  - set up WSL 2, the part of Windows that Docker runs on'
    }
    if (-not (Find-DockerDesktop)) {
        Write-Step '  - install Docker Desktop, the program that runs Lumogis (about 600 MB)'
    }
    $size = '14 GB'
    if ((Get-MemoryPlan -TotalGB $Facts.MemoryGB -CardMB $Facts.CardMB -CurrentLimitGB $null).NoModel) { $size = '7 GB' }
    Write-Step "  - put Lumogis into $Folder"
    Write-Step "  - download about $size"
    $outside = -not (Test-InsideProfile -Folder $Folder) -and (Test-Path -LiteralPath $Folder)
    if ($outside -and -not (Test-Path -LiteralPath (Join-Path $Folder '.lumogis-setup'))) {
        Write-Step "The folder $Folder is already there, and the setup does not change who can open it. Other accounts on this computer may be able to read it."
    }
    if (-not (Read-Answer 'Continue?')) { Stop-Setup 'Stopped. Nothing was changed.' }
}

# Runs wsl.exe with Windows' permission prompt and gives back its result.
function Start-Wsl {
    param([string]$Arguments, [string]$Refused)
    try {
        return Start-Elevated -File (Get-SystemProgram 'wsl.exe') -Arguments $Arguments
    } catch {
        $cause = $_.Exception
        while ($cause) {
            if ($cause -is [ComponentModel.Win32Exception] -and $cause.NativeErrorCode -eq 1223) {
                Stop-Setup $Refused
            }
            $cause = $cause.InnerException
        }
        throw
    }
}

# Step 3.
function Install-Wsl {
    param($Facts)
    $version = Get-WslVersion
    if (Test-WslReady -Facts $Facts -Version $version) { return }
    $guide = Get-GuideUrl 'guides/troubleshooting.md#windows-docker-desktop-or-wsl-problems'
    if (-not $Facts.HypervisorPresent -and -not $Facts.FirmwareVirtualisation) {
        Stop-Setup "Virtualisation is switched off in this computer's firmware (BIOS or UEFI). Switch it on, then paste the line again. See $guide" -NewWindow
    }
    $onlyOld = ($null -ne $version -and $Facts.HypervisorPresent)
    $arguments = '--install --no-distribution'
    if ($onlyOld) { $arguments = '--update' }
    Write-Step 'Setting up WSL 2. Windows will now ask for permission: choose Yes.'
    $code = Start-Wsl -Arguments $arguments -Refused 'Permission was not given, so nothing was changed. Paste the line again when you are ready.'
    $updated = $false
    if ($null -eq $version -and $code -ne 0 -and $code -ne 3010) {
        $updated = $true
        Write-Step 'This Windows has an older WSL. Updating it first; Windows asks for permission again.'
        $refused = 'Permission was not given, so the setup stopped. Paste the line again when you are ready.'
        $null = Start-Wsl -Arguments '--update --web-download' -Refused $refused
        $code = Start-Wsl -Arguments $arguments -Refused $refused
    }
    if ($code -ne 0 -and $code -ne 3010) {
        Stop-Setup "Setting up WSL 2 did not work (error code $code). See $guide"
    }
    if (-not $updated -and $null -eq $version -and $Facts.HypervisorPresent -and $null -eq (Get-WslVersion)) {
        # Windows is ready for WSL 2, only the newer WSL itself is missing. Without this,
        # a computer whose older WSL calls that a success would be told to restart for ever.
        Write-Step 'Downloading the newer WSL. Windows may ask for permission again.'
        $null = Start-Wsl -Arguments '--update --web-download' -Refused 'Permission was not given, so the setup stopped. Paste the line again when you are ready.'
    }
    if ($Facts.HypervisorPresent -and $code -eq 0 -and (Test-WslReady -Facts $Facts -Version (Get-WslVersion))) { return }
    Stop-Setup "Restart Windows, then paste the same line again. If you have already restarted and see this again, see $guide" -NewWindow
}

# Step 4.
function Install-DockerDesktop {
    $docker = Find-DockerDesktop
    if (-not $docker) {
        Write-Step 'Downloading Docker Desktop (about 600 MB). This can take a while...'
        $temp = New-TempFolder
        try {
            $installer = Join-Path $temp 'DockerDesktopInstaller.exe'
            Save-Url -Url 'https://desktop.docker.com/win/main/amd64/Docker%20Desktop%20Installer.exe' -File $installer
            $signature = Get-Signature -Path $installer
            if ($signature.Status -ne 'Valid' -or -not (Test-DockerSigner -Subject $signature.Subject)) {
                Stop-Setup 'The downloaded Docker installer is not signed by Docker, so it was deleted and not run. Paste the line again later.'
            }
            Write-Step 'Installing Docker Desktop...'
            $code = Start-Installer -Path $installer -Arguments @('install', '--user', '--quiet', '--backend=wsl-2')
            if ($code -ne 0) {
                Stop-Setup "Installing Docker Desktop did not work (error code $code). See $(Get-GuideUrl 'guides/troubleshooting.md#windows-docker-desktop-or-wsl-problems')"
            }
        } finally {
            Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
        }
        $docker = Find-DockerDesktop
        if (-not $docker) {
            Stop-Setup 'Docker Desktop was installed but cannot be found. Restart Windows, then paste the same line again.' -NewWindow
        }
    }
    return $docker
}

function Add-DockerToPath {
    param($Docker)
    $separator = [IO.Path]::PathSeparator
    if (($env:PATH -split $separator)[0] -ne $Docker.Bin) {
        $env:PATH = $Docker.Bin + $separator + $env:PATH
    }
}

function Get-DockerOs {
    $result = Invoke-Native 'docker' @('version', '--format', '{{.Server.Os}}')
    if ($result.Code -eq 0 -and $result.Out -match '(?m)^\s*(linux|windows)\s*$') { return $Matches[1] }
    return $null
}

# Step 5.
function Start-DockerDesktop {
    param($Docker)
    $os = Get-DockerOs
    if (-not $os) {
        Write-Step 'Starting Docker Desktop...'
        Start-DockerApp -Path $Docker.App
        $waited = 0
        while (-not $os -and $waited -lt 1200) {
            Start-Sleep -Seconds 5
            $waited += 5
            if ($waited -eq 30) {
                Write-Step "Still waiting. If Docker's window asks you to accept its terms, do that. Signing in is not needed."
            }
            $os = Get-DockerOs
        }
    }
    if (-not $os) {
        Stop-Setup "Docker Desktop did not start. Finish what Docker's window asks, then paste the line again."
    }
    if ($os -eq 'windows') {
        Stop-Setup 'Docker Desktop is set to Windows containers. In its menu by the clock choose "Switch to Linux containers", then paste the line again.'
    }
    $kernel = Invoke-Native 'docker' @('info', '--format', '{{.KernelVersion}}')
    if ($kernel.Code -ne 0 -or $kernel.Out -notmatch 'WSL2') {
        Stop-Setup "Docker Desktop is not using WSL 2. In Docker Desktop open Settings, General, switch on 'Use the WSL 2 based engine', then paste the line again."
    }
    # So Lumogis is back after a restart, when someone signs in.
    $shortcut = Join-Path (Get-StartupFolder) 'Docker Desktop.lnk'
    if (-not (Test-Path -LiteralPath $shortcut) -and -not (Test-DockerRunEntry)) {
        try {
            New-Shortcut -Path $shortcut -Target $Docker.App
        } catch {
            Write-Step 'Docker Desktop could not be set to start by itself. Start it yourself after a restart.'
        }
    }
}

# Step 6. A new .env has a new key, which cannot read the passwords saved in old data.
function Test-OldData {
    $volumes = Invoke-DockerQuery @('volume', 'ls', '-q', '--filter', 'label=com.docker.compose.project=lumogis')
    $projects = Invoke-DockerQuery @('compose', 'ls', '-a', '--format', 'json')
    $found = [bool]($volumes.Out -match '(?m)^[A-Za-z0-9][A-Za-z0-9_.-]*\s*$')
    $where = ''
    $list = ConvertFrom-Json $projects.Out
    foreach ($project in $list) {
        if ($project.Name -eq 'lumogis') {
            $found = $true
            $where = "`nThat install is here: $($project.ConfigFiles)"
        }
    }
    if ($found) {
        Stop-Setup "This computer already has Lumogis data from an earlier install, and the setup will not start a new one beside it. That data was not touched.$where`nUse that install, or see $(Get-GuideUrl 'deployment/upgrading.md#lumogis-data-from-an-earlier-install-on-windows')"
    }
}

# Before an unfinished install goes on: the containers Docker has for Lumogis must be this
# folder's. Another folder may have been finished since this one was cut off.
function Test-OtherInstall {
    param([string]$Folder)
    $projects = Invoke-DockerQuery @('compose', 'ls', '-a', '--format', 'json')
    $list = ConvertFrom-Json $projects.Out
    foreach ($project in $list) {
        if ($project.Name -ne 'lumogis') { continue }
        $files = "$($project.ConfigFiles)".Replace('\', '/').Split(',')
        foreach ($own in (@($Folder.Replace('\', '/')) + @(Get-HostDirCandidates -Folder $Folder))) {
            if ($files -contains "$own/docker-compose.yml") { return }
        }
        Stop-Setup "This computer already has Lumogis from another folder, so the setup stopped. That install was not touched.`nIt is here: $($project.ConfigFiles)`nSee $(Get-GuideUrl 'deployment/upgrading.md#lumogis-data-from-an-earlier-install-on-windows')"
    }
}

# Step 7.
function Set-DockerMemory {
    param($Facts, $Docker)
    $config = Join-Path $env:USERPROFILE '.wslconfig'
    $text = ''
    if (Test-Path -LiteralPath $config) { $text = Read-TextFile $config }
    $limit = Get-WslMemory -Text $text
    $gb = (Get-MemoryPlan -TotalGB $Facts.MemoryGB -CardMB $Facts.CardMB -CurrentLimitGB $limit).RaiseTo
    if ($gb -eq 0) { return }
    Write-Step ''
    if ($gb -eq 30) {
        Write-Step 'Windows gives Docker only half of the memory. For its local AI model Lumogis needs more.'
    } elseif ($null -eq $limit) {
        Write-Step 'Windows gives Docker only half of the memory, and Lumogis needs more.'
    } else {
        Write-Step 'Your WSL settings give Docker little memory, and Lumogis needs more.'
    }
    Write-Step "The setup can allow up to $gb GB. That is an upper limit: it is not all taken at once."
    Write-Step 'Other Linux windows and containers on this computer will stop for a moment.'
    if (-not (Read-Answer 'Allow it?')) {
        if ($gb -eq 30) {
            Write-Step 'Left as it is. Lumogis will have no local AI model; for chat, add an online AI key after the setup and allow online AI in the privacy settings.'
        } else {
            Write-Step 'Left as it is. Lumogis may be slow or stop.'
        }
        return
    }
    $backup = "$config.before-lumogis"
    if ((Test-Path -LiteralPath $config) -and -not (Test-Path -LiteralPath $backup)) {
        Copy-Item -LiteralPath $config -Destination $backup
    }
    Write-TextFile -Path $config -Text (Set-WslMemory -Text $text -GB $gb)
    $null = Invoke-Native 'docker' @('desktop', 'stop')  # older versions do not know this
    $null = Invoke-Native (Get-SystemProgram 'wsl.exe') @('--shutdown')
    Start-DockerDesktop -Docker $Docker
}

function Test-DatabaseVolume {
    $volumes = Invoke-DockerQuery @('volume', 'ls', '-q', '--filter', 'name=lumogis_postgres_data')
    return [bool]($volumes.Out -match '(?m)^lumogis_postgres_data\s*$')
}

# A folder the setup creates outside the user folder would be open to every account: close it.
function New-InstallFolder {
    param([string]$Folder)
    if (Test-Path -LiteralPath $Folder) { return }
    if (Test-InsideProfile -Folder $Folder) {
        New-Item -ItemType Directory -Path $Folder -Force | Out-Null
        return
    }
    $sid = Get-UserSid
    New-Item -ItemType Directory -Path $Folder -Force | Out-Null
    # The person, Windows itself and the administrators, by numbers that every language has.
    $rights = '(OI)(CI)F'
    $result = Invoke-Native (Get-SystemProgram 'icacls.exe') @($Folder, '/inheritance:r', '/grant:r', "*${sid}:$rights", "*S-1-5-18:$rights", "*S-1-5-32-544:$rights")
    if ($result.Code -ne 0) {
        Remove-Item -LiteralPath $Folder -Force -ErrorAction SilentlyContinue
        Stop-Setup ("The setup could not make $Folder private, so it stopped. Use a folder in your user folder, or try another one.`n" + (Get-LastLines $result.Text))
    }
    # So that the next run knows this folder is the setup's own.
    Write-TextFile -Path (Join-Path $Folder '.lumogis-setup') -Text "This install is not finished`n"
}

# Step 8: the release files and, on a first run, .env.
function Get-ReleaseFiles {
    param([string]$Folder, [bool]$WithCard)
    $envPath = Join-Path $Folder '.env'
    $marker = Join-Path $Folder '.lumogis-setup'
    $compose = Join-Path $Folder 'docker-compose.yml'
    $hasEnv = Test-Path -LiteralPath $envPath
    if (Test-DatabaseVolume) {
        # The database exists only once Lumogis was started. It must be this folder's.
        $startedHere = (Test-Path -LiteralPath $marker) -and ((Read-TextFile $marker) -match 'Lumogis was started from this folder')
        if (-not $hasEnv -or -not $startedHere) {
            Stop-Setup "This computer already has Lumogis data from another folder, so the setup stopped. That data was not touched.`nSee $(Get-GuideUrl 'deployment/upgrading.md#lumogis-data-from-an-earlier-install-on-windows')"
        }
        # Migrations may have run: the files stay the ones it was started with.
        if (-not (Test-Path -LiteralPath $compose)) {
            Stop-Setup "docker-compose.yml is missing from $Folder. See $(Get-GuideUrl 'deployment/upgrading.md#when-the-compose-file-changed')"
        }
        return
    }
    Write-Step 'Downloading the Lumogis files...'
    $base = $env:LUMOGIS_RELEASE_URL
    if (-not $base) { $base = 'https://github.com/lumogis/lumogis/releases/latest/download' }
    $names = @('docker-compose.yml', 'example.env')
    $envText = ''
    if ($hasEnv) { $envText = Read-TextFile $envPath }
    if ($WithCard -or "$(Get-EnvValue -Text $envText -Key 'COMPOSE_FILE')".Contains('docker-compose.gpu.yml')) {
        $names += 'docker-compose.gpu.yml'
    }
    New-InstallFolder -Folder $Folder
    $temp = New-TempFolder
    try {
        $sumsFile = Join-Path $temp 'SHA256SUMS'
        Save-Url -Url "$base/SHA256SUMS" -File $sumsFile
        $sums = Read-TextFile $sumsFile
        foreach ($name in $names) {
            $file = Join-Path $temp $name
            Save-Url -Url "$base/$name" -File $file
            $hash = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
            $pattern = '(?mi)^' + $hash + '[ \t]+\*?' + [regex]::Escape($name) + '\r?$'
            if ($sums -notmatch $pattern) {
                Stop-Setup "The download of $name does not match its checksum, so nothing was copied. Paste the line again to try once more."
            }
        }
        $backup = "$compose.before-lumogis-setup"
        if ((Test-Path -LiteralPath $compose) -and -not $hasEnv -and -not (Test-Path -LiteralPath $marker) -and -not (Test-Path -LiteralPath $backup)) {
            Copy-Item -LiteralPath $compose -Destination $backup
        }
        foreach ($name in $names) {
            if ($name -ne 'example.env') {
                Copy-Item -LiteralPath (Join-Path $temp $name) -Destination (Join-Path $Folder $name) -Force
            }
        }
        if (-not $hasEnv) {
            Write-TextFile -Path $marker -Text "This install is not finished`n"
            $text = Read-TextFile (Join-Path $temp 'example.env')
            $text = Set-EnvLine -Text $text -Key 'COMPOSE_PATH_SEPARATOR' -Value ':'
            $text = Set-EnvLine -Text $text -Key 'INGEST_PATHS_WATCH_MODE' -Value 'poll'
            $new = Join-Path $Folder '.env.lumogis-new'
            Write-TextFile -Path $new -Text $text
            [IO.File]::Move($new, $envPath)  # fails rather than replace a .env
        }
    } finally {
        Remove-Item -LiteralPath $temp -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function Get-Images {
    $arguments = @('compose', 'pull')
    if (Test-DatabaseVolume) { $arguments += @('--policy', 'missing') }
    Write-Step 'Downloading Lumogis. This is large and can take an hour on a slow connection.'
    # Not captured, so that Docker can draw its own progress.
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = $null
    & docker @arguments
    if ($global:LASTEXITCODE -ne 0) {
        Stop-Setup 'The download did not finish. Paste the line again to carry on.'
    }
}

# Step 9: the path under which Docker sees this folder, tried with the real container.
function Find-HostDir {
    param([string]$Folder)
    Write-Step 'Checking that Docker can reach the folder...'
    $before = $env:LUMOGIS_HOST_DIR
    $found = $null
    $last = ''
    try {
        foreach ($candidate in (Get-HostDirCandidates -Folder $Folder)) {
            $env:LUMOGIS_HOST_DIR = $candidate
            $result = Invoke-Native 'docker' @('compose', 'run', '--rm', '--no-deps', '-T', '--entrypoint', 'test', 'stack-control', '-f', "$candidate/docker-compose.yml")
            if ($result.Code -eq 0) { $found = $candidate; break }
            $last = $result.Text
        }
    } finally {
        $env:LUMOGIS_HOST_DIR = $before
    }
    if (-not $found) {
        Stop-Setup ("Docker cannot use this folder the way Lumogis needs. Lumogis was not started. You can install it through Ubuntu instead: $(Get-GuideUrl 'deployment/quickstart.md#windows-the-ubuntu-way')`n" + (Get-LastLines $last))
    }
    $envPath = Join-Path $Folder '.env'
    Write-TextFile -Path $envPath -Text (Set-EnvLine -Text (Read-TextFile $envPath) -Key 'LUMOGIS_HOST_DIR' -Value $found)
}

function Get-UsedPorts {
    $used = @(Get-ListeningPorts)
    # Binding also finds ports that Windows has reserved for itself. Without listening,
    # so that Windows Firewall does not ask about PowerShell.
    foreach ($port in @(80, 443, 8088, 8448, 8089, 8449) + @(8000..8003) + @(6334..6337)) {
        $socket = New-Object Net.Sockets.Socket([Net.Sockets.AddressFamily]::InterNetwork, [Net.Sockets.SocketType]::Stream, [Net.Sockets.ProtocolType]::Tcp)
        try {
            $socket.ExclusiveAddressUse = $true
            $socket.Bind((New-Object Net.IPEndPoint([Net.IPAddress]::Any, $port)))
        } catch {
            $used += $port
        } finally {
            $socket.Close()
        }
    }
    # The secure port is published for UDP too (HTTP/3). Only asked, not bound: a bound UDP
    # port is open at once, and Windows Firewall could ask about PowerShell.
    $used += @(Get-UdpPorts | Where-Object { @(443, 8448, 8449) -contains $_ })
    return $used
}

# Step 10.
function Set-PortsAndCard {
    param([string]$Folder, [int]$CardMB)
    # A cut-off run must not see its own ports as taken. Data volumes are kept.
    $down = Invoke-Native 'docker' @('compose', 'down')
    if ($down.Code -ne 0) {
        Stop-Setup ("Docker could not stop what an earlier run had started. Paste the line again.`n" + (Get-LastLines $down.Text))
    }
    $ports = Get-FreePorts -Used (Get-UsedPorts)
    if (-not $ports) {
        Stop-Setup "The ports Lumogis needs are all in use. Close other web servers, then paste the line again. See $(Get-GuideUrl 'deployment/quickstart.md#common-errors')"
    }
    $envPath = Join-Path $Folder '.env'
    $text = Read-TextFile $envPath
    $text = Set-EnvLine -Text $text -Key 'CADDY_HTTP_HOST_PORT' -Value "$($ports.Web)"
    $text = Set-EnvLine -Text $text -Key 'CADDY_HTTPS_HOST_PORT' -Value "$($ports.WebTls)"
    $text = Set-EnvLine -Text $text -Key 'ORCHESTRATOR_HOST_PORT' -Value "$($ports.Core)"
    $text = Set-EnvLine -Text $text -Key 'QDRANT_HOST_PORT' -Value "$($ports.Qdrant)"
    Write-TextFile -Path $envPath -Text $text
    if ($CardMB -gt 0 -and $null -eq (Get-EnvValue -Text $text -Key 'COMPOSE_FILE')) {
        Write-Step 'Checking the graphics card...'
        $check = Invoke-Native 'docker' @('compose', '-f', 'docker-compose.yml', '-f', 'docker-compose.gpu.yml', 'run', '--rm', '--no-deps', '-T', '--entrypoint', 'nvidia-smi', 'ollama')
        if ($check.Code -eq 0) {
            $text = Set-EnvLine -Text $text -Key 'COMPOSE_FILE' -Value 'docker-compose.yml:docker-compose.gpu.yml'
            Write-TextFile -Path $envPath -Text $text
        } else {
            Write-Step "Docker cannot use the graphics card, so Lumogis starts without it and has no local AI model. See $(Get-GuideUrl 'guides/gpu-setup.md#windows-nvidia-with-wsl-2')"
        }
    }
}

function Wait-ForPage {
    param([string]$Url)
    Write-Step 'Waiting for Lumogis to answer...'
    for ($waited = 0; $waited -lt 900; $waited += 5) {
        if (Test-Page -Url $Url) { return $true }
        Start-Sleep -Seconds 5
    }
    return $false
}

function Get-PageUrl {
    param([string]$Port)
    if (-not $Port -or $Port -eq '80') { return 'http://localhost/' }
    return "http://localhost:$Port/"
}

function Show-Page {
    param([string]$Url)
    if (Wait-ForPage -Url $Url) {
        Open-Url -Url $Url
        Write-Step "Lumogis is running: $Url"
    } else {
        Write-Step "Lumogis is still starting. Look at $Url in a while. If it stays away, see $(Get-GuideUrl 'guides/troubleshooting.md#lumogis-web-doesnt-open')"
    }
}

# Step 11.
function Start-Lumogis {
    param([string]$Folder)
    $marker = Join-Path $Folder '.lumogis-setup'
    Write-TextFile -Path $marker -Text "This install is not finished`nLumogis was started from this folder`n"
    Write-Step 'Starting Lumogis...'
    $up = Invoke-Native 'docker' @('compose', 'up', '-d') -Show
    if ($up.Code -ne 0) {
        Stop-Setup ("Lumogis did not start. Paste the line again to carry on. See $(Get-GuideUrl 'guides/troubleshooting.md')`n" + (Get-LastLines $up.Text))
    }
    Remove-Item -LiteralPath $marker -Force
    $port = Get-EnvValue -Text (Read-TextFile (Join-Path $Folder '.env')) -Key 'CADDY_HTTP_HOST_PORT'
    $url = Get-PageUrl -Port $port
    Show-Page -Url $url
    try {
        Write-TextFile -Path (Join-Path (Get-DesktopFolder) 'Lumogis.url') -Text "[InternetShortcut]`r`nURL=$url`r`n"
        Write-Step 'There is a Lumogis shortcut on your desktop.'
    } catch {
        Write-Step "Bookmark $url to open Lumogis later."
    }
    $address = Get-LanAddress
    if (-not $address) { $address = "this computer's network address" }
    $phone = "http://$address/"
    if ($port -and $port -ne '80') { $phone = "http://${address}:$port/" }
    Write-Step ''
    Write-Step 'Next:'
    Write-Step '  1. Create the admin account now. Until you do, anyone who can reach this computer can create it.'
    Write-Step '  2. The AI models are still downloading. The page shows how far they are.'
    Write-Step "  3. Keep a copy of the file $(Join-Path $Folder '.env'). It holds the key for your saved passwords."
    Write-Step "  4. Phones at home open $phone. If Windows asks whether Docker may use the network, allow it. If Windows marks your network as Public, it blocks them."
    Write-Step '  5. After a restart, Lumogis comes back when someone signs in to Windows.'
}

# The whole run on a new or unfinished install.
function Install-New {
    param([string]$Folder)
    $facts = Test-Computer -Folder $Folder
    Confirm-Plan -Facts $facts -Folder $Folder
    Install-Wsl -Facts $facts
    $docker = Install-DockerDesktop
    Add-DockerToPath -Docker $docker
    Start-DockerDesktop -Docker $docker
    if (-not (Test-Path -LiteralPath (Join-Path $Folder '.env'))) { Test-OldData } else { Test-OtherInstall -Folder $Folder }
    Set-DockerMemory -Facts $facts -Docker $docker
    Get-ReleaseFiles -Folder $Folder -WithCard ($facts.CardMB -gt 0)
    Push-Location -LiteralPath $Folder
    try {
        Get-Images
        Find-HostDir -Folder $Folder
        Set-PortsAndCard -Folder $Folder -CardMB $facts.CardMB
        Start-Lumogis -Folder $Folder
    } finally {
        Pop-Location
    }
}

# A finished install: start what is there. Nothing is downloaded or written in the folder,
# and `start` never makes a container anew, so nothing is updated.
function Start-Existing {
    param([string]$Folder)
    Write-Step "Lumogis is already installed in $Folder. Starting it..."
    $docker = Find-DockerDesktop
    if (-not $docker) {
        Stop-Setup "Docker Desktop was not found. See $(Get-GuideUrl 'deployment/upgrading.md#after-docker-was-reset-or-on-a-new-computer-windows')"
    }
    Add-DockerToPath -Docker $docker
    Start-DockerDesktop -Docker $docker
    $text = Read-TextFile (Join-Path $Folder '.env')
    $hostDir = Get-EnvValue -Text $text -Key 'LUMOGIS_HOST_DIR'
    if (-not $hostDir -or (Get-HostDirCandidates -Folder $Folder) -notcontains $hostDir) {
        Stop-Setup "This folder was moved or copied, or Lumogis was installed another way, so the setup leaves it alone. See $(Get-GuideUrl 'deployment/upgrading.md#a-moved-or-copied-folder-on-windows')"
    }
    $updater = Invoke-DockerQuery @('ps', '-q', '--filter', 'label=lumogis.updater=1')
    if ($updater.Out -match '(?m)^[0-9a-f]{12,}') {
        Stop-Setup 'Lumogis is updating. Wait a few minutes, and look at the page again.'
    }
    if (Test-Path -LiteralPath (Join-Path (Join-Path $Folder '.lumogis-state') 'update-in-progress')) {
        Stop-Setup "The last update did not finish. See $(Get-GuideUrl 'deployment/upgrading.md#if-the-update-did-not-finish')"
    }
    Push-Location -LiteralPath $Folder
    try {
        $containers = Invoke-DockerQuery @('compose', 'ps', '-a', '-q')
        if ($containers.Out -notmatch '(?m)^[0-9a-f]{12,}') {
            Stop-Setup "Docker has no Lumogis containers for this folder. Was Docker reset, or is this a new computer? See $(Get-GuideUrl 'deployment/upgrading.md#after-docker-was-reset-or-on-a-new-computer-windows')"
        }
        $start = Invoke-Native 'docker' @('compose', 'start') -Show
        if ($start.Code -ne 0) {
            Stop-Setup ("Lumogis did not start. See $(Get-GuideUrl 'guides/troubleshooting.md')`n" + (Get-LastLines $start.Text))
        }
        Show-Page -Url (Get-PageUrl -Port (Get-EnvValue -Text $text -Key 'CADDY_HTTP_HOST_PORT'))
        Write-Step 'To update Lumogis, use Settings, Health and backups.'
    } finally {
        Pop-Location
    }
}

function Install-Lumogis {
    # First, with nothing but plain PowerShell: a locked-down window cannot do the rest.
    if ((Get-LanguageMode) -ne 'FullLanguage') {
        Write-Host 'This PowerShell is locked down (by your computer''s administrator), so the setup cannot run here.'
        return
    }
    # Set here, inside a function, so the person's window keeps its own.
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    $wslUtf8 = $env:WSL_UTF8
    # A variable of this window beats .env, so a COMPOSE_PROJECT_NAME left from other work
    # would make `docker compose down` stop another install. Put back at the end.
    $kept = @{}
    foreach ($name in @([Environment]::GetEnvironmentVariables().Keys | Where-Object { $_ -like 'COMPOSE_*' -or $_ -eq 'LUMOGIS_HOST_DIR' })) {
        $kept[$name] = [Environment]::GetEnvironmentVariable($name)
    }
    $protocol = [Net.ServicePointManager]::SecurityProtocol
    try {
        $env:WSL_UTF8 = '1'
        foreach ($name in $kept.Keys) { Remove-Item -LiteralPath "Env:$name" }
        # Windows PowerShell 5.1 does not always use it by itself.
        [Net.ServicePointManager]::SecurityProtocol = $protocol -bor [Net.SecurityProtocolType]::Tls12
        Test-PowerShell
        $folder = Get-InstallFolder
        $finished = (Test-Path -LiteralPath (Join-Path $folder '.env')) -and -not (Test-Path -LiteralPath (Join-Path $folder '.lumogis-setup'))
        if ($finished) {
            Start-Existing -Folder $folder
        } else {
            Install-New -Folder $folder
        }
    } catch {
        Write-Host ''
        if ($_.Exception.Data -and $_.Exception.Data['LumogisStop']) {
            Write-Host $_.Exception.Message -ForegroundColor Yellow
        } else {
            Write-Host "Something unexpected went wrong: $($_.Exception.Message)" -ForegroundColor Yellow
            Write-Host "See $(Get-GuideUrl 'guides/troubleshooting.md#windows-docker-desktop-or-wsl-problems')"
        }
    } finally {
        $env:WSL_UTF8 = $wslUtf8
        foreach ($name in $kept.Keys) { [Environment]::SetEnvironmentVariable($name, $kept[$name]) }
        [Net.ServicePointManager]::SecurityProtocol = $protocol
    }
}

if ($env:LUMOGIS_SETUP_NO_RUN -ne '1') { Install-Lumogis }
