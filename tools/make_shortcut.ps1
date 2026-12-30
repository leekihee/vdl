<#
.SYNOPSIS
  vdl GUI 바탕화면 바로가기를 만듭니다.

.DESCRIPTION
  프로젝트를 다른 곳으로 옮겼거나 바로가기를 지웠을 때 다시 만드는 용도입니다.

  주의: WScript.Shell COM 은 경로를 시스템 ANSI 코드페이지로 변환합니다.
  바탕화면 폴더 이름이 한글인데 ANSI 코드페이지가 한국어가 아니면(이 PC 는 cp1252)
  저장이 실패합니다. 그래서 ASCII 임시 경로에 만든 뒤 .NET 으로 옮깁니다.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File tools\make_shortcut.ps1
#>
param(
  [string]$ProjectDir = (Split-Path -Parent $PSScriptRoot),
  [string]$Name = "vdl 동영상 다운로더"
)
$ErrorActionPreference = "Stop"

$target = Join-Path $ProjectDir ".venv\Scripts\vdl-gui.exe"
$icon   = Join-Path $ProjectDir "assets\vdl.ico"

if (-not (Test-Path -LiteralPath $target)) {
  throw "vdl-gui.exe 가 없습니다: $target`n먼저 .venv\Scripts\python.exe -m pip install -e . 를 실행하세요."
}
if (-not (Test-Path -LiteralPath $icon)) {
  throw "아이콘이 없습니다: $icon`n먼저 .venv\Scripts\python.exe tools\make_icon.py assets\vdl.ico 를 실행하세요."
}

$desktop = [Environment]::GetFolderPath('Desktop')
if (-not (Test-Path -LiteralPath $desktop)) { throw "바탕화면 폴더를 찾을 수 없습니다: $desktop" }

$staging = Join-Path ([System.IO.Path]::GetTempPath()) ("vdlgui_" + [guid]::NewGuid().ToString("N") + ".lnk")

$shell = New-Object -ComObject WScript.Shell
$sc = $shell.CreateShortcut($staging)
$sc.TargetPath       = $target
$sc.WorkingDirectory = $ProjectDir
$sc.IconLocation     = $icon + ",0"
$sc.Description      = "Find and download streaming video from a web page"
$sc.WindowStyle      = 1
$sc.Save()

$linkPath = [System.IO.Path]::Combine($desktop, $Name + ".lnk")
if ([System.IO.File]::Exists($linkPath)) { [System.IO.File]::Delete($linkPath) }
[System.IO.File]::Move($staging, $linkPath)

if (-not [System.IO.File]::Exists($linkPath)) { throw "바로가기 생성에 실패했습니다." }
Write-Output "바로가기를 만들었습니다."
Write-Output ("  " + $linkPath)
Write-Output ("  -> " + $target)
