#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
python=.venv/bin/python
dest="${DIST_DIR:-dist}"
"$python" prepare_model.py
"$python" -m PyInstaller --distpath "$dest" --clean --windowed --onedir --noupx \
    --name WeChatGroupExporter --icon icon.ico \
    --osx-bundle-identifier io.github.groupchat.exporter \
    --add-data 'checked.png:.' --add-data 'radio.png:.' --add-data 'rec.onnx:.' \
    --exclude-module tkinter --exclude-module PIL.ImageQt \
    --exclude-module matplotlib --exclude-module pandas --exclude-module scipy \
    main.py
"$dest/WeChatGroupExporter.app/Contents/MacOS/WeChatGroupExporter" --self-test
"$dest/WeChatGroupExporter.app/Contents/MacOS/WeChatGroupExporter" --test-key-settings
"$dest/WeChatGroupExporter.app/Contents/MacOS/WeChatGroupExporter" --test-order-preview
echo "自检通过。可以在 Finder 中打开 $dest/WeChatGroupExporter.app。"
