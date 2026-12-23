$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        $python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
    }
    & $python prepare_model.py
    if ($LASTEXITCODE -ne 0) { throw 'Model preparation failed' }
    & $python tests/check_search_model.py
    if ($LASTEXITCODE -ne 0) { throw 'Search model test failed' }
    $arguments = @(
        '--clean', '--noconfirm', '--onefile', '--windowed', '--noupx',
        '--name', 'WeChatGroupExporter', '--icon', 'icon.ico',
        '--collect-data', 'pypinyin',
        '--add-data', 'checked.png:.', '--add-data', 'radio.png:.',
        '--add-data', 'ocr.ps1:.', '--add-data', 'rec.onnx:.',
        '--exclude-module', 'tkinter',
        '--exclude-module', 'matplotlib', '--exclude-module', 'pandas',
        '--exclude-module', 'scipy', '--exclude-module', 'PySide6.QtNetwork',
        'main.py'
    )
    & $python -m PyInstaller @arguments
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed' }
} finally {
    Pop-Location
}
