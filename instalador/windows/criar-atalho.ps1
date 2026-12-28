# Cria atalho "Robo TikTok" na area de trabalho, com icone.
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath('Desktop')
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut((Join-Path $desktop 'Robo TikTok.lnk'))
$lnk.TargetPath = Join-Path $dir '4-ABRIR-PAINEL.bat'
$lnk.WorkingDirectory = $dir
$lnk.IconLocation = (Join-Path $dir 'robo-tiktok.ico') + ',0'
$lnk.Description = 'Robo TikTok - abrir painel'
$lnk.Save()
Write-Host "Atalho criado na area de trabalho: Robo TikTok"
