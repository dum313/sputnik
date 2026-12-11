"""Build and verify a release APK offline with Android SDK build-tools 36.0.0 and a JDK."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--keystore", type=Path, required=True, help="Private PKCS12 or JKS file outside the source tree")
    parser.add_argument("--password-file", type=Path, required=True, help="Private file containing the signing password")
    parser.add_argument("--alias", default="sputnik")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    src = root / "src/main"
    for private in (args.keystore, args.password_file):
        resolved = private.resolve(strict=True)
        if resolved.is_relative_to(root.parent) or resolved.stat().st_mode & 0o077:
            parser.error("Keep signing material private, outside the source tree (chmod 600).")
    sdk = Path(os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or Path.home() / "Library/Android/sdk")
    tools = sdk / "build-tools/36.0.0"
    platform = sdk / "platforms/android-35/android.jar"
    jdk = os.environ.get("JAVA_HOME")
    javac = Path(jdk) / "bin/javac" if jdk else "javac"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".sputnik-build-", dir=args.output.parent) as temp:
        work = Path(temp)
        classes = work / "classes"
        classes.mkdir()
        generated = work / "generated"
        generated.mkdir()
        mixed = work / "resources.apk"
        aligned = work / "aligned.apk"
        release = work / "release.apk"

        def run(*command):
            subprocess.run([str(part) for part in command], check=True)

        run(tools / "aapt2", "compile", "--dir", src / "res", "-o", work / "resources.zip")
        run(tools / "aapt2", "link", "-o", mixed, "-I", platform,
            "--manifest", src / "AndroidManifest.xml", "--java", generated, work / "resources.zip")
        run(javac, "-source", "8", "-target", "8", "-Xlint:-options", "-encoding", "UTF-8", "-g:source,lines",
            "-bootclasspath", os.pathsep.join(map(str, (tools / "core-lambda-stubs.jar", platform))), "-d", classes, *sorted((src / "java").rglob("*.java")),
            *sorted(generated.rglob("*.java")))
        with ZipFile(work / "classes.jar", "w") as jar:
            for file in sorted(classes.rglob("*.class")):
                jar.write(file, file.relative_to(classes))
        run(tools / "d8", "--min-api", "26", "--lib", platform, "--output", work, work / "classes.jar")
        with ZipFile(mixed, "a") as apk:
            apk.writestr(ZipInfo("classes.dex"), (work / "classes.dex").read_bytes(), compress_type=ZIP_DEFLATED)
        run(tools / "zipalign", "-f", "4", mixed, aligned)
        run(tools / "apksigner", "sign", "--ks", args.keystore, "--ks-key-alias", args.alias,
            "--ks-pass", "file:" + str(args.password_file.resolve()), "--v1-signing-enabled", "false", "--v4-signing-enabled", "false", "--out", release, aligned)
        run(tools / "apksigner", "verify", "--verbose", release)
        os.replace(release, args.output)
        print(args.output.resolve())


if __name__ == "__main__":
    main()
