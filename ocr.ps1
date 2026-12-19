$ErrorActionPreference='Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime] | Out-Null
[Windows.Graphics.Imaging.BitmapDecoder,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime] | Out-Null
$op = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation' + [char]96 + '1' })[0]
function Read-AsyncResult($AsyncOperation, $ReturnType){
    $task = $op.MakeGenericMethod($ReturnType).Invoke($null,@($AsyncOperation))
    return $task.GetAwaiter().GetResult()
}
$lang = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]::new('zh-Hans-CN')
$ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if ($null -eq $ocr) { throw 'Chinese OCR unavailable' }
function Read-Frame([string]$Path){
    $item=Read-AsyncResult ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
    $inputStream=Read-AsyncResult ($item.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
    $decoder=Read-AsyncResult ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($inputStream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $image=Read-AsyncResult ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result=Read-AsyncResult ($ocr.RecognizeAsync($image)) ([Windows.Media.Ocr.OcrResult])
    $lines= @(foreach ($line in $result.Lines) {
      $pairs= @(foreach ($word in $line.Words) {
        $b=$word.BoundingRect
        ,@($word.Text,$b.X,$b.Y,$b.Width,$b.Height)
      })
      ,$pairs
    })
    $image.Dispose()
    $inputStream.Dispose()
    $json=ConvertTo-Json -InputObject $lines -Compress -Depth 6
    [Console]::WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($json)))
}
while($encoded=[Console]::ReadLine()) {
    Read-Frame ([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($encoded)))
}
