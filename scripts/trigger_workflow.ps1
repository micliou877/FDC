<#
.SYNOPSIS
  由 Windows 工作排程器呼叫，準時觸發 FDC 的 GitHub Actions 工作流程（避開 GitHub cron 5~9 小時延遲）。
  不需寫入任何 Token，直接使用本機已登入的 gh CLI 認證。
#>
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("tw_quotes", "us_quotes", "market_scan")]
    [string]$Job,
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$Repo = "micliou877/FDC"
$LogDir = Join-Path $env:LOCALAPPDATA "FDC-Scheduler"
$LogFile = Join-Path $LogDir "trigger.log"
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

function Write-Log([string]$Message) {
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "[$ts] [$Job] $Message"
    Add-Content -Path $LogFile -Value $line -Encoding UTF8
    # 保留最後 300 行，避免 log 無限成長
    try {
        $lines = Get-Content -Path $LogFile -Encoding UTF8 -ErrorAction SilentlyContinue
        if ($lines.Count -gt 350) {
            $lines | Select-Object -Last 300 | Set-Content -Path $LogFile -Encoding UTF8
        }
    } catch {}
}

# 找到 gh.exe（工作排程環境有時不含完整 PATH）
$Gh = "C:\Program Files\GitHub CLI\gh.exe"
if (-not (Test-Path $Gh)) {
    $cmd = Get-Command gh -ErrorAction SilentlyContinue
    if ($cmd) { $Gh = $cmd.Source }
}
if (-not (Test-Path $Gh)) {
    Write-Log "ERROR: gh CLI not found."
    exit 1
}

function Invoke-GhApiWithRetry([string]$Endpoint) {
    for ($attempt = 1; $attempt -le 6; $attempt++) {
        try {
            $out = & $Gh api $Endpoint 2>&1
            if ($LASTEXITCODE -eq 0) {
                return ($out | Out-String | ConvertFrom-Json)
            }
            $errMsg = ($out | Out-String).Trim()
            Write-Log "gh api attempt $attempt failed (exit $LASTEXITCODE): $errMsg"
        } catch {
            Write-Log "gh api attempt $attempt exception: $($_.Exception.Message)"
        }
        if ($attempt -lt 6) { Start-Sleep -Seconds 15 }
    }
    return $null
}

function Invoke-WorkflowDispatch([string]$WorkflowFile, [string[]]$ExtraArgs = @()) {
    for ($attempt = 1; $attempt -le 4; $attempt++) {
        $argsList = @("workflow", "run", $WorkflowFile, "--repo", $Repo) + $ExtraArgs
        $out = & $Gh @argsList 2>&1
        if ($LASTEXITCODE -eq 0) {
            Write-Log "SUCCESS: dispatched $WorkflowFile $($ExtraArgs -join ' ')"
            return $true
        }
        $errMsg = ($out | Out-String).Trim()
        Write-Log "dispatch attempt $attempt failed (exit $LASTEXITCODE): $errMsg"
        if ($attempt -lt 4) { Start-Sleep -Seconds 15 }
    }
    Write-Log "ERROR: failed to dispatch $WorkflowFile after retries."
    return $false
}

$now = Get-Date
$dow = $now.DayOfWeek
$hhmm = [int]$now.ToString("HHmm")
$todayStr = $now.ToString("yyyy-MM-dd")

switch ($Job) {
    "tw_quotes" {
        $isWeekday = $dow -in @([DayOfWeek]::Monday, [DayOfWeek]::Tuesday, [DayOfWeek]::Wednesday, [DayOfWeek]::Thursday, [DayOfWeek]::Friday)
        if (-not $Force) {
            if (-not $isWeekday) {
                Write-Log "SKIP: weekend ($dow)."
                exit 0
            }
            if ($hhmm -lt 850 -or $hhmm -gt 1630) {
                Write-Log "SKIP: outside TW trading/close window ($hhmm)."
                exit 0
            }
        }

        $data = Invoke-GhApiWithRetry "repos/$Repo/actions/workflows/update-quotes.yml/runs?per_page=15"
        $runs = if ($data) { $data.workflow_runs } else { @() }

        # 盤中時段（08:50 ~ 13:55）：啟動 15 分鐘迴圈模式直到收盤
        if ($Force -or ($hhmm -ge 850 -and $hhmm -le 1355)) {
            $activeLoop = $runs | Where-Object {
                ($_.status -in @("in_progress", "queued")) -and ($_.display_title -like "*[loop/*")
            } | Select-Object -First 1
            if ($activeLoop -and -not $Force) {
                Write-Log "SKIP: loop run $($activeLoop.id) already $($activeLoop.status)."
                exit 0
            }
            $ok = Invoke-WorkflowDispatch "update-quotes.yml" @("-f", "mode=loop")
            if (-not $ok) { exit 1 }
            exit 0
        }

        # 收盤後補跑時段（13:56 ~ 16:30，例如剛開機）：若今天 13:45 後還沒抓過，補抓一次收盤價
        $cutoff = [DateTime]::ParseExact("$todayStr 13:45:00", "yyyy-MM-dd HH:mm:ss", $null)
        $hasClose = $runs | Where-Object {
            if ($_.conclusion -ne "success" -and $_.status -notin @("in_progress", "queued")) { return $false }
            $dt = ([DateTimeOffset]::Parse($_.updated_at)).ToLocalTime().DateTime
            return $dt -ge $cutoff
        } | Select-Object -First 1

        if ($hasClose) {
            Write-Log "SKIP: closing quotes already updated today (run $($hasClose.id))."
            exit 0
        }
        $ok = Invoke-WorkflowDispatch "update-quotes.yml" @("-f", "mode=once")
        if (-not $ok) { exit 1 }
    }

    "us_quotes" {
        $isUsCloseDay = $dow -in @([DayOfWeek]::Tuesday, [DayOfWeek]::Wednesday, [DayOfWeek]::Thursday, [DayOfWeek]::Friday, [DayOfWeek]::Saturday)
        if (-not $Force) {
            if (-not $isUsCloseDay) {
                Write-Log "SKIP: not a US-close morning in Taipei ($dow)."
                exit 0
            }
            if ($hhmm -lt 530) {
                Write-Log "SKIP: before US market close ($hhmm)."
                exit 0
            }
        }

        $data = Invoke-GhApiWithRetry "repos/$Repo/actions/workflows/update-us-quotes.yml/runs?per_page=10"
        $runs = if ($data) { $data.workflow_runs } else { @() }
        $cutoff = [DateTime]::ParseExact("$todayStr 05:30:00", "yyyy-MM-dd HH:mm:ss", $null)
        $alreadyRan = $runs | Where-Object {
            if ($_.conclusion -ne "success" -and $_.status -notin @("in_progress", "queued")) { return $false }
            $dt = ([DateTimeOffset]::Parse($_.updated_at)).ToLocalTime().DateTime
            return $dt -ge $cutoff
        } | Select-Object -First 1

        if ($alreadyRan -and -not $Force) {
            Write-Log "SKIP: US quotes already updated today (run $($alreadyRan.id))."
            exit 0
        }
        $ok = Invoke-WorkflowDispatch "update-us-quotes.yml"
        if (-not $ok) { exit 1 }
    }

    "market_scan" {
        $isWeekday = $dow -in @([DayOfWeek]::Monday, [DayOfWeek]::Tuesday, [DayOfWeek]::Wednesday, [DayOfWeek]::Thursday, [DayOfWeek]::Friday)
        if (-not $Force) {
            if (-not $isWeekday) {
                Write-Log "SKIP: weekend ($dow)."
                exit 0
            }
            if ($hhmm -lt 1420) {
                Write-Log "SKIP: before TW after-hours data ready ($hhmm)."
                exit 0
            }
        }

        $data = Invoke-GhApiWithRetry "repos/$Repo/actions/workflows/scan-market.yml/runs?per_page=10"
        $runs = if ($data) { $data.workflow_runs } else { @() }
        $cutoff = [DateTime]::ParseExact("$todayStr 14:00:00", "yyyy-MM-dd HH:mm:ss", $null)
        $alreadyRan = $runs | Where-Object {
            if ($_.conclusion -ne "success" -and $_.status -notin @("in_progress", "queued")) { return $false }
            $dt = ([DateTimeOffset]::Parse($_.updated_at)).ToLocalTime().DateTime
            return $dt -ge $cutoff
        } | Select-Object -First 1

        if ($alreadyRan -and -not $Force) {
            Write-Log "SKIP: market scan already ran today (run $($alreadyRan.id))."
            exit 0
        }
        $ok = Invoke-WorkflowDispatch "scan-market.yml"
        if (-not $ok) { exit 1 }
    }
}
