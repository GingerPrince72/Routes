param([string]$ImagePath)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStreamWithContentType,Windows.Storage.Streams,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult,Windows.Media.Ocr,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1' } | Select-Object -First 1
function Wait-Operation($operation,[type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null,@($operation))
    if (-not $task.Wait(5000)) { throw 'Windows OCR timed out' }
    return $task.Result
}
$reader = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $reader) { throw 'No Windows OCR language is installed' }
if (-not $ImagePath) { $reader.RecognizerLanguage.LanguageTag; exit }
$file = Wait-Operation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
$stream = Wait-Operation ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
$bitmap = $null
try {
    $decoder = Wait-Operation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Wait-Operation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $ocr = Wait-Operation ($reader.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $rows = @(foreach ($line in $ocr.Lines) {
        $word = @($line.Words)
        if ($word.Count -eq 0) { continue }
        $left = [Math]::Floor(($word | ForEach-Object {$_.BoundingRect.X} | Measure-Object -Minimum).Minimum)
        $top = [Math]::Floor(($word | ForEach-Object {$_.BoundingRect.Y} | Measure-Object -Minimum).Minimum)
        $right = [Math]::Ceiling(($word | ForEach-Object {$_.BoundingRect.X + $_.BoundingRect.Width} | Measure-Object -Maximum).Maximum)
        $bottom = [Math]::Ceiling(($word | ForEach-Object {$_.BoundingRect.Y + $_.BoundingRect.Height} | Measure-Object -Maximum).Maximum)
        [PSCustomObject]@{text=$line.Text;left=$left;top=$top;right=$right;bottom=$bottom}
    })
    [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
    ConvertTo-Json -InputObject $rows -Compress
} finally {
    if ($bitmap) { $bitmap.Dispose() }
    $stream.Dispose()
}
