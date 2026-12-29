# Gera o icone do TikTok Motor aqui na maquina, com o simbolo real
# do TikTok: o mesmo desenho oficial do painel
# (ponte/app/caixinha.py, _TIKTOK_PATH), branco sobre copias ciano
# (#25F4EE) e vermelha (#FE2C55) deslocadas, fundo preto como no
# aplicativo. Nada de nota musical generica.
# O .ico e binario e nao viaja bem no Git; por isso ele nasce deste
# script de texto na instalacao. Os pontos abaixo sao o caminho
# oficial achatado num quadro de 256x256.
# Caminho oficial (viewBox 0 0 24 24):
# M19.59 6.69a4.83 4.83 0 0 1-3.77-4.25V2h-3.45v13.67a2.89 2.89
# 0 0 1-5.2 1.74 2.89 2.89 0 0 1 2.31-4.64 2.93 2.93 0 0 1 .88.13
# V9.4a6.84 6.84 0 0 0-1-.05A6.33 6.33 0 0 0 5 20.1a6.34 6.34 0
# 0 0 10.86-4.43v-7a8.16 8.16 0 0 0 4.77 1.52v-3.4a4.85 4.85 0 0
# 1-1-.1z
param([string]$Saida = "")

$dir = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Saida) { $Saida = Join-Path $dir 'robo-tiktok.ico' }

Add-Type -AssemblyName System.Drawing

$pontosTexto = @(
  "200.9,77.0 193.9,74.9 187.3,71.7 181.4,67.6 176.1,62.5 171.7,56.7",
  "168.3,50.3 165.9,43.4 164.7,36.2 164.7,32.0 131.6,32.0 131.6,163.2",
  "131.2,167.5 130.2,171.8 128.6,175.8 126.3,179.5 123.5,182.8 120.3,185.6",
  "116.6,187.9 112.6,189.6 108.4,190.6 104.1,191.0 99.8,190.7 95.6,189.8",
  "91.5,188.2 87.8,185.9 84.5,183.2 81.6,179.9 79.3,176.2 77.5,172.2",
  "76.4,167.9 76.0,163.5 76.3,159.2 77.2,154.9 78.9,150.8 81.1,147.0",
  "84.0,143.6 87.3,140.8 91.1,138.4 95.1,136.8 99.4,135.7 103.8,135.4",
  "104.9,135.4 105.9,135.5 107.0,135.6 108.1,135.7 109.1,135.9 110.2,136.1",
  "111.2,136.3 112.3,136.6 112.3,103.0 111.1,102.9 109.9,102.8 108.7,102.7",
  "107.5,102.6 106.3,102.6 105.1,102.5 103.9,102.5 102.7,102.6 93.3,103.5",
  "84.3,105.9 75.7,109.7 67.8,114.7 60.7,120.9 54.7,128.1 49.9,136.2",
  "46.4,144.9 44.2,154.0 43.5,163.4 44.2,172.7 46.4,181.8 49.9,190.5",
  "54.8,198.6 60.8,205.8 68.0,212.0 76.2,217.1 85.0,220.8 94.3,223.1",
  "103.8,223.9 113.4,223.3 122.7,221.1 131.5,217.5 139.7,212.5 147.0,206.3",
  "153.3,199.1 158.3,190.9 162.0,182.1 164.3,172.8 165.1,163.2 165.1,96.0",
  "170.2,99.4 175.5,102.3 181.1,104.8 186.8,106.9 192.7,108.6 198.7,109.7",
  "204.7,110.4 210.8,110.6 210.8,78.0 209.6,78.0 208.4,77.9 207.2,77.9",
  "206.0,77.8 204.8,77.6 203.6,77.5 202.4,77.3 201.2,77.0 200.9,77.0"
) -join ' '

function Novo-QuadradoArredondado([float]$x, [float]$y, [float]$largura, [float]$altura, [float]$raio) {
  $caminho = New-Object System.Drawing.Drawing2D.GraphicsPath
  $d = $raio * 2
  $caminho.AddArc($x, $y, $d, $d, 180, 90)
  $caminho.AddArc($x + $largura - $d, $y, $d, $d, 270, 90)
  $caminho.AddArc($x + $largura - $d, $y + $altura - $d, $d, $d, 0, 90)
  $caminho.AddArc($x, $y + $altura - $d, $d, $d, 90, 90)
  $caminho.CloseFigure()
  return $caminho
}

function Desenhar-Simbolo($grafico, [float]$dx, [float]$dy, $cor) {
  $cultura = [System.Globalization.CultureInfo]::InvariantCulture
  $pontos = @()
  foreach ($par in ($pontosTexto -split ' ')) {
    $xy = $par -split ','
    $pontos += New-Object System.Drawing.PointF(
      ([float]::Parse($xy[0], $cultura) + $dx),
      ([float]::Parse($xy[1], $cultura) + $dy))
  }
  $pincel = New-Object System.Drawing.SolidBrush($cor)
  $grafico.FillPolygon($pincel, $pontos)
  $pincel.Dispose()
}

# Desenha uma vez em 256x256 e reduz para os tamanhos do icone.
# Deslocamentos iguais aos do painel: ciano (-.8,.8) e vermelho
# (.8,-.8) no viewBox de 24, ou seja, cerca de 7 pixels aqui.
$base = New-Object System.Drawing.Bitmap(256, 256)
$g = [System.Drawing.Graphics]::FromImage($base)
$g.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
$pincelFundo = New-Object System.Drawing.SolidBrush(
  [System.Drawing.Color]::FromArgb(255, 0, 0, 0))
$g.FillPath($pincelFundo, (Novo-QuadradoArredondado 4 4 248 248 52))
Desenhar-Simbolo $g -7 7 ([System.Drawing.Color]::FromArgb(255, 37, 244, 238))
Desenhar-Simbolo $g 7 -7 ([System.Drawing.Color]::FromArgb(255, 254, 44, 85))
Desenhar-Simbolo $g 0 0 ([System.Drawing.Color]::White)
$g.Dispose()
$pincelFundo.Dispose()

# Monta o .ico: cabecalho (reservado 0, tipo 1) + uma entrada por
# tamanho, cada imagem guardada como PNG dentro do arquivo.
$tamanhos = @(16, 32, 48, 64, 128, 256)
$pngs = @()
foreach ($tamanho in $tamanhos) {
  $img = New-Object System.Drawing.Bitmap($tamanho, $tamanho)
  $gi = [System.Drawing.Graphics]::FromImage($img)
  $gi.InterpolationMode = [System.Drawing.Drawing2D.InterpolationMode]::HighQualityBicubic
  $gi.DrawImage($base, 0, 0, $tamanho, $tamanho)
  $gi.Dispose()
  $memoria = New-Object System.IO.MemoryStream
  $img.Save($memoria, [System.Drawing.Imaging.ImageFormat]::Png)
  $pngs += , $memoria.ToArray()
  $memoria.Dispose()
  $img.Dispose()
}
$base.Dispose()

$arquivo = [System.IO.File]::Create($Saida)
$escritor = New-Object System.IO.BinaryWriter($arquivo)
$escritor.Write([uint16]0)                 # reservado
$escritor.Write([uint16]1)                 # tipo 1 = icone
$escritor.Write([uint16]$tamanhos.Count)
$deslocamento = 6 + (16 * $tamanhos.Count)
for ($i = 0; $i -lt $tamanhos.Count; $i++) {
  $lado = $tamanhos[$i]
  if ($lado -ge 256) { $lado = 0 }         # 0 no .ico significa 256
  $escritor.Write([byte]$lado)             # largura
  $escritor.Write([byte]$lado)             # altura
  $escritor.Write([byte]0)                 # cores da paleta
  $escritor.Write([byte]0)                 # reservado
  $escritor.Write([uint16]0)               # planos
  $escritor.Write([uint16]32)              # bits por pixel
  $escritor.Write([uint32]$pngs[$i].Length)
  $escritor.Write([uint32]$deslocamento)
  $deslocamento += $pngs[$i].Length
}
foreach ($png in $pngs) { $escritor.Write($png) }
$escritor.Dispose()
$arquivo.Dispose()

Write-Host "Icone gerado: $Saida"
