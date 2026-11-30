[CmdletBinding()]
param(
    [string]$ArchivePath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$PinnedVersion = '1.2.0'
$PinnedCommit = 'd9ef96bd72f0b134dd7e51acf5904f32a5679704'
$PinnedReleaseUrl = 'https://github.com/huxingyi/autoremesher/releases/download/1.2.0/autoremesher-1.2.0-win32-x86_64.zip'
$PinnedArchiveSha256 = 'F6184622CEF84F0BCF032A0474DF44E2076F4C10C159F1AF0CB7230259AF7476'
$MaxEntryBytes = 536870912
$MaxArchiveBytes = 1073741824

$ProjectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$PackageRoot = Join-Path $ProjectRoot 'third_party\autoremesher'
$TemplatePath = Join-Path $PackageRoot 'manifest.template.json'
$RuntimePath = Join-Path $PackageRoot 'runtime\windows-x64\1.2.0'
$RuntimeParentPath = Join-Path $PackageRoot 'runtime\windows-x64'
$LocalManifestPath = Join-Path $RuntimePath 'manifest.json'

$StagingRoot = $null
$StagingFiles = New-Object System.Collections.ArrayList
$StagingDirectories = New-Object System.Collections.ArrayList
$CreatedRuntimeParentDirectories = New-Object System.Collections.ArrayList
$RuntimeBackupPath = $null
$DownloadedArchivePath = $null
$VerifiedArchivePath = $null
$ScriptFailure = $null

function Assert-SafeRelativePath {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    if ([string]::IsNullOrWhiteSpace($Path)) {
        throw 'An archive or manifest path is empty.'
    }
    if ($Path.Contains('\') -or $Path.StartsWith('/') -or $Path -match '^[A-Za-z]:') {
        throw "Unsafe path in AutoRemesher package: $Path"
    }
    if ($Path -match '[\x00-\x1F]') {
        throw "Control characters are not allowed in package paths: $Path"
    }

    $segments = $Path.Split([char]'/')
    foreach ($segment in $segments) {
        if ([string]::IsNullOrEmpty($segment) -or $segment -eq '.' -or $segment -eq '..') {
            throw "Unsafe path segment in AutoRemesher package: $Path"
        }
    }
}

function Test-ZipEntries {
    param(
        [Parameter(Mandatory = $true)]
        [System.IO.Compression.ZipArchive]$Archive,
        [Parameter(Mandatory = $true)]
        [object[]]$ExpectedFiles
    )

    $expectedFileMap = @{}
    $expectedDirectoryMap = @{}

    foreach ($expectedFile in $ExpectedFiles) {
        $relativePath = [string]$expectedFile.path
        Assert-SafeRelativePath -Path $relativePath
        if ($expectedFileMap.ContainsKey($relativePath)) {
            throw "Duplicate file path in the manifest template: $relativePath"
        }
        if ([string]$expectedFile.sha256 -notmatch '^[A-Fa-f0-9]{64}$') {
            throw "Invalid SHA256 in the manifest template: $relativePath"
        }
        $expectedFileMap[$relativePath] = [string]$expectedFile.sha256

        $parts = $relativePath.Split([char]'/')
        $parent = ''
        for ($index = 0; $index -lt ($parts.Length - 1); $index++) {
            if ($parent.Length -gt 0) {
                $parent += '/'
            }
            $parent += $parts[$index]
            $expectedDirectoryMap[$parent] = $true
        }
    }

    $seenArchivePaths = @{}
    $seenArchiveFiles = @{}
    $totalExpandedBytes = [int64]0

    foreach ($entry in $Archive.Entries) {
        $entryName = [string]$entry.FullName
        $isDirectory = $entryName.EndsWith('/')
        if ($isDirectory -and $entryName.EndsWith('//')) {
            throw "Unsafe directory entry in AutoRemesher ZIP: $entryName"
        }
        $relativePath = if ($isDirectory) { $entryName.TrimEnd([char]'/') } else { $entryName }
        Assert-SafeRelativePath -Path $relativePath

        if ($seenArchivePaths.ContainsKey($relativePath)) {
            throw "Duplicate path in AutoRemesher ZIP: $entryName"
        }
        $seenArchivePaths[$relativePath] = $true

        $unixMode = (([int64]$entry.ExternalAttributes -shr 16) -band 0xF000)
        $windowsAttributes = ([int]$entry.ExternalAttributes -band 0xFFFF)
        if ($unixMode -eq 0xA000 -or
            (($windowsAttributes -band [int][IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw "Links are not allowed in AutoRemesher ZIP: $entryName"
        }

        if ($isDirectory) {
            if (-not $expectedDirectoryMap.ContainsKey($relativePath)) {
                throw "Unexpected directory in AutoRemesher ZIP: $entryName"
            }
            if ($entry.Length -ne 0) {
                throw "Directory entry contains data in AutoRemesher ZIP: $entryName"
            }
            continue
        }

        if (-not $expectedFileMap.ContainsKey($relativePath)) {
            throw "Unexpected file in AutoRemesher ZIP: $entryName"
        }
        if ($seenArchiveFiles.ContainsKey($relativePath)) {
            throw "Duplicate file in AutoRemesher ZIP: $entryName"
        }
        if ($entry.Length -lt 0 -or $entry.Length -gt $MaxEntryBytes) {
            throw "File size is outside the accepted limit: $entryName"
        }
        $totalExpandedBytes += [int64]$entry.Length
        if ($totalExpandedBytes -gt $MaxArchiveBytes) {
            throw 'The expanded AutoRemesher ZIP exceeds the accepted size limit.'
        }
        $seenArchiveFiles[$relativePath] = $true
    }

    if ($seenArchiveFiles.Count -ne $expectedFileMap.Count) {
        $missing = @(
            foreach ($expectedPath in $expectedFileMap.Keys) {
                if (-not $seenArchiveFiles.ContainsKey($expectedPath)) {
                    $expectedPath
                }
            }
        )
        throw "AutoRemesher ZIP is missing expected files: $($missing -join ', ')"
    }
}

function Assert-NotReparsePoint {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Path
    )

    if (Test-Path -LiteralPath $Path) {
        $item = Get-Item -LiteralPath $Path -Force
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Reparse points are not allowed in the AutoRemesher runtime path: $Path"
        }
    }
}

function Ensure-RuntimeParentDirectories {
    $current = $PackageRoot
    foreach ($segment in @('runtime', 'windows-x64')) {
        $current = Join-Path $current $segment
        if (Test-Path -LiteralPath $current) {
            $item = Get-Item -LiteralPath $current -Force
            if (-not $item.PSIsContainer) {
                throw "A file blocks the AutoRemesher runtime parent: $current"
            }
            Assert-NotReparsePoint -Path $current
        }
        else {
            New-Item -ItemType Directory -Path $current | Out-Null
            [void]$CreatedRuntimeParentDirectories.Add($current)
        }
    }
    $actualParent = [IO.Path]::GetFullPath($current).TrimEnd([char]'\')
    $expectedParent = [IO.Path]::GetFullPath($RuntimeParentPath).TrimEnd([char]'\')
    if (-not $actualParent.Equals($expectedParent, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The AutoRemesher runtime parent did not resolve to its pinned path.'
    }
}

function Clear-KnownCreatedRuntimeParentDirectories {
    for ($index = $CreatedRuntimeParentDirectories.Count - 1; $index -ge 0; $index--) {
        $directoryPath = [IO.Path]::GetFullPath([string]$CreatedRuntimeParentDirectories[$index])
        if (-not (Test-Path -LiteralPath $directoryPath -PathType Container)) {
            continue
        }
        Assert-NotReparsePoint -Path $directoryPath
        $firstChild = Get-ChildItem -LiteralPath $directoryPath -Force | Select-Object -First 1
        if ($null -eq $firstChild) {
            [IO.Directory]::Delete($directoryPath, $false)
        }
    }
}

function Invoke-InstallPhaseHook {
    param([string]$Phase)
}

function Assert-RuntimeContainsOnlyExpectedFiles {
    param(
        [Parameter(Mandatory = $true)]
        [object[]]$ExpectedFiles,
        [Parameter(Mandatory = $true)]
        [string]$DirectoryPath
    )

    if (-not (Test-Path -LiteralPath $DirectoryPath)) {
        return
    }

    $runtimeItem = Get-Item -LiteralPath $DirectoryPath -Force
    if (-not $runtimeItem.PSIsContainer) {
        throw "A file blocks the AutoRemesher runtime directory: $DirectoryPath"
    }
    Assert-NotReparsePoint -Path $DirectoryPath

    $expectedPathMap = @{}
    foreach ($expectedFile in $ExpectedFiles) {
        $relativePath = [string]$expectedFile.path
        Assert-SafeRelativePath -Path $relativePath
        $expectedPathMap[$relativePath] = $true
    }
    $expectedPathMap['manifest.json'] = $true

    $runtimeFullPath = [IO.Path]::GetFullPath($DirectoryPath).TrimEnd([char]'\')
    $directoriesToScan = New-Object System.Collections.ArrayList
    [void]$directoriesToScan.Add($runtimeFullPath)

    while ($directoriesToScan.Count -gt 0) {
        $lastIndex = $directoriesToScan.Count - 1
        $currentDirectory = [string]$directoriesToScan[$lastIndex]
        $directoriesToScan.RemoveAt($lastIndex)

        foreach ($item in Get-ChildItem -LiteralPath $currentDirectory -Force) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Reparse points are not allowed in the AutoRemesher runtime: $($item.FullName)"
            }
            if ($item.PSIsContainer) {
                [void]$directoriesToScan.Add($item.FullName)
                continue
            }

            $relativePath = $item.FullName.Substring($runtimeFullPath.Length).TrimStart([char]'\').Replace('\', '/')
            if (-not $expectedPathMap.ContainsKey($relativePath)) {
                throw "Unexpected file in AutoRemesher runtime: $relativePath. No runtime files were changed."
            }
        }
    }
}

function Ensure-KnownStagingDirectory {
    param(
        [Parameter(Mandatory = $true)]
        [string]$DirectoryPath
    )

    $stageFullPath = [IO.Path]::GetFullPath($StagingRoot).TrimEnd([char]'\')
    $stagePrefix = $stageFullPath + [IO.Path]::DirectorySeparatorChar
    $directoryFullPath = [IO.Path]::GetFullPath($DirectoryPath).TrimEnd([char]'\')
    if ($directoryFullPath.Equals($stageFullPath, [StringComparison]::OrdinalIgnoreCase)) {
        return
    }
    if (-not $directoryFullPath.StartsWith($stagePrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Staging directory escapes the temporary AutoRemesher path: $DirectoryPath"
    }

    $relativePath = $directoryFullPath.Substring($stagePrefix.Length)
    $pathSeparator = [string][IO.Path]::DirectorySeparatorChar
    $segments = $relativePath -split [Regex]::Escape($pathSeparator)
    $current = $stageFullPath
    foreach ($segment in $segments) {
        if ([string]::IsNullOrWhiteSpace($segment)) {
            throw "Invalid directory in AutoRemesher staging path: $DirectoryPath"
        }
        $current = Join-Path $current $segment
        if (Test-Path -LiteralPath $current) {
            $item = Get-Item -LiteralPath $current -Force
            if (-not $item.PSIsContainer) {
                throw "A file blocks the AutoRemesher staging directory: $current"
            }
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Reparse points are not allowed in AutoRemesher staging: $current"
            }
        }
        else {
            New-Item -ItemType Directory -Path $current | Out-Null
        }
        if (-not $StagingDirectories.Contains($current)) {
            [void]$StagingDirectories.Add($current)
        }
    }
}

function Clear-KnownStagingPaths {
    if ([string]::IsNullOrWhiteSpace($StagingRoot)) {
        return
    }

    $stageFullPath = [IO.Path]::GetFullPath($StagingRoot).TrimEnd([char]'\')
    $stagePrefix = $stageFullPath + [IO.Path]::DirectorySeparatorChar
    foreach ($stagedFile in $StagingFiles) {
        $fileFullPath = [IO.Path]::GetFullPath([string]$stagedFile)
        if (-not $fileFullPath.StartsWith($stagePrefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Refusing to clean a file outside AutoRemesher staging: $stagedFile"
        }
        if (-not (Test-Path -LiteralPath $fileFullPath -PathType Leaf)) {
            continue
        }
        $fileItem = Get-Item -LiteralPath $fileFullPath -Force
        if (($fileItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to clean a reparse point in AutoRemesher staging: $fileFullPath"
        }
        [IO.File]::Delete($fileFullPath)
    }

    for ($index = $StagingDirectories.Count - 1; $index -ge 0; $index--) {
        $directoryFullPath = [IO.Path]::GetFullPath([string]$StagingDirectories[$index]).TrimEnd([char]'\')
        if (-not ($directoryFullPath.Equals($stageFullPath, [StringComparison]::OrdinalIgnoreCase) -or
                $directoryFullPath.StartsWith($stagePrefix, [StringComparison]::OrdinalIgnoreCase))) {
            throw "Refusing to clean a directory outside AutoRemesher staging: $directoryFullPath"
        }
        if (-not (Test-Path -LiteralPath $directoryFullPath -PathType Container)) {
            continue
        }
        $directoryItem = Get-Item -LiteralPath $directoryFullPath -Force
        if (($directoryItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "Refusing to clean a reparse point in AutoRemesher staging: $directoryFullPath"
        }
        $firstChild = Get-ChildItem -LiteralPath $directoryFullPath -Force | Select-Object -First 1
        if ($null -eq $firstChild) {
            [IO.Directory]::Delete($directoryFullPath, $false)
        }
    }
}

function Get-PathWithinStaging {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RelativePath
    )

    Assert-SafeRelativePath -Path $RelativePath
    $nativeRelativePath = $RelativePath.Replace('/', [IO.Path]::DirectorySeparatorChar)
    $stageFullPath = [IO.Path]::GetFullPath($StagingRoot).TrimEnd([char]'\')
    $stagePrefix = $stageFullPath + [IO.Path]::DirectorySeparatorChar
    $candidate = [IO.Path]::GetFullPath((Join-Path $stageFullPath $nativeRelativePath))
    if (-not $candidate.StartsWith($stagePrefix, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Package path escapes the AutoRemesher staging directory: $RelativePath"
    }
    return $candidate
}

function Assert-CompleteRuntimeTree {
    param(
        [Parameter(Mandatory = $true)]
        [object[]]$ExpectedFiles,
        [Parameter(Mandatory = $true)]
        [string]$DirectoryPath,
        [Parameter(Mandatory = $true)]
        [string]$ArchiveSha256,
        [Parameter(Mandatory = $true)]
        [object]$Template,
        [Parameter(Mandatory = $true)]
        [object[]]$VerifiedNotices
    )

    Assert-RuntimeContainsOnlyExpectedFiles -ExpectedFiles $ExpectedFiles -DirectoryPath $DirectoryPath
    $expectedHashMap = @{}
    $expectedSizeMap = @{}
    foreach ($expectedFile in $ExpectedFiles) {
        $relativePath = [string]$expectedFile.path
        $filePath = Join-Path $DirectoryPath ($relativePath.Replace('/', [IO.Path]::DirectorySeparatorChar))
        if (-not (Test-Path -LiteralPath $filePath -PathType Leaf)) {
            throw "Runtime file is missing: $relativePath"
        }
        $actualHash = (Get-FileHash -LiteralPath $filePath -Algorithm SHA256).Hash
        if (-not $actualHash.Equals([string]$expectedFile.sha256, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Runtime file failed SHA256 verification: $relativePath"
        }
        $actualSize = [int64](Get-Item -LiteralPath $filePath).Length
        if ($actualSize -ne [int64]$expectedFile.size_bytes) {
            throw "Runtime file size failed verification: $relativePath"
        }
        $expectedHashMap[$relativePath] = [string]$expectedFile.sha256
        $expectedSizeMap[$relativePath] = $actualSize
    }

    $manifestPath = Join-Path $DirectoryPath 'manifest.json'
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) {
        throw 'The generated AutoRemesher manifest is missing from staging.'
    }
    $manifest = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($manifest.product -ne $Template.product -or
        $manifest.manifest_format -ne $Template.manifest_format -or
        $manifest.manifest_kind -ne 'generated-local' -or
        $manifest.source.repository -ne $Template.source.repository -or
        $manifest.source.version -ne $PinnedVersion -or
        $manifest.source.release_tag -ne $PinnedVersion -or
        $manifest.source.commit -ne $PinnedCommit -or
        $manifest.source.commit_url -ne $Template.source.commit_url -or
        $manifest.source.release_url -ne $Template.source.release_url -or
        $manifest.source.archive_name -ne $Template.source.archive_name -or
        $manifest.source.archive_sha256 -ne $ArchiveSha256 -or
        $manifest.platform.os -ne $Template.platform.os -or
        $manifest.platform.architecture -ne $Template.platform.architecture -or
        $manifest.platform.runtime_identifier -ne $Template.platform.runtime_identifier -or
        $manifest.runtime.target_relative_path -ne $Template.runtime.target_relative_path -or
        $manifest.runtime.executable -ne $Template.runtime.executable -or
        $manifest.runtime.local_manifest -ne $Template.runtime.local_manifest) {
        throw 'The staged AutoRemesher manifest does not match the pinned release.'
    }
    if ($manifest.license.spdx_id -ne $Template.license.spdx_id -or
        $manifest.license.scope -ne $Template.license.scope -or
        $manifest.license.copyright -ne $Template.license.copyright -or
        $manifest.license.acknowledgements_source -ne $Template.license.acknowledgements_source) {
        throw 'The staged AutoRemesher manifest has invalid license metadata.'
    }

    $expectedDependencies = @($Template.license.acknowledged_dependencies)
    $manifestDependencies = @($manifest.license.acknowledged_dependencies)
    if ($manifestDependencies.Count -ne $expectedDependencies.Count) {
        throw 'The staged AutoRemesher manifest has an incomplete dependency list.'
    }
    for ($index = 0; $index -lt $expectedDependencies.Count; $index++) {
        if ([string]$manifestDependencies[$index] -cne [string]$expectedDependencies[$index]) {
            throw 'The staged AutoRemesher manifest has a changed dependency list.'
        }
    }

    $expectedNotices = @{}
    foreach ($notice in $VerifiedNotices) {
        $expectedNotices[[string]$notice.path] = $notice
    }
    $manifestNotices = @{}
    foreach ($notice in $manifest.license.notice_files) {
        $relativePath = [string]$notice.path
        if ($manifestNotices.ContainsKey($relativePath) -or -not $expectedNotices.ContainsKey($relativePath)) {
            throw "The staged AutoRemesher manifest has an unexpected license notice: $relativePath"
        }
        $expectedNotice = $expectedNotices[$relativePath]
        if (-not ([string]$notice.sha256).Equals([string]$expectedNotice.sha256, [StringComparison]::OrdinalIgnoreCase) -or
            [int64]$notice.size_bytes -ne [int64]$expectedNotice.size_bytes) {
            throw "The staged AutoRemesher manifest has an invalid license notice hash: $relativePath"
        }
        $manifestNotices[$relativePath] = $true
    }
    if ($manifestNotices.Count -ne $expectedNotices.Count) {
        throw 'The staged AutoRemesher manifest has an incomplete license notice list.'
    }

    $expectedBuildJson = ConvertTo-Json -InputObject $Template.build -Depth 32 -Compress
    $manifestBuildJson = ConvertTo-Json -InputObject $manifest.build -Depth 32 -Compress
    if ($manifestBuildJson -cne $expectedBuildJson) {
        throw 'The staged AutoRemesher manifest has changed build instructions.'
    }

    if (@($manifest.files).Count -ne $ExpectedFiles.Count) {
        throw 'The staged AutoRemesher manifest has an incomplete file list.'
    }
    $manifestFiles = @{}
    foreach ($manifestFile in $manifest.files) {
        $relativePath = [string]$manifestFile.path
        if ($manifestFiles.ContainsKey($relativePath) -or
            -not $expectedHashMap.ContainsKey($relativePath) -or
            -not ([string]$manifestFile.sha256).Equals($expectedHashMap[$relativePath], [StringComparison]::OrdinalIgnoreCase)) {
            throw "The staged AutoRemesher manifest has an invalid file hash: $relativePath"
        }
        if ([int64]$manifestFile.size_bytes -ne [int64]$expectedSizeMap[$relativePath]) {
            throw "The staged AutoRemesher manifest has an invalid file size: $relativePath"
        }
        $manifestFiles[$relativePath] = $true
    }
    if ($manifestFiles.Count -ne $expectedHashMap.Count) {
        throw 'The staged AutoRemesher manifest is missing a runtime file hash.'
    }
}

function Test-RuntimeMatchesStaging {
    param([object[]]$ExpectedFiles)

    if (-not (Test-Path -LiteralPath $RuntimePath -PathType Container)) {
        return $false
    }
    $relativePaths = @($ExpectedFiles | ForEach-Object { [string]$_.path }) + @('manifest.json')
    foreach ($relativePath in $relativePaths) {
        $stagedPath = Get-PathWithinStaging -RelativePath $relativePath
        $installedPath = Join-Path $RuntimePath ($relativePath.Replace('/', [IO.Path]::DirectorySeparatorChar))
        if (-not (Test-Path -LiteralPath $stagedPath -PathType Leaf) -or
            -not (Test-Path -LiteralPath $installedPath -PathType Leaf)) {
            return $false
        }
        $stagedHash = (Get-FileHash -LiteralPath $stagedPath -Algorithm SHA256).Hash
        $installedHash = (Get-FileHash -LiteralPath $installedPath -Algorithm SHA256).Hash
        if (-not $stagedHash.Equals($installedHash, [StringComparison]::OrdinalIgnoreCase)) {
            return $false
        }
    }
    return $true
}

function Clear-KnownRuntimeDirectory {
    param(
        [Parameter(Mandatory = $true)]
        [string]$DirectoryPath,
        [Parameter(Mandatory = $true)]
        [object[]]$ExpectedFiles
    )

    $targetFullPath = [IO.Path]::GetFullPath($DirectoryPath).TrimEnd([char]'\')
    $activeFullPath = [IO.Path]::GetFullPath($RuntimePath).TrimEnd([char]'\')
    if ($targetFullPath.Equals($activeFullPath, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'Refusing to clear the active AutoRemesher runtime.'
    }
    if (-not (Test-Path -LiteralPath $targetFullPath -PathType Container)) {
        return
    }
    Assert-RuntimeContainsOnlyExpectedFiles -ExpectedFiles $ExpectedFiles -DirectoryPath $targetFullPath

    $knownFiles = @($ExpectedFiles | ForEach-Object { [string]$_.path }) + @('manifest.json')
    $knownDirectories = @{}
    $knownDirectories[''] = $true
    foreach ($relativePath in $knownFiles) {
        Assert-SafeRelativePath -Path $relativePath
        $parts = $relativePath.Split([char]'/')
        $parent = ''
        for ($index = 0; $index -lt ($parts.Length - 1); $index++) {
            if ($parent.Length -gt 0) {
                $parent += '/'
            }
            $parent += $parts[$index]
            $knownDirectories[$parent] = $true
        }
        $filePath = Join-Path $targetFullPath ($relativePath.Replace('/', [IO.Path]::DirectorySeparatorChar))
        if (Test-Path -LiteralPath $filePath -PathType Leaf) {
            $fileItem = Get-Item -LiteralPath $filePath -Force
            if (($fileItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "Refusing to clear a reparse point in the old runtime: $filePath"
            }
            [IO.File]::Delete($filePath)
        }
    }

    $orderedDirectories = @($knownDirectories.Keys | Sort-Object {
        if ([string]::IsNullOrEmpty($_)) { 0 } else { $_.Split([char]'/').Length }
    } -Descending)
    foreach ($relativeDirectory in $orderedDirectories) {
        $directoryPath = if ([string]::IsNullOrEmpty($relativeDirectory)) {
            $targetFullPath
        }
        else {
            Join-Path $targetFullPath ($relativeDirectory.Replace('/', [IO.Path]::DirectorySeparatorChar))
        }
        if (-not (Test-Path -LiteralPath $directoryPath -PathType Container)) {
            continue
        }
        Assert-NotReparsePoint -Path $directoryPath
        $firstChild = Get-ChildItem -LiteralPath $directoryPath -Force | Select-Object -First 1
        if ($null -eq $firstChild) {
            [IO.Directory]::Delete($directoryPath, $false)
        }
    }
}

function Commit-StagedRuntime {
    param(
        [Parameter(Mandatory = $true)]
        [object[]]$ExpectedFiles,
        [Parameter(Mandatory = $true)]
        [string]$ArchiveSha256,
        [Parameter(Mandatory = $true)]
        [object]$Template,
        [Parameter(Mandatory = $true)]
        [object[]]$VerifiedNotices
    )

    $stageFullPath = [IO.Path]::GetFullPath($StagingRoot).TrimEnd([char]'\')
    $parentFullPath = [IO.Path]::GetFullPath($RuntimeParentPath).TrimEnd([char]'\')
    if (-not ([IO.Path]::GetDirectoryName($stageFullPath)).Equals($parentFullPath, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'The AutoRemesher staging directory must be a sibling of the active runtime.'
    }
    Assert-CompleteRuntimeTree -ExpectedFiles $ExpectedFiles -DirectoryPath $stageFullPath -ArchiveSha256 $ArchiveSha256 -Template $Template -VerifiedNotices $VerifiedNotices

    $hasPreviousRuntime = Test-Path -LiteralPath $RuntimePath -PathType Container
    $backupLeaf = "1.2.0.backup-{0}" -f [Guid]::NewGuid().ToString('N')
    $RuntimeBackupPath = Join-Path $RuntimeParentPath $backupLeaf
    $movedPreviousRuntime = $false
    $activatedStage = $false

    try {
        if ($hasPreviousRuntime) {
            [IO.Directory]::Move($RuntimePath, $RuntimeBackupPath)
            $movedPreviousRuntime = $true
            Assert-RuntimeContainsOnlyExpectedFiles -ExpectedFiles $ExpectedFiles -DirectoryPath $RuntimeBackupPath
        }

        Invoke-InstallPhaseHook -Phase 'after-old-runtime-renamed'
        [IO.Directory]::Move($stageFullPath, $RuntimePath)
        $activatedStage = $true
        Invoke-InstallPhaseHook -Phase 'after-new-runtime-activated'
        Assert-CompleteRuntimeTree -ExpectedFiles $ExpectedFiles -DirectoryPath $RuntimePath -ArchiveSha256 $ArchiveSha256 -Template $Template -VerifiedNotices $VerifiedNotices
    }
    catch {
        $swapFailure = $_
        $rollbackFailure = $null
        try {
            if ($activatedStage -and (Test-Path -LiteralPath $RuntimePath -PathType Container)) {
                [IO.Directory]::Move($RuntimePath, $stageFullPath)
                $activatedStage = $false
            }
            if ($movedPreviousRuntime -and (Test-Path -LiteralPath $RuntimeBackupPath -PathType Container)) {
                if (Test-Path -LiteralPath $RuntimePath) {
                    throw 'The active runtime path is occupied; the prior runtime cannot be restored.'
                }
                [IO.Directory]::Move($RuntimeBackupPath, $RuntimePath)
                $movedPreviousRuntime = $false
            }
        }
        catch {
            $rollbackFailure = $_
        }

        if ($null -ne $rollbackFailure) {
            throw "Runtime swap failed: $($swapFailure.Exception.Message). Rollback failed: $($rollbackFailure.Exception.Message). Previous runtime backup: $RuntimeBackupPath"
        }
        throw $swapFailure
    }

    if ($movedPreviousRuntime -and (Test-Path -LiteralPath $RuntimeBackupPath -PathType Container)) {
        try {
            Clear-KnownRuntimeDirectory -DirectoryPath $RuntimeBackupPath -ExpectedFiles $ExpectedFiles
            if (Test-Path -LiteralPath $RuntimeBackupPath) {
                Write-Warning "The new runtime is active. Empty user-created directories remain in backup: $RuntimeBackupPath"
            }
            else {
                $RuntimeBackupPath = $null
            }
        }
        catch {
            Write-Warning "The new runtime is active. Cleanup left the previous runtime backup for review: $RuntimeBackupPath. $($_.Exception.Message)"
        }
    }
}

function Get-VerifiedNoticeFiles {
    param(
        [Parameter(Mandatory = $true)]
        [object[]]$NoticeFiles
    )

    $verified = @()
    foreach ($notice in $NoticeFiles) {
        $relativePath = [string]$notice.path
        Assert-SafeRelativePath -Path $relativePath
        $noticePath = [IO.Path]::GetFullPath((Join-Path $PackageRoot ($relativePath.Replace('/', [IO.Path]::DirectorySeparatorChar))))
        $packageRootFullPath = [IO.Path]::GetFullPath($PackageRoot).TrimEnd([char]'\')
        $packagePrefix = $packageRootFullPath + [IO.Path]::DirectorySeparatorChar
        if (-not $noticePath.StartsWith($packagePrefix, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Notice path escapes the AutoRemesher package: $relativePath"
        }
        if (-not (Test-Path -LiteralPath $noticePath -PathType Leaf)) {
            throw "Required AutoRemesher license notice is missing: $relativePath"
        }

        $actualHash = (Get-FileHash -LiteralPath $noticePath -Algorithm SHA256).Hash
        if (-not $actualHash.Equals([string]$notice.sha256, [StringComparison]::OrdinalIgnoreCase)) {
            throw "AutoRemesher license notice failed SHA256 verification: $relativePath"
        }

        $file = Get-Item -LiteralPath $noticePath
        $verified += [ordered]@{
            path       = $relativePath
            sha256     = $actualHash.ToUpperInvariant()
            size_bytes = [int64]$file.Length
        }
    }
    return ,$verified
}

function Write-LocalManifest {
    param(
        [Parameter(Mandatory = $true)]
        [object]$Template,
        [Parameter(Mandatory = $true)]
        [object[]]$ActualFiles,
        [Parameter(Mandatory = $true)]
        [object[]]$VerifiedNotices,
        [Parameter(Mandatory = $true)]
        [string]$ArchiveSha256,
        [Parameter(Mandatory = $true)]
        [string]$OutputPath
    )

    $localSource = [ordered]@{
        repository      = $Template.source.repository
        release_tag     = $Template.source.release_tag
        version         = $Template.source.version
        commit          = $Template.source.commit
        commit_url      = $Template.source.commit_url
        release_url     = $Template.source.release_url
        archive_name    = $Template.source.archive_name
        archive_sha256  = $ArchiveSha256.ToUpperInvariant()
    }
    $localLicense = [ordered]@{
        spdx_id                   = $Template.license.spdx_id
        scope                     = $Template.license.scope
        copyright                 = $Template.license.copyright
        acknowledgements_source   = $Template.license.acknowledgements_source
        acknowledged_dependencies = @($Template.license.acknowledged_dependencies)
        notice_files              = @($VerifiedNotices)
    }
    $manifest = [ordered]@{
        manifest_format = [int]$Template.manifest_format
        manifest_kind   = 'generated-local'
        product         = $Template.product
        source          = $localSource
        platform        = $Template.platform
        runtime         = $Template.runtime
        license         = $localLicense
        build           = $Template.build
        files           = @($ActualFiles)
    }

    $manifestText = (ConvertTo-Json -InputObject $manifest -Depth 32) + [Environment]::NewLine
    $manifestEncoding = [Text.UTF8Encoding]::new($false)
    $existingText = $null
    if (Test-Path -LiteralPath $OutputPath -PathType Leaf) {
        $existingText = [IO.File]::ReadAllText($OutputPath)
    }
    if ($existingText -cne $manifestText) {
        [IO.File]::WriteAllText($OutputPath, $manifestText, $manifestEncoding)
    }
}

try {
    if (-not (Test-Path -LiteralPath $TemplatePath -PathType Leaf)) {
        throw "AutoRemesher manifest template is missing: $TemplatePath"
    }
    $template = Get-Content -LiteralPath $TemplatePath -Raw -Encoding UTF8 | ConvertFrom-Json

    if ($template.source.release_tag -ne $PinnedVersion) {
        throw "Manifest source.release_tag must be $PinnedVersion."
    }
    if ($template.source.version -ne $PinnedVersion -or
        $template.source.commit -ne $PinnedCommit -or
        $template.source.release_url -ne $PinnedReleaseUrl -or
        $template.source.archive_sha256 -ne $PinnedArchiveSha256 -or
        $template.platform.os -ne 'windows' -or
        $template.platform.architecture -ne 'x64' -or
        $template.runtime.target_relative_path -ne 'third_party/autoremesher/runtime/windows-x64/1.2.0' -or
        $template.runtime.executable -ne 'autoremesher.exe') {
        throw 'The manifest template does not match the pinned AutoRemesher release.'
    }
    Assert-RuntimeContainsOnlyExpectedFiles -ExpectedFiles @($template.files) -DirectoryPath $RuntimePath

    if ([string]::IsNullOrWhiteSpace($ArchivePath)) {
        $DownloadedArchivePath = Join-Path ([IO.Path]::GetTempPath()) ("autoremesher-1.2.0-{0}.zip" -f [Guid]::NewGuid().ToString('N'))
        Invoke-WebRequest -Uri $PinnedReleaseUrl -OutFile $DownloadedArchivePath -UseBasicParsing
        $VerifiedArchivePath = $DownloadedArchivePath
    }
    else {
        $VerifiedArchivePath = [IO.Path]::GetFullPath($ArchivePath)
    }

    if (-not (Test-Path -LiteralPath $VerifiedArchivePath -PathType Leaf)) {
        throw "AutoRemesher ZIP was not found: $VerifiedArchivePath"
    }
    $archiveInfo = Get-Item -LiteralPath $VerifiedArchivePath
    if ($archiveInfo.Length -gt $MaxArchiveBytes) {
        throw 'The AutoRemesher ZIP exceeds the accepted size limit.'
    }

    $archiveHash = (Get-FileHash -LiteralPath $VerifiedArchivePath -Algorithm SHA256).Hash
    if (-not $archiveHash.Equals($PinnedArchiveSha256, [StringComparison]::OrdinalIgnoreCase)) {
        throw "AutoRemesher ZIP SHA256 mismatch. Expected $PinnedArchiveSha256, received $archiveHash."
    }

    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [System.IO.Compression.ZipFile]::OpenRead($VerifiedArchivePath)
    try {
        Test-ZipEntries -Archive $archive -ExpectedFiles @($template.files)

        Ensure-RuntimeParentDirectories
        do {
            $stageLeaf = "1.2.0.stage-{0}" -f [Guid]::NewGuid().ToString('N')
            $StagingRoot = Join-Path $RuntimeParentPath $stageLeaf
        } while (Test-Path -LiteralPath $StagingRoot)
        New-Item -ItemType Directory -Path $StagingRoot | Out-Null
        $stageFullPath = [IO.Path]::GetFullPath($StagingRoot).TrimEnd([char]'\')
        $stagePrefix = $stageFullPath + [IO.Path]::DirectorySeparatorChar
        [void]$StagingDirectories.Add($stageFullPath)
        $stagedFileCount = 0

        foreach ($entry in $archive.Entries) {
            $entryName = [string]$entry.FullName
            $relativePath = if ($entryName.EndsWith('/')) { $entryName.TrimEnd([char]'/') } else { $entryName }
            $nativeRelativePath = $relativePath.Replace('/', [IO.Path]::DirectorySeparatorChar)
            $stagedPath = [IO.Path]::GetFullPath((Join-Path $stageFullPath $nativeRelativePath))
            if (-not $stagedPath.StartsWith($stagePrefix, [StringComparison]::OrdinalIgnoreCase)) {
                throw "ZIP entry escapes the staging directory: $entryName"
            }

            if ($entryName.EndsWith('/')) {
                Ensure-KnownStagingDirectory -DirectoryPath $stagedPath
                continue
            }

            $stagedDirectory = [IO.Path]::GetDirectoryName($stagedPath)
            Ensure-KnownStagingDirectory -DirectoryPath $stagedDirectory
            $inputStream = $entry.Open()
            try {
                $outputStream = [IO.File]::Open($stagedPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
                [void]$StagingFiles.Add($stagedPath)
                try {
                    $inputStream.CopyTo($outputStream)
                }
                finally {
                    $outputStream.Dispose()
                }
                $stagedFileCount++
                if ($stagedFileCount -eq 1) {
                    Invoke-InstallPhaseHook -Phase 'after-first-staged-file'
                }
            }
            finally {
                $inputStream.Dispose()
            }
        }
    }
    finally {
        $archive.Dispose()
    }

    $actualFiles = @()
    foreach ($expectedFile in $template.files) {
        $relativePath = [string]$expectedFile.path
        $stagedPath = Get-PathWithinStaging -RelativePath $relativePath
        if (-not (Test-Path -LiteralPath $stagedPath -PathType Leaf)) {
            throw "Expected AutoRemesher file was not extracted: $relativePath"
        }
        $actualHash = (Get-FileHash -LiteralPath $stagedPath -Algorithm SHA256).Hash
        if (-not $actualHash.Equals([string]$expectedFile.sha256, [StringComparison]::OrdinalIgnoreCase)) {
            throw "AutoRemesher file failed SHA256 verification: $relativePath"
        }
        $stagedFile = Get-Item -LiteralPath $stagedPath
        $actualFiles += [ordered]@{
            path       = $relativePath
            sha256     = $actualHash.ToUpperInvariant()
            size_bytes = [int64]$stagedFile.Length
        }
    }

    $verifiedNotices = Get-VerifiedNoticeFiles -NoticeFiles @($template.license.notice_files)
    $stagedManifestPath = Get-PathWithinStaging -RelativePath 'manifest.json'
    [void]$StagingFiles.Add($stagedManifestPath)
    Write-LocalManifest -Template $template -ActualFiles $actualFiles -VerifiedNotices $verifiedNotices -ArchiveSha256 $archiveHash -OutputPath $stagedManifestPath
    Invoke-InstallPhaseHook -Phase 'after-manifest-write'
    Assert-CompleteRuntimeTree -ExpectedFiles @($template.files) -DirectoryPath $StagingRoot -ArchiveSha256 $archiveHash -Template $template -VerifiedNotices $verifiedNotices

    if (-not (Test-RuntimeMatchesStaging -ExpectedFiles @($template.files))) {
        Commit-StagedRuntime -ExpectedFiles @($template.files) -ArchiveSha256 $archiveHash -Template $template -VerifiedNotices $verifiedNotices
    }
}
catch {
    $ScriptFailure = $_
}
finally {
    try {
        Clear-KnownStagingPaths
    }
    catch {
        if ($null -eq $ScriptFailure) {
            $ScriptFailure = $_
        }
    }
    try {
        Clear-KnownCreatedRuntimeParentDirectories
    }
    catch {
        if ($null -eq $ScriptFailure) {
            $ScriptFailure = $_
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($DownloadedArchivePath) -and
        (Test-Path -LiteralPath $DownloadedArchivePath -PathType Leaf)) {
        [IO.File]::Delete($DownloadedArchivePath)
    }
}

if ($null -ne $ScriptFailure) {
    [Console]::Error.WriteLine("AutoRemesher installation failed: {0}" -f $ScriptFailure.Exception.Message)
    exit 1
}

$ExecutablePath = Join-Path $RuntimePath 'autoremesher.exe'
if (-not (Test-Path -LiteralPath $ExecutablePath -PathType Leaf)) {
    [Console]::Error.WriteLine("AutoRemesher executable is missing: $ExecutablePath")
    exit 1
}
$ExpectedExecutable = $template.files | Where-Object { $_.path -eq 'autoremesher.exe' } | Select-Object -First 1
$ExecutableHash = (Get-FileHash -LiteralPath $ExecutablePath -Algorithm SHA256).Hash
if ($null -eq $ExpectedExecutable -or
    -not $ExecutableHash.Equals([string]$ExpectedExecutable.sha256, [StringComparison]::OrdinalIgnoreCase)) {
    [Console]::Error.WriteLine("AutoRemesher executable failed SHA256 verification: $ExecutablePath")
    exit 1
}

Write-Output ("AutoRemesher {0} is installed and verified. SHA256: {1}" -f $PinnedVersion, $ExecutableHash.ToUpperInvariant())
