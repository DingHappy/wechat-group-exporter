$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $python)) {
        $python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
    }
    & $python prepare_windows.py
    if ($LASTEXITCODE -ne 0) { throw 'Model preparation failed' }
    & $python tests/check_search_model.py
    if ($LASTEXITCODE -ne 0) { throw 'Search model test failed' }
    $arguments = @(
        '--clean', '--noconfirm', '--onefile', '--windowed', '--noupx',
        '--name', 'WeChatGroupExporter', '--icon', 'icon.ico',
        '--collect-data', 'pypinyin',
        '--add-data', 'checked.png:.', '--add-data', 'radio.png:.',
        '--add-data', 'rec.onnx:.', '--add-data', 'windows-runtime/det.onnx:.',
        '--add-data', 'tests/portable_sample.png:.', '--add-data', 'tests/photo_menu_labels.png:.',
        '--add-data', 'windows-runtime/platform-tools/adb.exe:platform-tools',
        '--add-data', 'windows-runtime/platform-tools/AdbWinApi.dll:platform-tools',
        '--add-data', 'windows-runtime/platform-tools/AdbWinUsbApi.dll:platform-tools',
        '--add-data', 'windows-runtime/platform-tools/NOTICE.txt:platform-tools',
        '--add-data', 'windows-runtime/InputHelper.apk:.', '--add-data', 'windows-runtime/InputHelper.sha256:.',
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
