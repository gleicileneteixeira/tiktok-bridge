# Cria/atualiza o atalho "TikTok Motor" na area de trabalho.
# Um clique nele liga o robo (se estiver desligado) e abre o painel.
# O icone e gerado aqui na maquina por gerar-icone.ps1 (o .ico
# binario nao viaja no Git). Atalhos antigos com outros nomes sao
# removidos para nao duplicar: fica so o "TikTok Motor".
$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath('Desktop')
$icone = Join-Path $dir 'robo-tiktok.ico'

try {
  & (Join-Path $dir 'gerar-icone.ps1') -Saida $icone
} catch {
  Write-Host "Nao consegui gerar o icone agora; o atalho nasce sem desenho."
}

$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut((Join-Path $desktop 'TikTok Motor.lnk'))
$lnk.TargetPath = Join-Path $dir '4-ABRIR-PAINEL.bat'
$lnk.WorkingDirectory = $dir
if (Test-Path $icone) { $lnk.IconLocation = $icone + ',0' }
$lnk.Description = 'TikTok Motor - ligar o robo e abrir o painel'
$lnk.Save()

foreach ($antigo in @('Robo TikTok.lnk', 'Motor TikTok.lnk')) {
  $caminhoAntigo = Join-Path $desktop $antigo
  if (Test-Path $caminhoAntigo) { Remove-Item $caminhoAntigo -Force }
}

Write-Host "Atalho criado na area de trabalho: TikTok Motor"
