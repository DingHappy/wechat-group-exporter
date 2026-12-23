"""Build-time downloads only. Include the three ADB binaries and their notice."""

import hashlib
import os
import secrets
import subprocess
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

from prepare_model import prepare
from windows_runtime import ADB_FILES, ADB_VERSION, verified

OUT = Path(__file__).resolve().parent / "windows-runtime"
ARCHIVE_HASH = "4fe305812db074cea32903a489d061eb4454cbc90a49e8fea677f4b7af764918"
DETECTOR_HASH = "d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9"


def extract_adb(payload):
    if not verified(payload, ARCHIVE_HASH):
        raise ValueError("Android platform-tools archive checksum mismatch")
    with ZipFile(BytesIO(payload)) as archive:
        folder = OUT / "platform-tools"
        folder.mkdir(parents=True, exist_ok=True)
        for filename, expected in ADB_FILES.items():
            data = archive.read("platform-tools/" + filename)
            if not verified(data, expected):
                raise ValueError("Unexpected Android component: " + filename)
            (folder / filename).write_bytes(data)


def build_helper():
    """Compile the optional input helper from this checkout with a disposable test key."""
    sdk = Path(os.environ["ANDROID_HOME"])
    tools = max(
        (path for path in (sdk / "build-tools").iterdir()
         if path.name.replace(".", "").isdigit() and (path / "apksigner.bat").is_file()),
        key=lambda path: tuple(map(int, path.name.split("."))),
    )
    jar = max(
        (path for path in (sdk / "platforms").glob("android-*/android.jar")
         if path.parent.name[8:].isdigit()),
        key=lambda path: int(path.parent.name[8:]),
    )
    src = OUT.parent / "android-ime"
    with TemporaryDirectory() as scratch:
        work = Path(scratch)

        def run(*args, **kwargs):
            subprocess.run(list(map(str, args)), cwd=work, check=True, **kwargs)

        run(tools / "aapt2.exe", "compile", "--dir", src / "res", "-o", "res.zip")
        run(tools / "aapt2.exe", "link", "-I", jar, "--manifest", src / "AndroidManifest.xml",
            "-o", "unsigned.apk", "res.zip")
        run("javac", "-source", "8", "-target", "8", "-encoding", "UTF-8",
            "-classpath", jar, "-d", work, src / "ExportIme.java")
        run(tools / "d8.bat", "--min-api", "26", "--lib", jar, *work.rglob("*.class"))
        with ZipFile(work / "unsigned.apk", "a") as apk:
            apk.write(work / "classes.dex", "classes.dex")
        run(tools / "zipalign.exe", "-f", "4", "unsigned.apk", "aligned.apk")
        env = dict(os.environ, EXPORT_TEST_PASS=secrets.token_hex(20))
        run("keytool", "-genkeypair", "-alias", "helper", "-keyalg", "RSA", "-keysize", "2048",
            "-keystore", "test.p12", "-storetype", "PKCS12", "-validity", "3650",
            "-dname", "CN=Group Export Test Helper", "-storepass:env", "EXPORT_TEST_PASS",
            "-keypass:env", "EXPORT_TEST_PASS", env=env)
        run(tools / "apksigner.bat", "sign", "--ks", "test.p12", "--ks-pass",
            "env:EXPORT_TEST_PASS", "--out", "InputHelper.apk", "aligned.apk", env=env)
        run(tools / "apksigner.bat", "verify", "InputHelper.apk")
        data = (work / "InputHelper.apk").read_bytes()
        (OUT / "InputHelper.apk").write_bytes(data)
        (OUT / "InputHelper.sha256").write_text(hashlib.sha256(data).hexdigest(), encoding="ascii")
    print("Verified optional Android input helper built from source.")


if __name__ == "__main__":
    prepare()
    prepare(OUT / "det.onnx", "rapidocr_onnxruntime/models/ch_PP-OCRv4_det_infer.onnx", DETECTOR_HASH)
    build_helper()
    url = f"https://dl.google.com/android/repository/platform-tools_r{ADB_VERSION}-win.zip"
    with urlopen(url, timeout=90) as response:
        extract_adb(response.read())
    print(f"Verified ADB {ADB_VERSION} and offline OCR models.")
