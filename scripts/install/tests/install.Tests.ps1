# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
#
# Pester 5 tests for scripts/install/install.ps1. ASCII only, so that Windows PowerShell 5.1
# reads this file as written.
#
#   Invoke-Pester -Path scripts/install/tests
#
# The decisions and the steps run everywhere: what only Windows has is replaced. The whole
# runs need a Unix shell for their stand-in for docker, so they are skipped on Windows.

BeforeDiscovery {
    $onWindows = $env:OS -eq 'Windows_NT'
}

BeforeAll {
    $script:Setup = Join-Path (Split-Path -Parent $PSScriptRoot) 'install.ps1'
    $script:Repo = Split-Path -Parent (Split-Path -Parent (Split-Path -Parent $PSScriptRoot))
    $env:LUMOGIS_SETUP_NO_RUN = '1'
    . $script:Setup

    $script:Ue = [string][char]0x00FC
    $script:Dash = [string][char]0x2013

    function New-Facts {
        param([double]$MemoryGB = 31.8, [bool]$Hypervisor = $true, [bool]$Firmware = $true)
        New-Object PSObject -Property @{
            Build = 22631; ProductType = 1; Is64BitOS = $true; Is64BitProcess = $true; Arch = 'AMD64'
            MemoryGB = $MemoryGB; HypervisorPresent = $Hypervisor; FirmwareVirtualisation = $Firmware
        }
    }

    function Get-Stop {
        param([scriptblock]$Action)
        try { & $Action | Out-Null } catch {
            if ($_.Exception.Data['LumogisStop']) { return $_.Exception.Message }
            throw
        }
        return $null
    }
}

Describe 'Get-WindowsProblem' {
    It 'accepts build <Build>' -ForEach @(
        @{ Build = 19045 }, @{ Build = 22631 }, @{ Build = 26100 }
    ) {
        Get-WindowsProblem -Build $Build -ProductType 1 -Is64BitOS $true -Arch 'AMD64' | Should -BeNullOrEmpty
    }
    It 'refuses <Name>' -ForEach @(
        @{ Name = 'build 19044'; Build = 19044; Type = 1; Is64 = $true; Arch = 'AMD64'; Like = '*too old*' }
        @{ Name = 'build 22000'; Build = 22000; Type = 1; Is64 = $true; Arch = 'AMD64'; Like = '*23H2*' }
        @{ Name = 'build 22630'; Build = 22630; Type = 1; Is64 = $true; Arch = 'AMD64'; Like = '*23H2*' }
        @{ Name = 'a server'; Build = 26100; Type = 3; Is64 = $true; Arch = 'AMD64'; Like = '*Server*' }
        @{ Name = 'a domain controller'; Build = 26100; Type = 2; Is64 = $true; Arch = 'AMD64'; Like = '*Server*' }
        @{ Name = 'ARM'; Build = 26100; Type = 1; Is64 = $true; Arch = 'ARM64'; Like = '*ARM*' }
        @{ Name = '32-bit'; Build = 19045; Type = 1; Is64 = $false; Arch = 'x86'; Like = '*64-bit*' }
    ) {
        Get-WindowsProblem -Build $Build -ProductType $Type -Is64BitOS $Is64 -Arch $Arch | Should -BeLike $Like
    }
}

Describe 'Get-HostDirCandidates' {
    It 'gives the three paths for a user folder' {
        @(Get-HostDirCandidates -Folder 'C:\Users\Anna\Lumogis') | Should -Be @(
            '/run/desktop/mnt/host/c/Users/Anna/Lumogis'
            '/host_mnt/c/Users/Anna/Lumogis'
            '/mnt/host/c/Users/Anna/Lumogis'
        )
    }
    It 'lowers only the drive letter' {
        @(Get-HostDirCandidates -Folder 'd:\My Stuff\LUMOGIS\')[1] | Should -BeExactly '/host_mnt/d/My Stuff/LUMOGIS'
        @(Get-HostDirCandidates -Folder 'D:\Lumogis')[0] | Should -BeExactly '/run/desktop/mnt/host/d/Lumogis'
    }
}

Describe 'Get-FolderProblem' {
    BeforeAll { $script:oneDrive = $env:OneDrive; $env:OneDrive = 'C:\Users\Anna\OneDrive' }
    AfterAll { $env:OneDrive = $script:oneDrive }

    It 'accepts <Folder>' -ForEach @(
        @{ Folder = 'C:\Users\Anna\Lumogis' }
        @{ Folder = 'D:\Lumogis' }
        @{ Folder = 'C:\Users\Anna Maria\a.b_c@d+e-f\Lumogis' }
        @{ Folder = 'C:\Users\Anna\OneDriveNot' }
    ) {
        Get-FolderProblem -Folder $Folder | Should -BeNullOrEmpty
    }
    It 'accepts letters of any alphabet' {
        Get-FolderProblem -Folder "C:\Users\J$([char]0x00F6)rg\Lumogis" | Should -BeNullOrEmpty
        Get-FolderProblem -Folder "C:\Users\$([char]0x0410)\Lumogis" | Should -BeNullOrEmpty
    }
    It 'refuses <Folder>' -ForEach @(
        @{ Folder = '\\nas\share\Lumogis' }
        @{ Folder = 'Lumogis' }
        @{ Folder = 'C:\' }
        @{ Folder = 'C:\Users\Anna\OneDrive' }
        @{ Folder = 'C:\Users\Anna\onedrive\Lumogis' }
        @{ Folder = "C:\Users\O'Brien\Lumogis" }
        @{ Folder = 'C:\Users\a,b\Lumogis' }
        @{ Folder = 'C:\a:b' }
        @{ Folder = 'C:\Users\a$b' }
        @{ Folder = 'C:\Users\Anna\..\Lumogis' }
    ) {
        Get-FolderProblem -Folder $Folder | Should -Not -BeNullOrEmpty
    }
}

Describe 'Set-EnvLine and Get-EnvValue' {
    It 'replaces the first line, drops later ones and keeps the line ends' {
        Set-EnvLine -Text "A=1`r`n# K=x`r`nK=old`r`nB=2`r`nK=again`r`n" -Key 'K' -Value 'new' |
            Should -BeExactly "A=1`r`n# K=x`r`nK=new`r`nB=2`r`n"
    }
    It 'appends, also after a last line without an end' {
        Set-EnvLine -Text "A=1" -Key 'K' -Value 'v' | Should -BeExactly "A=1`nK=v`n"
        Set-EnvLine -Text '' -Key 'K' -Value 'v' | Should -BeExactly "K=v`n"
    }
    It 'does not take a longer name for the key' {
        Set-EnvLine -Text "KEY_TWO=1`n" -Key 'KEY' -Value '2' | Should -BeExactly "KEY_TWO=1`nKEY=2`n"
    }
    It 'refuses a value with a line break' {
        { Set-EnvLine -Text '' -Key 'K' -Value "a`nAUTH_SECRET=b" } | Should -Throw
    }
    It 'reads what Compose reads' {
        Get-EnvValue -Text "# K=no`nK=1`nK = `"2`" `n" -Key 'K' | Should -BeExactly '2'
        Get-EnvValue -Text "# K=no`n" -Key 'K' | Should -BeNullOrEmpty
    }
    It 'changes only its own line in the real example.env (<Name>), without a byte order mark' -ForEach @(
        @{ Name = 'LF'; Eol = "`n" }, @{ Name = 'a CRLF copy'; Eol = "`r`n" }
    ) {
        $path = Join-Path (Join-Path (Join-Path $script:Repo 'docker') 'release') 'example.env'
        $before = (Read-TextFile $path).Replace("`r`n", "`n").Replace("`n", $Eol)
        $after = Set-EnvLine -Text $before -Key 'COMPOSE_PATH_SEPARATOR' -Value ':'
        $after | Should -BeExactly ($before + "COMPOSE_PATH_SEPARATOR=:$Eol")
        $copy = Join-Path $TestDrive 'example.env'
        Write-TextFile -Path $copy -Text $after
        [IO.File]::ReadAllBytes($copy)[0] | Should -Be ([byte][char]'#')
    }
    It 'keeps umlauts and dashes through reading and writing' {
        $path = Join-Path $TestDrive 'umlaut.env'
        $text = "# K$($script:Ue)che $($script:Dash) Haus`nTZ=Europe/Z$($script:Ue)rich`n"
        [IO.File]::WriteAllText($path, $text, (New-Object Text.UTF8Encoding($false)))
        $before = [IO.File]::ReadAllBytes($path)
        Write-TextFile -Path $path -Text (Set-EnvLine -Text (Read-TextFile $path) -Key 'A' -Value '1')
        $after = [IO.File]::ReadAllBytes($path)
        [Convert]::ToBase64String($after[0..($before.Length - 1)]) | Should -Be ([Convert]::ToBase64String($before))
    }
    It 'reads the project name the old-data check looks for' {
        $path = Join-Path (Join-Path (Join-Path $script:Repo 'docker') 'release') 'example.env'
        $name = Get-EnvValue -Text (Read-TextFile $path) -Key 'COMPOSE_PROJECT_NAME'
        $name | Should -BeExactly 'lumogis'
        (Read-TextFile $script:Setup) | Should -Match "label=com\.docker\.compose\.project=$name'"
    }
}

Describe 'Set-WslMemory and Get-WslMemory' {
    It '<Name>' -ForEach @(
        @{ Name = 'writes an empty file'; Text = ''; Expected = "[wsl2]`r`nmemory=30GB`r`n" }
        @{ Name = 'adds the section after another'; Text = "[experimental]`r`na=1`r`n"; Expected = "[experimental]`r`na=1`r`n[wsl2]`r`nmemory=30GB`r`n" }
        @{ Name = 'leaves memory in another section'; Text = "[other]`nmemory=1GB`n[wsl2]`nswap=0`n"; Expected = "[other]`nmemory=1GB`n[wsl2]`nmemory=30GB`nswap=0`n" }
        @{ Name = 'replaces and keeps a comment'; Text = "[wsl2]`r`n# mine`r`nmemory=8GB`r`nprocessors=4`r`n"; Expected = "[wsl2]`r`n# mine`r`nmemory=30GB`r`nprocessors=4`r`n" }
        @{ Name = 'ends a last line first'; Text = "[wsl2]"; Expected = "[wsl2]`r`nmemory=30GB`r`n" }
    ) {
        Set-WslMemory -Text $Text -GB 30 | Should -BeExactly $Expected
    }
    It 'reads <Name>' -ForEach @(
        @{ Name = 'GB'; Text = "[wsl2]`r`nmemory=8GB`r`n"; GB = 8 }
        @{ Name = 'MB'; Text = "[wsl2]`nmemory = 8192MB # note`n"; GB = 8 }
        @{ Name = 'plain bytes'; Text = "[wsl2]`nmemory=8589934592`n"; GB = 8 }
    ) {
        Get-WslMemory -Text $Text | Should -Be $GB
    }
    It 'finds none in <Text>' -ForEach @(
        @{ Text = '' }
        @{ Text = "[other]`nmemory=8GB`n" }
        @{ Text = "[wsl2]`n# memory=8GB`n" }
    ) {
        Get-WslMemory -Text $Text | Should -BeNullOrEmpty
    }
}

Describe 'Get-MemoryPlan' {
    It 'raises to <Raise> (low <Low>, no model <NoModel>) at <Total> GB with <Card> MB and limit <Limit>' -ForEach @(
        @{ Total = 15.8; Card = 12288; Limit = $null; Low = $false; NoModel = $true; Raise = 0 }
        @{ Total = 15.8; Card = 0; Limit = $null; Low = $false; NoModel = $true; Raise = 0 }
        @{ Total = 16; Card = 0; Limit = $null; Low = $false; NoModel = $true; Raise = 0 }
        @{ Total = 13.8; Card = 12288; Limit = $null; Low = $true; NoModel = $true; Raise = 8 }
        @{ Total = 7.8; Card = 0; Limit = $null; Low = $true; NoModel = $true; Raise = 5 }
        @{ Total = 8; Card = 0; Limit = $null; Low = $true; NoModel = $true; Raise = 6 }
        @{ Total = 7.8; Card = 0; Limit = 4; Low = $true; NoModel = $true; Raise = 5 }
        @{ Total = 7.8; Card = 0; Limit = 5; Low = $true; NoModel = $true; Raise = 0 }
        @{ Total = 7.8; Card = 0; Limit = 6; Low = $true; NoModel = $true; Raise = 0 }
        @{ Total = 9.8; Card = 0; Limit = $null; Low = $true; NoModel = $true; Raise = 7 }
        @{ Total = 11.8; Card = 0; Limit = $null; Low = $true; NoModel = $true; Raise = 8 }
        @{ Total = 15.8; Card = 0; Limit = 8; Low = $false; NoModel = $true; Raise = 0 }
        @{ Total = 31.8; Card = 0; Limit = 4; Low = $false; NoModel = $true; Raise = 8 }
        @{ Total = 31.8; Card = 12288; Limit = $null; Low = $false; NoModel = $false; Raise = 30 }
        @{ Total = 31; Card = 7900; Limit = $null; Low = $false; NoModel = $false; Raise = 30 }
        @{ Total = 30.9; Card = 12288; Limit = $null; Low = $false; NoModel = $true; Raise = 0 }
        @{ Total = 31.8; Card = 7899; Limit = $null; Low = $false; NoModel = $true; Raise = 0 }
        @{ Total = 31.8; Card = 12288; Limit = 30; Low = $false; NoModel = $false; Raise = 0 }
        @{ Total = 31.8; Card = 12288; Limit = 16; Low = $false; NoModel = $false; Raise = 30 }
        @{ Total = 63.8; Card = 12288; Limit = $null; Low = $false; NoModel = $false; Raise = 0 }
        @{ Total = 63.8; Card = 12288; Limit = 8; Low = $false; NoModel = $false; Raise = 30 }
    ) {
        $plan = Get-MemoryPlan -TotalGB $Total -CardMB $Card -CurrentLimitGB $Limit
        $plan.RaiseTo | Should -Be $Raise
        $plan.LowMemory | Should -Be $Low
        $plan.NoModel | Should -Be $NoModel
    }
}

Describe 'Get-CardFromSmi' {
    It 'takes the biggest card' {
        $card = Get-CardFromSmi -Text "NVIDIA T400, 4096`r`nNVIDIA GeForce RTX 3060, 12288`r`n"
        $card.Name | Should -Be 'NVIDIA GeForce RTX 3060'
        $card.MB | Should -Be 12288
    }
    It 'finds none in <Text>' -ForEach @(
        @{ Text = '' }
        @{ Text = 'NVIDIA-SMI has failed because it could not communicate with the NVIDIA driver.' }
    ) {
        Get-CardFromSmi -Text $Text | Should -BeNullOrEmpty
    }
}

Describe 'Get-FreePorts' {
    It 'gives <Expected> when <Used> are used' -ForEach @(
        @{ Used = @(); Expected = '80 443 8000 6334' }
        @{ Used = @(443); Expected = '8088 8448 8000 6334' }
        @{ Used = @(80, 8448, 8000, 6334, 6335); Expected = '8089 8449 8001 6336' }
    ) {
        $p = Get-FreePorts -Used $Used
        "$($p.Web) $($p.WebTls) $($p.Core) $($p.Qdrant)" | Should -Be $Expected
    }
    It 'gives nothing when a group is full' -ForEach @(
        @{ Used = @(80, 8088, 8089) }, @{ Used = @(8000, 8001, 8002, 8003) }, @{ Used = @(6334, 6335, 6336, 6337) }
    ) {
        Get-FreePorts -Used $Used | Should -BeNullOrEmpty
    }
}

Describe 'Test-DockerSigner' {
    It 'accepts <Subject>' -ForEach @(
        @{ Subject = 'CN=Docker Inc, O=Docker Inc, L=Palo Alto, S=California, C=US' }
        @{ Subject = 'CN=x, O=Docker Inc., C=US' }
        @{ Subject = 'O="Docker Inc.", C=US' }
    ) {
        Test-DockerSigner -Subject $Subject | Should -BeTrue
    }
    It 'refuses <Subject>' -ForEach @(
        @{ Subject = 'CN=Docker Inc, O=Evil Ltd, C=US' }
        @{ Subject = 'O=Docker Incorporated Fakes, C=US' }
        @{ Subject = 'O=Not Docker Inc, C=US' }
        @{ Subject = '' }
    ) {
        Test-DockerSigner -Subject $Subject | Should -BeFalse
    }
}

Describe 'Invoke-Native' {
    It 'keeps the result, the output and the error output of a real program apart' {
        $self = (Get-Process -Id $PID).Path
        $r = Invoke-Native $self @('-NoProfile', '-Command', "[Console]::Out.WriteLine('out'); [Console]::Error.WriteLine('err'); exit 3")
        $r.Code | Should -Be 3
        $r.Out | Should -Match 'out'
        $r.Out | Should -Not -Match 'err'
        $r.Text | Should -Match 'err'
    }
    It 'answers for a program that is not there, instead of failing' {
        (Invoke-Native 'no-such-program-lumogis' @()).Code | Should -Not -Be 0
    }
}

Describe 'The computer check' {
    BeforeAll {
        $script:before = @{ A = $env:LOCALAPPDATA; O = $env:OneDrive }
        $env:OneDrive = $null
    }
    AfterAll { $env:LOCALAPPDATA = $script:before.A; $env:OneDrive = $script:before.O }
    BeforeEach {
        Mock Write-Host {}
        Mock Get-ComputerFacts { New-Facts }
        Mock Get-SmiText { '' }
        Mock Get-FreeGB { 100 }
        Mock Read-Host { '' }
    }
    It 'passes a good computer without a question' {
        (Test-Computer -Folder 'C:\Users\Anna\Lumogis').CardMB | Should -Be 0
        Should -Invoke Read-Host -Times 0
    }
    It 'stops under 7.5 GB of memory' {
        Mock Get-ComputerFacts { New-Facts -MemoryGB 5.9 }
        Get-Stop { Test-Computer -Folder 'C:\L' } | Should -BeLike '*8 GB*'
    }
    It 'warns about a small computer and stops on no' {
        Mock Get-ComputerFacts { New-Facts -MemoryGB 7.8 }
        Mock Read-Host { 'n' }
        Get-Stop { Test-Computer -Folder 'C:\L' } | Should -BeLike '*Nothing was changed*'
    }
    It 'tells a computer of <Memory> GB with <Card> MB that it gets no local model, without a question' -ForEach @(
        @{ Memory = 15.8; Card = 12288 }
        @{ Memory = 31.8; Card = 0 }
    ) {
        Mock Get-ComputerFacts { New-Facts -MemoryGB $Memory }
        Mock Get-SmiText { if ($Card) { "NVIDIA GeForce RTX 3060, $Card" } else { '' } }
        Mock Write-Step { }
        $null = Test-Computer -Folder 'C:\L'
        Should -Invoke Write-Step -ParameterFilter { $Message -like "*can't run Lumogis's local AI model*" }
        Should -Invoke Read-Host -Times 0
    }
    It 'says nothing about the model to a computer of 32 GB with a good card' {
        Mock Get-SmiText { 'NVIDIA GeForce RTX 3060, 12288' }
        Mock Write-Step { }
        $null = Test-Computer -Folder 'C:\L'
        Should -Invoke Write-Step -Times 0 -ParameterFilter { $Message -like '*local AI model*' }
    }
    It 'stops under 5 GB of disk without asking' {
        Mock Get-FreeGB { 4 }
        Get-Stop { Test-Computer -Folder 'C:\L' } | Should -BeLike '*5 GB*'
        Should -Invoke Read-Host -Times 0
    }
    It 'asks at 6 GB and goes on on yes' {
        Mock Get-FreeGB { 6 }
        Test-Computer -Folder 'C:\L' | Should -Not -BeNullOrEmpty
        Should -Invoke Read-Host -Times 1
    }
    It 'refuses the 32-bit PowerShell' {
        Mock Get-ComputerFacts { $f = New-Facts; $f.Is64BitProcess = $false; $f }
        Get-Stop { Test-Computer -Folder 'C:\L' } | Should -BeLike '*(x86)*'
    }
    It 'names LUMOGIS_DIR for a folder it cannot use' {
        Get-Stop { Test-Computer -Folder '\\nas\x' } | Should -BeLike '*LUMOGIS_DIR*'
    }
    It 'refuses an administrator window' {
        Mock Test-Administrator { $true }
        Get-Stop { Test-PowerShell } | Should -BeLike '*ordinary PowerShell window*'
    }
}

Describe 'WSL' {
    BeforeEach {
        Mock Write-Host {}
        Mock Get-WslVersion { $null }
        Mock Start-Elevated { 0 }
        Mock Get-SystemProgram { "C:\Windows\system32\$Name" }
        $script:started = New-Object 'System.Collections.Generic.List[string]'
    }
    It 'does nothing when WSL is ready' {
        Mock Get-WslVersion { [version]'2.1.5' }
        Install-Wsl -Facts (New-Facts)
        Should -Invoke Start-Elevated -Times 0
    }
    It 'installs and asks for a restart, for code <Code>' -ForEach @(@{ Code = 0 }, @{ Code = 3010 }) {
        Mock Start-Elevated { $Code }
        Get-Stop { Install-Wsl -Facts (New-Facts) } | Should -BeLike 'Restart Windows*'
        Should -Invoke Start-Elevated -Times 1 -ParameterFilter { $File -eq 'C:\Windows\system32\wsl.exe' -and $Arguments -eq '--install --no-distribution' }
    }
    It 'switches the Windows feature on when only that is off' {
        Mock Get-WslVersion { [version]'2.3.0' }
        Get-Stop { Install-Wsl -Facts (New-Facts -Hypervisor $false) } | Should -BeLike 'Restart Windows*'
        Should -Invoke Start-Elevated -ParameterFilter { $Arguments -like '--install*' }
    }
    It 'only updates an old WSL' {
        Mock Get-WslVersion { [version]'2.0.9' }
        Get-Stop { Install-Wsl -Facts (New-Facts) } | Should -BeLike 'Restart Windows*'
        Should -Invoke Start-Elevated -ParameterFilter { $Arguments -eq '--update' }
    }
    It 'updates an older WSL once and tries again' {
        Mock Start-Elevated { $script:started.Add($Arguments); if ($script:started.Count -eq 1) { -1 } else { 0 } }
        Get-Stop { Install-Wsl -Facts (New-Facts) } | Should -BeLike 'Restart Windows*'
        $script:started | Should -Be @('--install --no-distribution', '--update --web-download', '--install --no-distribution')
        Should -Invoke Write-Host -ParameterFilter { "$Object" -like 'This Windows has an older WSL*' }
        Should -Invoke Start-Elevated -Times 3 -ParameterFilter { $File -eq 'C:\Windows\system32\wsl.exe' }
    }
    It 'gets the newer WSL when a restart alone would not bring it' {
        # The older WSL calls the install a success although the newer one is still missing.
        $script:newer = $false
        Mock Get-WslVersion { if ($script:newer) { [version]'2.6.1' } }
        Mock Start-Elevated { $script:started.Add($Arguments); if ($Arguments -like '--update*') { $script:newer = $true }; 0 }
        Install-Wsl -Facts (New-Facts)
        $script:started | Should -Be @('--install --no-distribution', '--update --web-download')
    }
    It 'stops with the code when WSL cannot be set up after the update' {
        Mock Start-Elevated { $script:started.Add($Arguments); $script:started.Count }
        Get-Stop { Install-Wsl -Facts (New-Facts) } | Should -BeLike '*error code 3*'
        $script:started.Count | Should -Be 3
    }
    It 'does not try an update when a version was known' {
        Mock Get-WslVersion { [version]'2.3.0' }
        Mock Start-Elevated { 1 }
        Get-Stop { Install-Wsl -Facts (New-Facts -Hypervisor $false) } | Should -BeLike '*error code 1*'
        Should -Invoke Start-Elevated -Times 1
    }
    It 'does not say nothing was changed when prompt <Prompt> is refused' -ForEach @(@{ Prompt = 2 }, @{ Prompt = 3 }) {
        Mock Start-Elevated {
            $script:started.Add($Arguments)
            if ($script:started.Count -eq $Prompt) { throw (New-Object ComponentModel.Win32Exception(1223)) }
            1
        }
        $said = Get-Stop { Install-Wsl -Facts (New-Facts) }
        $said | Should -BeLike 'Permission was not given*'
        $said | Should -Not -BeLike '*nothing was changed*'
    }
    It 'repeats the folder line where a new window is needed' {
        $env:LUMOGIS_DIR = Join-Path $TestDrive "Anna's"
        try {
            $said = Get-Stop { Install-Wsl -Facts (New-Facts) }
            $quoted = (Get-InstallFolder).Replace("'", "''")
            $said.Contains("`$env:LUMOGIS_DIR = '$quoted'") | Should -BeTrue
            $said | Should -BeLike "*Anna''s'*"
        } finally { $env:LUMOGIS_DIR = $null }
    }
    It 'names no folder line when none is set' {
        $env:LUMOGIS_DIR = $null
        Get-Stop { Install-Wsl -Facts (New-Facts) } | Should -Not -BeLike '*LUMOGIS_DIR*'
    }
    It 'stops when virtualisation is off in the firmware' {
        Get-Stop { Install-Wsl -Facts (New-Facts -Hypervisor $false -Firmware $false) } | Should -BeLike '*firmware*'
        Should -Invoke Start-Elevated -Times 0
    }
    It 'says nothing was changed when the permission prompt is refused' {
        # As [Diagnostics.Process]::Start fails: the Win32 error inside PowerShell's own.
        Mock Start-Elevated {
            $win32 = New-Object ComponentModel.Win32Exception(1223)
            throw (New-Object Management.Automation.MethodInvocationException('Exception calling "Start"', $win32))
        }
        Get-Stop { Install-Wsl -Facts (New-Facts) } | Should -BeLike '*nothing was changed*'
    }
}

Describe 'Get-WslVersion' {
    BeforeAll { $script:programs0 = $env:ProgramFiles }
    AfterAll { $env:ProgramFiles = $script:programs0 }
    BeforeEach {
        $env:ProgramFiles = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
        $script:wsl = Join-Path (Join-Path $env:ProgramFiles 'WSL') 'wsl.exe'
        New-Item -ItemType Directory -Path (Split-Path -Parent $script:wsl) -Force | Out-Null
        [IO.File]::WriteAllText($script:wsl, '')
    }
    It 'asks the newer WSL, and reads the version in another language' {
        Mock Invoke-Native { New-Object PSObject -Property @{ Code = 0; Text = "WSL-Version: 2.3.26.0`nKernelversion: 5.15.167.4-1" } }
        Get-WslVersion | Should -Be ([version]'2.3.26.0')
        Should -Invoke Invoke-Native -Times 1 -ParameterFilter { $Command -eq $script:wsl -and $Arguments[0] -eq '--version' }
    }
    It 'gives nothing when the question fails' {
        Mock Invoke-Native { New-Object PSObject -Property @{ Code = -1; Text = 'Invalid command line option: --version' } }
        Get-WslVersion | Should -BeNullOrEmpty
    }
    It 'asks nothing when the newer WSL is not there' {
        Remove-Item -LiteralPath $script:wsl
        Mock Invoke-Native { New-Object PSObject -Property @{ Code = 0; Text = 'WSL version: 2.3.26.0' } }
        Get-WslVersion | Should -BeNullOrEmpty
        Should -Invoke Invoke-Native -Times 0
    }
    It 'names Windows programs by their full path' {
        Get-SystemProgram 'wsl.exe' | Should -Be ([IO.Path]::Combine([Environment]::SystemDirectory, 'wsl.exe'))
    }
}

Describe 'Docker Desktop' {
    BeforeAll { $script:env0 = @{ P = $env:ProgramFiles; L = $env:LOCALAPPDATA } }
    AfterAll { $env:ProgramFiles = $script:env0.P; $env:LOCALAPPDATA = $script:env0.L }
    BeforeEach {
        $env:ProgramFiles = Join-Path $TestDrive 'pf'
        $env:LOCALAPPDATA = Join-Path $TestDrive 'local'
        Mock Write-Host {}
        $script:found = $false
        $script:installer = $null
        Mock Find-DockerDesktop { if ($script:found) { New-Object PSObject -Property @{ App = 'a'; Bin = 'b' } } }
        Mock Save-Url { [IO.File]::WriteAllText($File, 'x'); $script:installer = $File }
        Mock Get-Signature { New-Object PSObject -Property @{ Status = 'Valid'; Subject = 'O=Docker Inc, C=US' } }
        Mock Start-Installer { $script:found = $true; 0 }
    }
    It 'installs for the user with WSL 2, without accepting terms, and deletes the download' {
        $null = Install-DockerDesktop
        Should -Invoke Start-Installer -Times 1 -ParameterFilter {
            ($Arguments -join ' ') -eq 'install --user --quiet --backend=wsl-2'
        }
        Test-Path -LiteralPath $script:installer | Should -BeFalse
    }
    It 'never runs an installer with <Name>' -ForEach @(
        @{ Name = 'a broken signature'; Status = 'HashMismatch'; Subject = 'O=Docker Inc, C=US' }
        @{ Name = 'no signature'; Status = 'NotSigned'; Subject = '' }
        @{ Name = 'another signer'; Status = 'Valid'; Subject = 'O=Someone Else, C=US' }
    ) {
        Mock Get-Signature { New-Object PSObject -Property @{ Status = $Status; Subject = $Subject } }
        Get-Stop { Install-DockerDesktop } | Should -BeLike '*not signed by Docker*'
        Should -Invoke Start-Installer -Times 0
        Test-Path -LiteralPath $script:installer | Should -BeFalse
    }
    It 'stops with the code of a failed installer' {
        Mock Start-Installer { 5 }
        Get-Stop { Install-DockerDesktop } | Should -BeLike '*error code 5*'
    }
    It 'does not download when Docker Desktop is there' {
        $script:found = $true
        $null = Install-DockerDesktop
        Should -Invoke Save-Url -Times 0
    }
}

Describe 'Docker memory' {
    BeforeAll { $script:profile0 = $env:USERPROFILE }
    AfterAll { $env:USERPROFILE = $script:profile0 }
    BeforeEach {
        $env:USERPROFILE = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Path $env:USERPROFILE | Out-Null
        $script:config = Join-Path $env:USERPROFILE '.wslconfig'
        Mock Write-Host {}
        Mock Read-Host { '' }
        Mock Invoke-Native { New-Object PSObject -Property @{ Code = 1; Out = ''; Text = 'unknown command' } }
        Mock Start-DockerDesktop {}
        Mock Get-SystemProgram { "C:\Windows\system32\$Name" }
        $script:facts = New-Facts
        $script:facts | Add-Member -MemberType NoteProperty -Name CardMB -Value 12288
    }
    It 'keeps the old file, writes 30 GB and restarts WSL' {
        [IO.File]::WriteAllText($script:config, "[wsl2]`r`nmemory=8GB`r`n")
        Set-DockerMemory -Facts $script:facts -Docker $null
        [IO.File]::ReadAllText($script:config) | Should -BeExactly "[wsl2]`r`nmemory=30GB`r`n"
        [IO.File]::ReadAllText("$($script:config).before-lumogis") | Should -BeExactly "[wsl2]`r`nmemory=8GB`r`n"
        Should -Invoke Invoke-Native -ParameterFilter { $Command -eq 'C:\Windows\system32\wsl.exe' -and $Arguments[0] -eq '--shutdown' }
        Should -Invoke Start-DockerDesktop -Times 1
    }
    It 'changes nothing on no' {
        Mock Read-Host { 'n' }
        Set-DockerMemory -Facts $script:facts -Docker $null
        Test-Path -LiteralPath $script:config | Should -BeFalse
        Should -Invoke Invoke-Native -Times 0
    }
    It 'offers 5 GB on an 8 GB computer and says why' {
        $script:facts.MemoryGB = 7.8
        $script:facts.CardMB = 0
        Set-DockerMemory -Facts $script:facts -Docker $null
        [IO.File]::ReadAllText($script:config) | Should -BeExactly "[wsl2]`r`nmemory=5GB`r`n"
        Should -Invoke Write-Host -ParameterFilter { "$Object" -eq 'Windows gives Docker only half of the memory, and Lumogis needs more.' }
        Should -Invoke Write-Host -ParameterFilter { "$Object" -like '*up to 5 GB*' }
        Should -Invoke Write-Host -Times 0 -ParameterFilter { "$Object" -like '*standard model*' }
    }
    It 'goes on with a warning on no to the small raise' {
        $script:facts.MemoryGB = 7.8
        Mock Read-Host { 'n' }
        Set-DockerMemory -Facts $script:facts -Docker $null
        Test-Path -LiteralPath $script:config | Should -BeFalse
        Should -Invoke Write-Host -ParameterFilter { "$Object" -like '*may be slow or stop*' }
    }
    It 'never lowers a limit on a small computer' {
        $script:facts.MemoryGB = 7.8
        [IO.File]::WriteAllText($script:config, "[wsl2]`nmemory=6GB`n")
        Set-DockerMemory -Facts $script:facts -Docker $null
        Should -Invoke Read-Host -Times 0
    }
    It 'asks nothing when enough is set already' {
        [IO.File]::WriteAllText($script:config, "[wsl2]`nmemory=30GB`n")
        Set-DockerMemory -Facts $script:facts -Docker $null
        Should -Invoke Read-Host -Times 0
    }
}

Describe 'A folder outside the user folder' {
    BeforeAll { $script:profile1 = $env:USERPROFILE }
    AfterAll { $env:USERPROFILE = $script:profile1 }
    BeforeEach {
        $root = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
        $env:USERPROFILE = Join-Path $root 'Anna'
        New-Item -ItemType Directory -Path $env:USERPROFILE | Out-Null
        $script:outside = Join-Path $root 'Lumogis'
        $script:said = New-Object 'System.Collections.Generic.List[string]'
        Mock Write-Host { $script:said.Add("$Object") }
        Mock Read-Host { '' }
        Mock Get-UserSid { 'S-1-5-21-1-2-3-1001' }
        Mock Get-SystemProgram { "C:\Windows\system32\$Name" }
        Mock Invoke-Native { $script:arguments = $Arguments; New-Object PSObject -Property @{ Code = 0; Out = ''; Text = '' } }
        Mock Get-WslVersion { [version]'2.3.0' }
        Mock Find-DockerDesktop {}
    }
    It 'knows <Folder> is inside: <Inside>' -ForEach @(
        @{ Folder = 'C:\Users\Anna\Lumogis'; Inside = $true }
        @{ Folder = 'c:\users\anna\a\Lumogis'; Inside = $true }
        @{ Folder = 'C:\Users\AnnaB\Lumogis'; Inside = $false }
        @{ Folder = 'C:\Lumogis'; Inside = $false }
    ) {
        $env:USERPROFILE = 'C:\Users\Anna'
        Test-InsideProfile -Folder $Folder | Should -Be $Inside
    }
    It 'makes a new one private' {
        New-InstallFolder -Folder $script:outside
        Should -Invoke Invoke-Native -Times 1 -ParameterFilter { $Command -eq 'C:\Windows\system32\icacls.exe' }
        $script:arguments | Should -Be @($script:outside, '/inheritance:r', '/grant:r',
            '*S-1-5-21-1-2-3-1001:(OI)(CI)F', '*S-1-5-18:(OI)(CI)F', '*S-1-5-32-544:(OI)(CI)F')
        Test-Path -LiteralPath (Join-Path $script:outside '.lumogis-setup') | Should -BeTrue
    }
    It 'stops before anything is put there when that fails' {
        Mock Invoke-Native { New-Object PSObject -Property @{ Code = 5; Out = ''; Text = 'Access is denied.' } }
        Mock Test-DatabaseVolume { $false }
        Mock Save-Url {}
        Get-Stop { Get-ReleaseFiles -Folder $script:outside -WithCard $false } | Should -BeLike '*private*Access is denied*'
        Should -Invoke Save-Url -Times 0
        Test-Path -LiteralPath $script:outside | Should -BeFalse
    }
    It 'leaves a folder inside the user folder as it is' {
        New-InstallFolder -Folder (Join-Path $env:USERPROFILE 'Lumogis')
        Should -Invoke Invoke-Native -Times 0
    }
    It 'does not change a folder that is there, but says who may read it' {
        New-Item -ItemType Directory -Path $script:outside | Out-Null
        New-InstallFolder -Folder $script:outside
        Should -Invoke Invoke-Native -Times 0
        Confirm-Plan -Facts (New-Facts) -Folder $script:outside
        ($script:said -join "`n") | Should -BeLike '*Other accounts on this computer may be able to read it*'
        Should -Invoke Read-Host -Times 1
        Mock Read-Host { 'n' }
        Get-Stop { Confirm-Plan -Facts (New-Facts) -Folder $script:outside } | Should -BeLike '*Nothing was changed*'
    }
    It 'does not say so for <Name>' -ForEach @(@{ Name = 'a new folder' }, @{ Name = 'the folder of an unfinished setup' }) {
        if ($Name -like '*unfinished*') { New-InstallFolder -Folder $script:outside }
        Confirm-Plan -Facts (New-Facts) -Folder $script:outside
        ($script:said -join "`n") | Should -Not -BeLike '*Other accounts*'
    }
}

Describe 'Test-OtherInstall' {
    It 'goes on for <Name>' -ForEach @(
        @{ Name = 'this folder'; Files = 'C:\\Users\\Anna\\Lumogis\\docker-compose.yml' }
        @{ Name = 'this folder in other letters, with the card'; Files = 'c:\\users\\anna\\lumogis\\docker-compose.yml,c:\\users\\anna\\lumogis\\docker-compose.gpu.yml' }
        @{ Name = 'this folder as Docker sees it'; Files = '/host_mnt/c/Users/Anna/Lumogis/docker-compose.yml' }
    ) {
        Mock Invoke-DockerQuery { New-Object PSObject -Property @{ Out = '[{"Name":"other","ConfigFiles":"C:\\x.yml"},{"Name":"lumogis","ConfigFiles":"' + $Files + '"}]' } }
        { Test-OtherInstall -Folder 'C:\Users\Anna\Lumogis' } | Should -Not -Throw
    }
    It 'goes on when Docker has no Lumogis containers' {
        Mock Invoke-DockerQuery { New-Object PSObject -Property @{ Out = '[]' } }
        { Test-OtherInstall -Folder 'C:\Users\Anna\Lumogis' } | Should -Not -Throw
    }
    It 'stops for another folder' {
        Mock Invoke-DockerQuery { New-Object PSObject -Property @{ Out = '[{"Name":"lumogis","ConfigFiles":"C:\\Users\\Anna\\Lumogis2\\docker-compose.yml"}]' } }
        Get-Stop { Test-OtherInstall -Folder 'C:\Users\Anna\Lumogis' } | Should -BeLike '*Lumogis2*'
    }
}

Describe 'Get-UsedPorts' {
    BeforeEach { Mock Get-UdpPorts { @() } }
    It 'counts a secure port taken for UDP, and no other UDP port' {
        Mock Get-ListeningPorts { @() }
        Mock Get-UdpPorts { @(443, 5353, 8000) }
        $used = @(Get-UsedPorts)
        $used | Should -Contain 443
        $used | Should -Not -Contain 8000
        (Get-FreePorts -Used $used).WebTls | Should -Be 8448
    }
    It 'finds a taken port by binding, without listening' {
        Mock Get-ListeningPorts { @() }
        $busy = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Any, 6337)
        $busy.Start()
        try { @(Get-UsedPorts) | Should -Contain 6337 } finally { $busy.Stop() }
        @(Get-UsedPorts) | Should -Not -Contain 6337
        (Get-Command Get-UsedPorts).Definition | Should -Not -Match 'TcpListener|\.Listen\('
    }
}

Describe 'A locked-down or failing window' {
    It 'does nothing in a locked-down PowerShell' {
        Mock Get-LanguageMode { 'ConstrainedLanguage' }
        Mock Write-Host {}
        Mock Test-PowerShell {}
        Install-Lumogis
        Should -Invoke Test-PowerShell -Times 0
    }
    It 'runs from text, as the pasted line does, and leaves the window open' {
        $self = (Get-Process -Id $PID).Path
        $path = $script:Setup.Replace("'", "''")
        $command = "`$env:LUMOGIS_SETUP_NO_RUN = `$null; function Get-CimInstance { throw 'no' }; " +
            "`$env:LUMOGIS_DIR = 'C:\lumogis-test-nowhere'; `$env:USERPROFILE = 'C:\x'; " +
            "function Read-Host { 'n' }; [IO.File]::ReadAllText('$path') | Invoke-Expression; 'still open ' + `$ErrorActionPreference"
        $r = Invoke-Native $self @('-NoProfile', '-Command', $command)
        $r.Out | Should -Match 'still open Continue'
    }
}

Describe 'Whole runs with a stand-in for docker' -Skip:$onWindows {
    BeforeAll {
        $script:saved = @{}
        foreach ($name in 'USERPROFILE', 'LOCALAPPDATA', 'ProgramFiles', 'PATH', 'LUMOGIS_DIR', 'LUMOGIS_RELEASE_URL',
            'STUB_STATE', 'NO_PROXY', 'no_proxy', 'OneDrive') {
            $script:saved[$name] = [Environment]::GetEnvironmentVariable($name)
        }
        $env:NO_PROXY = '127.0.0.1,localhost'
        $env:no_proxy = $env:NO_PROXY
        $env:OneDrive = $null

        # The release files as a household gets them.
        $script:release = Join-Path $TestDrive 'release'
        $generator = Join-Path (Join-Path (Join-Path $script:Repo 'scripts') 'release') 'build_release_compose.py'
        $python = (Get-Command python3 -ErrorAction SilentlyContinue)
        if (-not $python) { $python = Get-Command python }
        & $python.Source $generator --version 0.19.0 --out $script:release | Out-Null
        if ($LASTEXITCODE -ne 0) { throw 'the release files could not be generated' }
        function Write-Sums {
            $lines = foreach ($name in 'docker-compose.yml', 'example.env', 'docker-compose.gpu.yml') {
                $hash = (Get-FileHash -LiteralPath (Join-Path $script:release $name) -Algorithm SHA256).Hash.ToLowerInvariant()
                "$hash  $name"
            }
            [IO.File]::WriteAllText((Join-Path $script:release 'SHA256SUMS'), (($lines -join "`n") + "`n"))
        }
        Write-Sums

        $probe = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
        $probe.Start(); $port = $probe.LocalEndpoint.Port; $probe.Stop()
        $script:server = Start-Process -FilePath $python.Source -PassThru -RedirectStandardError (Join-Path $TestDrive 'server.log') `
            -ArgumentList '-m', 'http.server', "$port", '--bind', '127.0.0.1', '--directory', $script:release
        $script:url = "http://127.0.0.1:$port"
        foreach ($i in 1..50) {
            try { $null = Invoke-WebRequest -UseBasicParsing -Uri "$($script:url)/SHA256SUMS"; break } catch { Start-Sleep -Milliseconds 100 }
        }

        $script:dockerStub = @'
#!/usr/bin/env bash
s="$STUB_STATE"
printf '%s\n' "$*" >> "$s/calls"
show() { [ -f "$s/$1" ] && cat "$s/$1"; return 0; }
die() { echo "$1" >&2; exit 1; }
[ -f "$s/daemon-down" ] && die "Cannot connect to the Docker daemon at npipe:////./pipe/dockerDesktopLinuxEngine."
case "$*" in
  "version --format"*) if [ -f "$s/os" ]; then cat "$s/os"; else echo linux; fi ;;
  "info --format"*) if [ -f "$s/kernel" ]; then cat "$s/kernel"; else echo 5.15.167.4-microsoft-standard-WSL2; fi ;;
  "volume ls -q --filter label="*) [ -f "$s/volume-ls-fails" ] && die "error during connect"; show volumes-project ;;
  "volume ls -q --filter name="*) show volumes-db ;;
  "compose ls -a --format json") if [ -f "$s/compose-ls" ]; then cat "$s/compose-ls"; else echo '[]'; fi ;;
  "ps -q --filter label=lumogis.updater=1") show updater ;;
  "compose ps -a -q") show containers ;;
  "compose pull"*) [ -f "$s/pull-fails" ] && die "Error response from daemon: Get https://ghcr.io/v2/: net/http: TLS handshake timeout"; exit 0 ;;
  "compose run "*"--entrypoint test"*)
    wanted="$(cat "$s/hostdir" 2>/dev/null)/docker-compose.yml"
    printf '%s\n' "$LUMOGIS_HOST_DIR" >> "$s/hostdirs-tried"
    [ "${!#}" = "$wanted" ] || die "Error response from daemon: invalid mount config for type \"bind\": bind source path does not exist: $LUMOGIS_HOST_DIR" ;;
  *"--entrypoint nvidia-smi ollama") [ -f "$s/no-gpu" ] && die 'Error response from daemon: could not select device driver "nvidia" with capabilities: [[gpu]]'; exit 0 ;;
  "compose down") exit 0 ;;
  "compose up -d")
    # Compose makes the volumes before the containers, so a failed start leaves them.
    echo lumogis_postgres_data > "$s/volumes-db"
    echo lumogis_postgres_data > "$s/volumes-project"
    [ -f "$s/up-fails" ] && die "Error response from daemon: Ports are not available: exposing port TCP 0.0.0.0:80"
    echo 0123456789abcdef > "$s/containers" ;;
  "compose start") [ -f "$s/start-fails" ] && die "service \"caddy\" has no container to start"; exit 0 ;;
  *) die "the stand-in does not know: $*" ;;
esac
'@
    }
    AfterAll {
        if ($script:server) { Stop-Process -Id $script:server.Id -Force -ErrorAction SilentlyContinue }
        foreach ($name in $script:saved.Keys) { [Environment]::SetEnvironmentVariable($name, $script:saved[$name]) }
    }

    BeforeEach {
        $root = Join-Path $TestDrive ([guid]::NewGuid().ToString('N'))
        $env:USERPROFILE = Join-Path $root 'Users/Anna'
        $env:LOCALAPPDATA = Join-Path $root 'local'
        $env:ProgramFiles = Join-Path $root 'pf'
        $env:STUB_STATE = Join-Path $root 'state'
        $env:LUMOGIS_DIR = $null
        $env:LUMOGIS_RELEASE_URL = $script:url
        $env:PATH = $script:saved.PATH
        $script:folder = Join-Path $env:USERPROFILE 'Lumogis'
        $script:state = $env:STUB_STATE
        $script:desktop = Join-Path $root 'Desktop'
        $app = Join-Path $env:ProgramFiles 'Docker/Docker'
        $bin = Join-Path $app 'resources/bin'
        $tools = Join-Path $root 'tools'
        $newWsl = Join-Path $env:ProgramFiles 'WSL'
        $script:tools = $tools
        New-Item -ItemType Directory -Path $newWsl, $bin, $tools, $script:state, $env:USERPROFILE, $env:LOCALAPPDATA, $script:desktop -Force | Out-Null
        foreach ($program in (Join-Path $app 'Docker Desktop.exe'), (Join-Path $bin 'docker.exe')) { [IO.File]::WriteAllText($program, '') }
        [IO.File]::WriteAllText((Join-Path $bin 'docker'), $script:dockerStub.Replace("`r", ''))
        [IO.File]::WriteAllText((Join-Path $tools 'wsl.exe'), "#!/bin/sh`necho `"`$*`" >> `"`$STUB_STATE/wsl-calls`"`necho 'WSL version: 2.3.26.0'`n")
        [IO.File]::WriteAllText((Join-Path $tools 'nvidia-smi.exe'), "#!/bin/sh`necho 'NVIDIA GeForce RTX 3060, 12288'`n")
        Copy-Item -LiteralPath (Join-Path $tools 'wsl.exe') -Destination (Join-Path $newWsl 'wsl.exe')
        [IO.File]::WriteAllText((Join-Path $tools 'icacls.exe'), "#!/bin/sh`necho `"`$*`" >> `"`$STUB_STATE/icacls-calls`"`n")
        & chmod +x (Join-Path $bin 'docker') (Join-Path $newWsl 'wsl.exe') (Join-Path $tools 'wsl.exe') (Join-Path $tools 'icacls.exe') (Join-Path $tools 'nvidia-smi.exe')
        $env:PATH = $tools + [IO.Path]::PathSeparator + $env:PATH
        [IO.File]::WriteAllText((Join-Path $script:state 'hostdir'), '/host_mnt/c/Users/Anna/Lumogis')
        [IO.File]::WriteAllText((Join-Path $env:USERPROFILE '.wslconfig'), "[wsl2]`nmemory=30GB`n")

        $script:said = New-Object 'System.Collections.Generic.List[string]'
        Mock Write-Host { $script:said.Add("$Object") }
        Mock Read-Host { '' }
        Mock Test-Administrator { $false }
        Mock Get-SystemProgram { Join-Path $script:tools $Name }
        Mock Get-UserSid { 'S-1-5-21-1-2-3-1001' }
        Mock Get-ComputerFacts { New-Facts }
        Mock Get-FreeGB { 100 }
        # Windows paths stand for the test folder, which lies on a Unix drive here.
        Mock Get-FolderProblem { $null }
        Mock Get-HostDirCandidates {
            '/run/desktop/mnt/host/c/Users/Anna/Lumogis', '/host_mnt/c/Users/Anna/Lumogis', '/mnt/host/c/Users/Anna/Lumogis'
        }
        Mock Get-StartupFolder { $script:desktop }
        Mock Get-DesktopFolder { $script:desktop }
        Mock Test-DockerRunEntry { $false }
        Mock New-Shortcut { [IO.File]::WriteAllText($Path, $Target) }
        Mock Start-DockerApp {}
        Mock Start-Sleep {}
        Mock Get-ListeningPorts { @() }
        Mock Get-UdpPorts { @() }
        Mock Get-LanAddress { '192.168.1.20' }
        Mock Open-Url {}
        Mock Test-Page { $true }

        function Get-Calls {
            $path = Join-Path $script:state 'calls'
            if (Test-Path -LiteralPath $path) { @([IO.File]::ReadAllLines($path)) } else { @() }
        }
        function Set-State { param($Name, $Text = 'x') [IO.File]::WriteAllText((Join-Path $script:state $Name), "$Text`n") }
        function Clear-State { param($Name) Remove-Item -LiteralPath (Join-Path $script:state $Name) -Force -ErrorAction SilentlyContinue }
        function Read-Env { [IO.File]::ReadAllText((Join-Path $script:folder '.env')) }
        function Get-Said { $script:said -join "`n" }
        function Get-Snapshot {
            Get-ChildItem -LiteralPath $script:folder -Recurse -Force -File | Sort-Object FullName |
                ForEach-Object { "$($_.Name) $((Get-FileHash -LiteralPath $_.FullName).Hash) $($_.LastWriteTimeUtc.Ticks)" }
        }
        function Invoke-Setup {
            # The program's own output is not what the tests read.
            $null = Install-Lumogis
        }
    }

    It 'installs on a new computer' {
        Invoke-Setup
        $names = Get-ChildItem -LiteralPath $script:folder -Force | ForEach-Object Name | Sort-Object
        $names | Should -Be @('.env', 'docker-compose.gpu.yml', 'docker-compose.yml')
        $text = Read-Env
        foreach ($line in 'COMPOSE_PATH_SEPARATOR=:', 'INGEST_PATHS_WATCH_MODE=poll',
            'LUMOGIS_HOST_DIR=/host_mnt/c/Users/Anna/Lumogis', 'CADDY_HTTP_HOST_PORT=80', 'CADDY_HTTPS_HOST_PORT=443',
            'ORCHESTRATOR_HOST_PORT=8000', 'QDRANT_HOST_PORT=6334',
            'COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml') {
            $text.Split("`n") | Should -Contain $line
        }
        $example = [IO.File]::ReadAllText((Join-Path $script:release 'example.env'))
        $text.StartsWith($example) | Should -BeTrue
        $calls = Get-Calls
        $order = $calls | Where-Object { $_ -match '^(volume ls|compose (ls|pull|run|down|up|-f))' } |
            ForEach-Object { ($_ -replace ' -f /.*$', '') }
        $order | Should -Be @(
            'volume ls -q --filter label=com.docker.compose.project=lumogis'
            'compose ls -a --format json'
            'volume ls -q --filter name=lumogis_postgres_data'
            'volume ls -q --filter name=lumogis_postgres_data'
            'compose pull'
            'compose run --rm --no-deps -T --entrypoint test stack-control'
            'compose run --rm --no-deps -T --entrypoint test stack-control'
            'compose down'
            'compose -f docker-compose.yml -f docker-compose.gpu.yml run --rm --no-deps -T --entrypoint nvidia-smi ollama'
            'compose up -d'
        )
        [IO.File]::ReadAllText((Join-Path $script:desktop 'Lumogis.url')) | Should -Match 'URL=http://localhost/'
        Test-Path -LiteralPath (Join-Path $script:desktop 'Docker Desktop.lnk') | Should -BeTrue
        Get-Said | Should -Match 'Create the admin account now'
        Get-Said | Should -Match 'whether Docker may use the network, allow it'
        Test-Path -LiteralPath (Join-Path $script:state 'icacls-calls') | Should -BeFalse
        Should -Invoke Open-Url -Times 1
        Should -Invoke Read-Host -Times 1
    }

    It 'stops beside old data without its .env, before anything is downloaded (<Name>)' -ForEach @(
        @{ Name = 'a volume'; File = 'volumes-project'; Text = 'lumogis_qdrant_data' }
        @{ Name = 'a project'; File = 'compose-ls'; Text = '[{"Name":"lumogis","Status":"exited(8)","ConfigFiles":"/home/anna/lumogis/docker-compose.yml"}]' }
    ) {
        Set-State $File $Text
        Invoke-Setup
        Get-Said | Should -Match 'already has Lumogis data'
        Test-Path -LiteralPath $script:folder | Should -BeFalse
        Get-Calls | Where-Object { $_ -match '^compose (pull|run|down|up)' } | Should -BeNullOrEmpty
    }

    It 'stops beside old data also for a folder with another name' {
        $env:LUMOGIS_DIR = Join-Path $env:USERPROFILE 'Second'
        Set-State 'volumes-project' 'lumogis_postgres_data'
        Invoke-Setup
        Get-Said | Should -Match 'already has Lumogis data'
        Test-Path -LiteralPath $env:LUMOGIS_DIR | Should -BeFalse
    }

    It 'installs into a private folder outside the user folder' {
        $env:LUMOGIS_DIR = Join-Path (Split-Path -Parent $env:USERPROFILE) 'Shared'
        Invoke-Setup
        [IO.File]::ReadAllText((Join-Path $script:state 'icacls-calls')) | Should -Match '/inheritance:r'
        Test-Path -LiteralPath (Join-Path $env:LUMOGIS_DIR '.env') | Should -BeTrue
        Test-Path -LiteralPath (Join-Path $env:LUMOGIS_DIR '.lumogis-setup') | Should -BeFalse
        Get-Said | Should -Not -Match 'Other accounts'
    }

    It 'stops when Docker cannot say whether there is old data' {
        Set-State 'volume-ls-fails'
        Invoke-Setup
        Get-Said | Should -Match 'Docker did not answer'
        Test-Path -LiteralPath $script:folder | Should -BeFalse
    }

    It 'leaves the folder untouched when a checksum is wrong' {
        $file = Join-Path $script:release 'docker-compose.gpu.yml'
        $good = [IO.File]::ReadAllBytes($file)
        New-Item -ItemType Directory -Path $script:folder | Out-Null
        [IO.File]::WriteAllText((Join-Path $script:folder 'docker-compose.yml'), "mine`n")
        try {
            [IO.File]::AppendAllText($file, "# changed on the way`n")
            $before = Get-Snapshot
            Invoke-Setup
            Get-Said | Should -Match 'does not match its checksum'
            Get-Snapshot | Should -Be $before
        } finally { [IO.File]::WriteAllBytes($file, $good) }
    }

    It 'stops when a download fails' {
        $env:LUMOGIS_RELEASE_URL = "$($script:url)/nothing-here"
        Invoke-Setup
        Get-Said | Should -Match 'A download did not work'
        @(Get-ChildItem -LiteralPath $script:folder -Force).Count | Should -Be 0
    }

    It 'keeps a compose file that was there before' {
        New-Item -ItemType Directory -Path $script:folder | Out-Null
        [IO.File]::WriteAllText((Join-Path $script:folder 'docker-compose.yml'), "mine`n")
        Invoke-Setup
        [IO.File]::ReadAllText((Join-Path $script:folder 'docker-compose.yml.before-lumogis-setup')) | Should -BeExactly "mine`n"
    }

    It 'carries on after a download that was cut off, keeping .env' {
        Set-State 'pull-fails'
        Invoke-Setup
        Get-Said | Should -Match 'Paste the line again'
        Test-Path -LiteralPath (Join-Path $script:folder '.lumogis-setup') | Should -BeTrue
        [IO.File]::AppendAllText((Join-Path $script:folder '.env'), "# K$($script:Ue)che $($script:Dash) mine`nAUTH_SECRET=abc`n")
        Clear-State 'pull-fails'
        Invoke-Setup
        $text = Read-Env
        $text | Should -Match 'AUTH_SECRET=abc'
        $text.Contains("# K$($script:Ue)che $($script:Dash) mine`n") | Should -BeTrue
        Test-Path -LiteralPath (Join-Path $script:folder '.lumogis-setup') | Should -BeFalse
    }

    It 'keeps the marker when the start fails, then carries on with new ports and 6 GB free' {
        Set-State 'up-fails'
        Invoke-Setup
        Get-Said | Should -Match 'Lumogis did not start'
        Test-Path -LiteralPath (Join-Path $script:folder '.lumogis-setup') | Should -BeTrue
        $compose = Join-Path $script:folder 'docker-compose.yml'
        [IO.File]::AppendAllText($compose, "# the file it was started with`n")

        Clear-State 'up-fails'
        Clear-State 'calls'
        Mock Get-FreeGB { 6 }
        $busy = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Any, 8000)
        $busy.Start()
        try { Invoke-Setup } finally { $busy.Stop() }

        Test-Path -LiteralPath (Join-Path $script:folder '.lumogis-setup') | Should -BeFalse
        (Read-Env).Split("`n") | Should -Contain 'ORCHESTRATOR_HOST_PORT=8001'
        [IO.File]::ReadAllText($compose) | Should -Match 'the file it was started with'
        $calls = Get-Calls
        $calls | Should -Contain 'compose pull --policy missing'
        [array]::IndexOf($calls, 'compose down') | Should -BeLessThan ([array]::IndexOf($calls, 'compose up -d'))
        $calls | Where-Object { $_ -match 'down.*(-v|--volumes)' } | Should -BeNullOrEmpty
    }

    It 'does not take over a database another folder has started' {
        Set-State 'pull-fails'
        Invoke-Setup
        Clear-State 'pull-fails'
        Clear-State 'calls'
        Set-State 'volumes-db' 'lumogis_postgres_data'
        Invoke-Setup
        Get-Said | Should -Match 'data from another folder'
        Get-Calls | Where-Object { $_ -match '^compose (pull|run|down|up)' } | Should -BeNullOrEmpty
    }

    It 'does not go on when another folder was installed after a failed start here' {
        Set-State 'up-fails'
        Invoke-Setup
        Clear-State 'up-fails'
        Clear-State 'calls'
        Set-State 'compose-ls' '[{"Name":"lumogis","Status":"running(9)","ConfigFiles":"C:\\Family\\docker-compose.yml"}]'
        Invoke-Setup
        Get-Said | Should -Match 'from another folder'
        Get-Calls | Where-Object { $_ -match '^compose (pull|run|down|up)' } | Should -BeNullOrEmpty
    }

    It 'goes on when the containers are its own' {
        Set-State 'up-fails'
        Invoke-Setup
        Clear-State 'up-fails'
        Clear-State 'calls'
        $own = (Join-Path $script:folder 'docker-compose.yml').ToUpperInvariant()
        Set-State 'compose-ls' ('[{"Name":"lumogis","Status":"exited(3)","ConfigFiles":"' + $own + ',' + $script:folder + '/docker-compose.gpu.yml"}]')
        Invoke-Setup
        Get-Calls | Should -Contain 'compose up -d'
    }

    It 'is not led to another install by variables of the window' {
        [IO.File]::WriteAllText((Join-Path $env:ProgramFiles 'Docker/Docker/resources/bin/docker'),
            $script:dockerStub.Replace("`r", '').Replace('s="$STUB_STATE"', 's="$STUB_STATE"; env | grep "^COMPOSE_\|^LUMOGIS_HOST_DIR=/wrong" >> "$s/leaked"'))
        $env:COMPOSE_PROJECT_NAME = 'work'
        $env:COMPOSE_FILE = 'other.yml'
        $env:LUMOGIS_HOST_DIR = '/wrong'
        try {
            Invoke-Setup
            Get-Calls | Should -Contain 'compose down'
            [IO.File]::ReadAllText((Join-Path $script:state 'leaked')) | Should -BeNullOrEmpty
            $env:COMPOSE_PROJECT_NAME | Should -Be 'work'
            $env:COMPOSE_FILE | Should -Be 'other.yml'
            $env:LUMOGIS_HOST_DIR | Should -Be '/wrong'
        } finally {
            $env:COMPOSE_PROJECT_NAME = $null; $env:COMPOSE_FILE = $null; $env:LUMOGIS_HOST_DIR = $null
        }
    }

    It 'does not start Lumogis when no path works' {
        Set-State 'hostdir' '/somewhere/else'
        Invoke-Setup
        Get-Said | Should -Match 'Ubuntu'
        Get-Calls | Should -Not -Contain 'compose up -d'
        Read-Env | Should -Not -Match '(?m)^LUMOGIS_HOST_DIR='
        $env:LUMOGIS_HOST_DIR | Should -BeNullOrEmpty
    }

    It 'starts without the card when Docker cannot use it' {
        Set-State 'no-gpu'
        Invoke-Setup
        Read-Env | Should -Not -Match '(?m)^COMPOSE_FILE='
        Get-Calls | Should -Contain 'compose up -d'
        Get-Said | Should -Match 'without it'
    }

    It 'stops when the engine is <Name>' -ForEach @(
        @{ Name = 'not on WSL 2'; File = 'kernel'; Text = '6.6.12-linuxkit'; Like = 'not using WSL 2' }
        @{ Name = 'set to Windows containers'; File = 'os'; Text = 'windows'; Like = 'Linux containers' }
        @{ Name = 'never answering'; File = 'daemon-down'; Text = 'x'; Like = 'did not start' }
    ) {
        Set-State $File $Text
        Invoke-Setup
        Get-Said | Should -Match $Like
        Test-Path -LiteralPath $script:folder | Should -BeFalse
    }

    It 'does not call a slow page a failure' {
        Mock Test-Page { $false }
        Invoke-Setup
        Get-Said | Should -Match 'still starting'
        Test-Path -LiteralPath (Join-Path $script:folder '.lumogis-setup') | Should -BeFalse
        Should -Invoke Open-Url -Times 0
    }

    It 'leaves the window as it was after a stop' {
        Set-State 'kernel' 'x'
        $ErrorActionPreference = 'Continue'
        $ProgressPreference = 'Continue'
        $env:WSL_UTF8 = 'before'
        $where = (Get-Location).Path
        Invoke-Setup
        $ErrorActionPreference | Should -Be 'Continue'
        $ProgressPreference | Should -Be 'Continue'
        $env:WSL_UTF8 | Should -Be 'before'
        $env:LUMOGIS_HOST_DIR | Should -BeNullOrEmpty
        (Get-Location).Path | Should -Be $where
        $env:WSL_UTF8 = $null
    }

    Context 'a finished install' {
        BeforeEach {
            Invoke-Setup
            Clear-State 'calls'
            $script:said.Clear()
            # Nothing may be downloaded: a download would fail here.
            $env:LUMOGIS_RELEASE_URL = 'http://127.0.0.1:1'
        }

        It 'is only started, and no file changes' {
            $before = Get-Snapshot
            Invoke-Setup
            $compose = @(Get-Calls | Where-Object { $_ -like 'compose *' })
            $compose | Should -Be @('compose ps -a -q', 'compose start')
            Get-Calls | Where-Object { $_ -match '\b(pull|up|run|down|volume)\b' } | Should -BeNullOrEmpty
            Get-Snapshot | Should -Be $before
            Get-Said | Should -Match 'Settings, Health and backups'
        }

        It 'is left alone: <Name>' -ForEach @(
            @{ Name = 'a moved folder'; Like = 'moved or copied'; Change = { $p = Join-Path $script:folder '.env'; [IO.File]::WriteAllText($p, (Read-Env).Replace('/host_mnt/c/Users/Anna/Lumogis', '/host_mnt/c/Users/Anna/Old')) } }
            @{ Name = 'another kind of install'; Like = 'installed another way'; Change = { $p = Join-Path $script:folder '.env'; [IO.File]::WriteAllText($p, ((Read-Env) -replace '(?m)^LUMOGIS_HOST_DIR=.*\n', '')) } }
            @{ Name = 'an updater at work'; Like = 'is updating'; Change = { Set-State 'updater' '0123456789ab' } }
            @{ Name = 'an unfinished update'; Like = 'did not finish'; Change = { New-Item -ItemType Directory (Join-Path $script:folder '.lumogis-state') | Out-Null; [IO.File]::WriteAllText((Join-Path $script:folder '.lumogis-state/update-in-progress'), '') } }
            @{ Name = 'no containers'; Like = 'no Lumogis containers'; Change = { Clear-State 'containers' } }
        ) {
            & $Change
            Invoke-Setup
            Get-Said | Should -Match $Like
            Get-Calls | Should -Not -Contain 'compose start'
        }

        It 'reports a start that fails' {
            Set-State 'start-fails'
            Invoke-Setup
            Get-Said | Should -Match 'did not start'
            Should -Invoke Open-Url -Times 1  # from the first run only
        }
    }
}
