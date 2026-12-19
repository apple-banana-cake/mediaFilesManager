"""Offline APK build. Supply JAVA_HOME, MFM_BUILD_TOOLS and MFM_PLATFORM on other machines."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import zipfile
from xml.etree import ElementTree

SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parent
TOOLS = ROOT.parent / "pocket-arcade" / ".toolchain"
EXE = ".exe" if os.name == "nt" else ""


def locate(name, subdir):
    if os.environ.get(name):
        return Path(os.environ[name]).resolve()
    sdk = os.environ.get("ANDROID_SDK_ROOT") or os.environ.get("ANDROID_HOME")
    if sdk and subdir != "jdk":
        path = Path(sdk) / ("platforms/android-35" if subdir == "platform" else "build-tools/35.0.0")
        if path.is_dir():
            return path
    candidates = sorted(p for p in (TOOLS / subdir).glob("*") if p.is_dir())
    if not candidates:
        raise SystemExit("请配置 " + name)
    return candidates[-1]


def build():
    jdk = locate("JAVA_HOME", "jdk") / "bin"
    tools = locate("MFM_BUILD_TOOLS", "build-tools")
    platform = locate("MFM_PLATFORM", "platform") / "android.jar"
    java = jdk / ("java" + EXE)
    aapt, align = (tools / (tool + EXE) for tool in ("aapt2", "zipalign"))
    signer = tools / "lib/apksigner.jar"
    base = ROOT / "build"
    base.mkdir(exist_ok=True)
    keys = ROOT / ".android-signing"
    keys.mkdir(exist_ok=True, mode=0o700)
    key, password = keys / "library.p12", keys / "password"
    with tempfile.TemporaryDirectory(dir=base) as folder:
        work = Path(folder)

        def run(*args, **options):
            subprocess.run([str(arg) for arg in args], cwd=work, check=True, **options)

        assets = work / "assets"
        assets.mkdir()
        static = ROOT / "app/src/web/static"
        for pattern in ("*.js", "*.css", "*.html", "app-icon.svg", "guide-images/*.webp"):
            for path in static.glob(pattern):
                if path.name.startswith("connect-chrome"):
                    continue
                target = assets / path.relative_to(static)
                target.parent.mkdir(exist_ok=True)
                shutil.copyfile(path, target)
        for name in ("shortcut-keys.js", "scrollbars.css", "scrollbars.js"):
            shutil.copyfile(ROOT / "app/extension" / name, assets / name)
        for path in (SOURCE / "assets").iterdir():
            if path.is_file():
                shutil.copyfile(path, assets / path.name)
        # Ship the version inside the signed APK. The paired computer can read
        # it without installing an SDK or relying on a separate release file.
        manifest = ElementTree.parse(SOURCE / "AndroidManifest.xml").getroot()
        android = "{http://schemas.android.com/apk/res/android}"
        release = dict(package=manifest.attrib["package"],
                       code=int(manifest.attrib[android + "versionCode"]),
                       version=manifest.attrib[android + "versionName"])
        (assets / "release.json").write_text(json.dumps(release), encoding="utf-8")
        run(aapt, "compile", "--dir", SOURCE / "res", "-o", "compiled.zip")
        run(aapt, "link", "-I", platform, "--manifest", SOURCE / "AndroidManifest.xml",
            "-A", assets, "-o", "resources.apk", "compiled.zip")
        classes = work / "classes"
        classes.mkdir()
        run(jdk / ("javac" + EXE), "-encoding", "UTF-8", "-source", "8", "-target", "8",
            "-bootclasspath", str(platform) + os.pathsep + str(tools / "core-lambda-stubs.jar"),
            "-d", classes, *sorted((SOURCE / "src").rglob("*.java")))
        run(java, "-cp", tools / "lib/d8.jar", "com.android.tools.r8.D8", "--min-api", 26,
            "--release", "--lib", platform, "--output", work, *sorted(classes.rglob("*.class")))
        with zipfile.ZipFile(work / "resources.apk") as res, zipfile.ZipFile(work / "app.apk", "w") as out:
            for item in res.infolist():
                out.writestr(item.filename, res.read(item), compress_type=item.compress_type)
            out.write(work / "classes.dex", "classes.dex")
        run(align, "-f", 4, "app.apk", "aligned.apk")
        if not key.exists() and not password.exists():
            password.write_text(secrets.token_urlsafe(32), encoding="ascii")
            run(jdk / ("keytool" + EXE), "-genkeypair", "-alias", "library", "-keyalg", "RSA",
                "-storetype", "PKCS12", "-keysize", 3072, "-validity", 10000, "-dname", "CN=Media Library",
                "-keystore", key, "-storepass:file", password)
        run(java, "-jar", signer, "sign", "--ks", key, "--ks-pass", "file:" + str(password),
            "--v4-signing-enabled", "false", "--out", "signed.apk", "aligned.apk")
        run(java, "-jar", signer, "verify", "--verbose", "--print-certs", "signed.apk")
        run(align, "-c", 4, "signed.apk")
        run(aapt, "dump", "badging", "signed.apk")
        target = ROOT / "dist/MediaFilesManager.apk"
        target.parent.mkdir(exist_ok=True)
        os.replace(work / "signed.apk", target)
        print(target)


if __name__ == "__main__":
    build()
