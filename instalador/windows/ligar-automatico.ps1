param([string]$Acao = "ligar")
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$startup = [Environment]::GetFolderPath('Startup')
$atalho = Join-Path $startup 'TikTok Motor.lnk'
$antigo = Join-Path $startup 'Robo TikTok.lnk'
if (Test-Path $antigo) { Remove-Item $antigo -Force }
if ($Acao -eq "desligar") {
  if (Test-Path $atalho) { Remove-Item $atalho -Force }
  Write-Host "Pronto: o robo NAO liga mais sozinho ao ligar o computador."
  Write-Host "Para ligar na mao, clique no icone TikTok Motor da area de trabalho."
  exit 0
}
$icone = Join-Path $dir 'robo-tiktok.ico'
try { & (Join-Path $dir 'gerar-icone.ps1') -Saida $icone } catch { }
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut($atalho)
$lnk.TargetPath = Join-Path $dir 'iniciar-automatico.bat'
$lnk.WorkingDirectory = $dir
if (Test-Path $icone) { $lnk.IconLocation = $icone + ',0' }
$lnk.WindowStyle = 7
$lnk.Description = 'TikTok Motor - ligar sozinho'
$lnk.Save()
# Docker Desktop tambem acorda com o Windows, se estiver instalado.
$dockerExe = Join-Path $env:ProgramFiles 'Docker\Docker\Docker Desktop.exe'
if (Test-Path $dockerExe) {
  $runKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run'
  Set-ItemProperty -Path $runKey -Name 'Docker Desktop' -Value ('"' + $dockerExe + '"')
}
Write-Host "Pronto: ao ligar o notebook/computador, o robo liga sozinho."
Write-Host "Para desfazer, clique em 6-NAO-LIGAR-AUTOMATICO.bat"
