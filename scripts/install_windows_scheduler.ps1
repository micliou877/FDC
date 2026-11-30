<#
.SYNOPSIS
  在目前使用者的 Windows 工作排程器註冊三個 FDC 自動觸發排程（免系統管理員權限、背景靜默無黑窗）：
    1. FDC-TW-Intraday-Quotes : 週一~週五 08:58 觸發台股盤中每15分鐘雲端迴圈（跑到 13:50+ 收盤確認）
    2. FDC-US-Close-Quotes    : 週二~週六 06:30 觸發美股收盤報價更新
    3. FDC-TW-Market-Scan     : 週一~週五 14:35 觸發盤後全市場黑馬掃描

  腳本會複製到本機 %LOCALAPPDATA%\FDC-Scheduler，避免剛開機時 Google 雲端硬碟尚未掛載。
  三個排程皆開啟 StartWhenAvailable（若該時間電腦休眠/關機，開機後會立即自動補跑並套用時段保護）。
#>
$ErrorActionPreference = "Stop"

$SourceScript = Join-Path $PSScriptRoot "trigger_workflow.ps1"
if (-not (Test-Path $SourceScript)) {
    throw "找不到 $SourceScript"
}

$InstallDir = Join-Path $env:LOCALAPPDATA "FDC-Scheduler"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null

$LocalPs1 = Join-Path $InstallDir "trigger_workflow.ps1"
Copy-Item -Path $SourceScript -Destination $LocalPs1 -Force

# 用 4 行 VBScript 包裝 PowerShell，確保排程觸發時完全不會閃現黑色命令列視窗
$VbsPath = Join-Path $InstallDir "run_hidden.vbs"
$VbsContent = @'
Set shell = CreateObject("WScript.Shell")
job = WScript.Arguments(0)
script = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName) & "\trigger_workflow.ps1"
shell.Run "powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File """ & script & """ -Job " & job, 0, False
'@
Set-Content -Path $VbsPath -Value $VbsContent -Encoding ASCII

$settings = New-ScheduledTaskSettingsSet `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 5) `
    -MultipleInstances IgnoreNew

$tasks = @(
    @{
        Name        = "FDC-TW-Intraday-Quotes"
        Job         = "tw_quotes"
        DaysOfWeek  = @("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
        At          = "08:58"
        Description = "觸發 GitHub Actions 台股盤中每15分鐘自動更新迴圈（08:58 啟動，雲端跑到 13:50+ 收盤）"
    },
    @{
        Name        = "FDC-US-Close-Quotes"
        Job         = "us_quotes"
        DaysOfWeek  = @("Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")
        At          = "06:30"
        Description = "觸發 GitHub Actions 美股收盤報價更新"
    },
    @{
        Name        = "FDC-TW-Market-Scan"
        Job         = "market_scan"
        DaysOfWeek  = @("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
        At          = "14:35"
        Description = "觸發 GitHub Actions 台股盤後全市場黑馬掃描"
    }
)

foreach ($t in $tasks) {
    $action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "`"$VbsPath`" $($t.Job)"
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $t.DaysOfWeek -At $t.At
    Register-ScheduledTask `
        -TaskName $t.Name `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Description $t.Description `
        -Force | Out-Null
    Write-Output "已註冊排程：$($t.Name)（$($t.DaysOfWeek -join ',') $($t.At)）"
}

Write-Output ""
Write-Output "安裝位置：$InstallDir"
Write-Output "執行紀錄：$(Join-Path $InstallDir 'trigger.log')"
