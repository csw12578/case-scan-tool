param(
  [Parameter(Mandatory = $true)][string]$Path,
  [Parameter(Mandatory = $true)][string]$OutJson,
  [string]$PreviewDir = "",
  [double]$Scale = 1.6,
  [string]$Language = "zh-Hans-CN",
  [int[]]$Rotations = @(0, 90, 180, 270)
)

# 本地 Windows OCR/PDF 桥：不联网、不调用模型。
# 输入 PDF 整份读入内存后交给 Windows.Data.Pdf，避免中文/方括号路径导致 WinRT 失败。
# 每页按页面当前显示方向渲染一次，再顺时针软件旋转 0/90/180/270 度分别 OCR。
# OCR 原文只写入本地 OutJson，由 Python 端读取；本脚本不向 stdout 打印正文。
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

function Await-Op($op, $type) {
  $asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
      $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
      $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    })[0]
  $asTask = $asTaskGeneric.MakeGenericMethod($type)
  $task = $asTask.Invoke($null, @($op))
  $task.Wait(-1) | Out-Null
  return $task.Result
}

function Await-Action($op) {
  $asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
      $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
      $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction'
    })[0]
  $task = $asTaskAction.Invoke($null, @($op))
  $task.Wait(-1) | Out-Null
}

function Bytes-To-WinRTStream([byte[]]$bytes) {
  $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
  $writer = New-Object Windows.Storage.Streams.DataWriter($stream)
  $writer.WriteBytes($bytes)
  [void](Await-Op ($writer.StoreAsync()) ([uint32]))
  [void](Await-Op ($writer.FlushAsync()) ([bool]))
  [void]$writer.DetachStream()
  $writer.Dispose()
  $stream.Seek(0) | Out-Null
  return $stream
}

function Read-WinRTStreamBytes($stream) {
  $stream.Seek(0) | Out-Null
  $reader = New-Object Windows.Storage.Streams.DataReader($stream)
  $length = [uint32]$stream.Size
  [void](Await-Op ($reader.LoadAsync($length)) ([uint32]))
  $bytes = New-Object byte[] $length
  $reader.ReadBytes($bytes)
  $reader.Dispose()
  return ,$bytes
}

function Convert-RotatedPng([byte[]]$png, [int]$degrees) {
  $input = New-Object System.IO.MemoryStream(,$png)
  $image = [System.Drawing.Image]::FromStream($input)
  try {
    switch ($degrees) {
      90  { $image.RotateFlip([System.Drawing.RotateFlipType]::Rotate90FlipNone) }
      180 { $image.RotateFlip([System.Drawing.RotateFlipType]::Rotate180FlipNone) }
      270 { $image.RotateFlip([System.Drawing.RotateFlipType]::Rotate270FlipNone) }
    }
    $output = New-Object System.IO.MemoryStream
    try {
      $image.Save($output, [System.Drawing.Imaging.ImageFormat]::Png)
      return ,$output.ToArray()
    } finally { $output.Dispose() }
  } finally {
    $image.Dispose()
    $input.Dispose()
  }
}

function Invoke-OcrPng([byte[]]$png) {
  $stream = Bytes-To-WinRTStream $png
  try {
    $decoder = Await-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await-Op ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
      $result = Await-Op ($script:engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
      return [string]$result.Text
    } finally { if ($bitmap) { $bitmap.Dispose() } }
  } finally { $stream.Dispose() }
}

$result = [ordered]@{ ok = $false; engine = $Language; pages = @(); error = "" }
$ocrForCurrentPage = @{}
$exitCode = 0
try {
  Add-Type -AssemblyName System.Runtime.WindowsRuntime
  Add-Type -AssemblyName System.Drawing
  [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
  [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
  [Windows.Storage.Streams.DataWriter, Windows.Storage.Streams, ContentType = WindowsRuntime] | Out-Null
  [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime] | Out-Null
  [Windows.Media.Ocr.OcrEngine, Windows.Media, ContentType = WindowsRuntime] | Out-Null
  [Windows.Media.Ocr.OcrResult, Windows.Media, ContentType = WindowsRuntime] | Out-Null
  [Windows.Globalization.Language, Windows.Globalization, ContentType = WindowsRuntime] | Out-Null
  [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime] | Out-Null
  [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType = WindowsRuntime] | Out-Null

  $languageTag = New-Object Windows.Globalization.Language -ArgumentList $Language
  $script:engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($languageTag)
  if ($null -eq $script:engine) {
    throw "Windows OCR language engine unavailable: $Language"
  }
  if ($PreviewDir) { [void][IO.Directory]::CreateDirectory($PreviewDir) }
  $pdfBytes = [IO.File]::ReadAllBytes([IO.Path]::GetFullPath($Path))
  $pdfStream = Bytes-To-WinRTStream $pdfBytes
  try {
    $pdf = Await-Op ([Windows.Data.Pdf.PdfDocument]::LoadFromStreamAsync($pdfStream)) ([Windows.Data.Pdf.PdfDocument])
    for ($i = 0; $i -lt $pdf.PageCount; $i++) {
      $page = $pdf.GetPage($i)
      try {
        $render = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
        try {
          $opts = New-Object Windows.Data.Pdf.PdfPageRenderOptions
          $opts.DestinationWidth = [uint32]([math]::Round($page.Size.Width * $Scale))
          Await-Action ($page.RenderToStreamAsync($render, $opts))
          $basePng = Read-WinRTStreamBytes $render
        } finally { $render.Dispose() }
        $pageNo = $i + 1
        $previewName = ""
        if ($PreviewDir) {
          $previewName = ("page_{0:d4}.png" -f $pageNo)
          [IO.File]::WriteAllBytes((Join-Path $PreviewDir $previewName), $basePng)
        }
        # 注意：变量不分大小写，不能与顶部的 [int[]]$Rotations 参数同名；
        # 且这里用固定的有序字典逐角度落值，最后整体放进页记录。
        $ocrForCurrentPage.Clear()
        foreach ($deg in $Rotations) {
          try {
            if ($deg -eq 0) { $png = $basePng } else { $png = Convert-RotatedPng $basePng $deg }
            $textForAngle = [string](Invoke-OcrPng $png)
            $ocrForCurrentPage["$deg"] = $textForAngle
          } catch {
            $result["ocr_warning"] = [string]$_.Exception.Message
            $ocrForCurrentPage["$deg"] = ""
          }
        }
        $result.pages += [ordered]@{
          page = $pageNo
          width = [int]$page.Size.Width
          height = [int]$page.Size.Height
          preview = $previewName
          ocr = $ocrForCurrentPage.Clone()
        }
      } finally { $page.Dispose() }
    }
    $result.ok = $true
  } finally {
    # PdfDocument 是 WinRT 聚合对象，没有可调用的 Dispose；由 GC 回收。
    $pdfStream.Dispose()
  }
} catch {
  $where = [string]$_.InvocationInfo.PositionMessage
  $result.error = [string]$_.Exception.Message + " @ " + ($where -replace "\s+", " ").Trim()
  $exitCode = 1
}

$json = $result | ConvertTo-Json -Depth 8 -Compress
$tmp = "$OutJson.partial"
[IO.File]::WriteAllText($tmp, $json, (New-Object System.Text.UTF8Encoding($false)))
if (Test-Path -LiteralPath $OutJson) { [IO.File]::Delete($OutJson) }
[IO.File]::Move($tmp, $OutJson)
exit $exitCode
