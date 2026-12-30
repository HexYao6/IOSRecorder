#!/usr/bin/env python3
"""Generates a flat Sileo/APT repository (Packages, Packages.gz, Release,
optional InRelease/Release.gpg) from the .deb files in a debs/ directory.

Pure standard library; parses each DEB's control archive directly so it works
both on Windows (local dry runs) and on the Ubuntu CI runner.

Usage:
  python3 scripts/build_sileo_repo.py --debs-dir REPO/debs --out-dir REPO
  python3 scripts/build_sileo_repo.py --debs-dir REPO/debs --out-dir REPO --gpg-sign
"""
import argparse
import gzip
import hashlib
import io
import lzma
import os
import subprocess
import sys
import tarfile
from email.utils import format_datetime
from datetime import datetime, timezone
from pathlib import Path

REPO_ORIGIN = "IOSRecorder"
REPO_LABEL = "IOSRecorder"
REPO_SUITE = "stable"
REPO_CODENAME = "ios"
REPO_ARCH = "iphoneos-arm64"
REPO_DESCRIPTION = "IOSRecorder Sileo repository"

PACKAGE_FIELD_ORDER = [
    "Package", "Name", "Version", "Architecture", "Depends", "Section",
    "Maintainer", "Author", "Installed-Size",
]


def read_ar_members(data):
    if not data.startswith(b"!<arch>\n"):
        raise ValueError("not an ar archive")
    offset = 8
    while offset + 60 <= len(data):
        header = data[offset:offset + 60]
        offset += 60
        name = header[0:16].decode("ascii", "replace").strip()
        size_text = header[48:58].decode("ascii", "replace").strip()
        try:
            size = int(size_text)
        except ValueError as exc:
            raise ValueError("bad ar member size: %r" % size_text) from exc
        body = data[offset:offset + size]
        offset += size + (size % 2)
        yield name.rstrip("/"), body


def decompress_control_tar(name, body):
    if name.endswith(".gz"):
        return gzip.decompress(body)
    if name.endswith(".xz") or name.endswith(".lzma"):
        return lzma.decompress(body)
    if name.endswith(".tar") or name == "control.tar":
        return body
    raise ValueError("unsupported control archive compression: %s" % name)


def parse_control_text(text):
    fields = {}
    current_key = None
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        if not raw_line.strip():
            continue
        if raw_line[0] in (" ", "\t") and current_key:
            fields[current_key] += "\n" + raw_line
            continue
        if ":" not in raw_line:
            continue
        key, value = raw_line.split(":", 1)
        current_key = key.strip()
        fields[current_key] = value.strip()
    return fields


def read_deb_control(deb_path):
    data = Path(deb_path).read_bytes()
    for name, body in read_ar_members(data):
        if name.startswith("control.tar"):
            raw_tar = decompress_control_tar(name, body)
            with tarfile.open(fileobj=io.BytesIO(raw_tar)) as tf:
                for member in tf.getmembers():
                    if member.name.lstrip("./") == "control":
                        text = tf.extractfile(member).read().decode("utf-8")
                        return parse_control_text(text)
            raise ValueError("control file missing inside %s" % deb_path)
    raise ValueError("control.tar member missing inside %s" % deb_path)


def hashes(path):
    data = Path(path).read_bytes()
    return {
        "size": len(data),
        "md5": hashlib.md5(data).hexdigest(),
        "sha1": hashlib.sha1(data).hexdigest(),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def build_packages(debs_dir):
    debs = sorted(Path(debs_dir).glob("*.deb"))
    if not debs:
        raise SystemExit("no .deb files found in %s" % debs_dir)
    stanzas = []
    for deb in debs:
        control = read_deb_control(deb)
        info = hashes(deb)
        lines = []
        for key in PACKAGE_FIELD_ORDER:
            if key in control:
                lines.append("%s: %s" % (key, control[key]))
        lines.append("Filename: debs/%s" % deb.name)
        lines.append("Size: %d" % info["size"])
        lines.append("MD5sum: %s" % info["md5"])
        lines.append("SHA1: %s" % info["sha1"])
        lines.append("SHA256: %s" % info["sha256"])
        description = control.get("Description", "")
        if description:
            lines.append("Description: %s" % description)
        stanzas.append("\n".join(lines))
    stanzas.sort()
    return ("\n\n".join(stanzas) + "\n").encode("utf-8")


def build_release(packages_bytes, packages_gz_bytes, version, date_text):
    entries = [
        ("Packages", packages_bytes),
        ("Packages.gz", packages_gz_bytes),
    ]
    lines = [
        "Origin: %s" % REPO_ORIGIN,
        "Label: %s" % REPO_LABEL,
        "Suite: %s" % REPO_SUITE,
        "Version: %s" % version,
        "Codename: %s" % REPO_CODENAME,
        "Architectures: %s" % REPO_ARCH,
        "Components: main",
        "Description: %s" % REPO_DESCRIPTION,
        "Date: %s" % date_text,
    ]
    for title, algorithm in (("MD5Sum", "md5"), ("SHA1", "sha1"), ("SHA256", "sha256")):
        lines.append("%s:" % title)
        for name, data in entries:
            digest = hashlib.new(algorithm, data).hexdigest()
            lines.append(" %s %d %s" % (digest, len(data), name))
    return ("\n".join(lines) + "\n").encode("utf-8")


def gzip_deterministic(data):
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(data)
    return buffer.getvalue()


def run_gpg(args, passphrase):
    cmd = ["gpg", "--batch", "--yes", "--pinentry-mode", "loopback", "--passphrase", passphrase] + args
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit("gpg failed (%s): %s" % (" ".join(args), proc.stderr.strip()))


def sign_outputs(out_dir, passphrase):
    release = str(Path(out_dir) / "Release")
    inrelease = str(Path(out_dir) / "InRelease")
    release_gpg = str(Path(out_dir) / "Release.gpg")
    run_gpg(["--clearsign", "-o", inrelease, release], passphrase)
    run_gpg(["--armor", "--detach-sign", "-o", release_gpg, release], passphrase)
    return inrelease, release_gpg


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debs-dir", required=True, help="directory containing .deb files (usually <repo>/debs)")
    parser.add_argument("--out-dir", required=True, help="repository root to write Packages/Release into")
    parser.add_argument("--version", default="", help="repository Version field (defaults to newest package version)")
    parser.add_argument("--gpg-sign", action="store_true", help="create InRelease and Release.gpg (requires imported key)")
    parser.add_argument("--passphrase-env", default="REPO_GPG_PASSPHRASE", help="env var holding the GPG passphrase")
    args = parser.parse_args()

    debs_dir = Path(args.debs_dir)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    packages = build_packages(debs_dir)
    packages_gz = gzip_deterministic(packages)

    versions = []
    for deb in sorted(debs_dir.glob("*.deb")):
        try:
            versions.append(read_deb_control(deb).get("Version", "0"))
        except Exception:  # noqa: BLE001
            pass
    repo_version = args.version or (sorted(versions)[-1] if versions else "0")
    date_text = format_datetime(datetime.now(timezone.utc))

    release = build_release(packages, packages_gz, repo_version, date_text)

    (out_dir / "Packages").write_bytes(packages)
    (out_dir / "Packages.gz").write_bytes(packages_gz)
    (out_dir / "Release").write_bytes(release)

    print("Packages: %d bytes (%d stanzas)" % (len(packages), packages.count(b"\nPackage:") + (1 if packages.startswith(b"Package:") else 0)))
    print("Packages.gz: %d bytes" % len(packages_gz))
    print("Release: %d bytes, Version=%s, Date=%s" % (len(release), repo_version, date_text))

    if args.gpg_sign:
        passphrase = os.environ.get(args.passphrase_env, "")
        if not passphrase:
            raise SystemExit("passphrase env var is empty: %s" % args.passphrase_env)
        inrelease, release_gpg = sign_outputs(out_dir, passphrase)
        print("Signed: %s (%d bytes), %s (%d bytes)" % (
            inrelease, Path(inrelease).stat().st_size, release_gpg, Path(release_gpg).stat().st_size))
    return 0


if __name__ == "__main__":
    sys.exit(main())
