#!/usr/bin/env python3
"""Build the standalone Windows portable zip for colleagues (no Python needed).

Produces dist/IOSRecorderConsole-<version>-win-x64.zip containing:
  IOSRecorderConsole/
    IOSRecorderConsole.exe (+ _internal/)
    tools/iproxy/            (from NuGet iMobileDevice-net, SHA256-verified)
    plugin/IOSRecorder_<ver>_iphoneos-arm64.deb
    licenses/
    使用说明.txt
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NUGET_URL = "https://api.nuget.org/v3-flatcontainer/imobiledevice-net/1.3.17/imobiledevice-net.1.3.17.nupkg"
NUGET_SHA256 = "c5e56223fb5be849f9f599b26898e459a985c9db90ecfe27121ed2eaa1e47b5b"
NATIVE_PREFIX = "runtimes/win-x64/native/"
KEEP_EXES = ("iproxy.exe", "idevice_id.exe", "ideviceinfo.exe")
SKIP_DLLS = ("imobiledevice-net-lighthouse.dll",)


def read_version():
    text = (ROOT / "control").read_text(encoding="utf-8")
    for line in text.splitlines():
        if line.startswith("Version:"):
            return line.split(":", 1)[1].strip()
    raise RuntimeError("Version not found in control")


def download_nuget(cache_dir):
    cache_dir.mkdir(parents=True, exist_ok=True)
    target = cache_dir / "imobiledevice-net.1.3.17.nupkg"
    if target.exists():
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest == NUGET_SHA256:
            print("[tools] using cached NuGet package (SHA256 OK)")
            return target
        target.unlink()
    print("[tools] downloading", NUGET_URL)
    with urllib.request.urlopen(NUGET_URL, timeout=120) as resp:
        data = resp.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != NUGET_SHA256:
        raise RuntimeError("NuGet package SHA256 mismatch: %s" % digest)
    target.write_bytes(data)
    return target


def extract_tools(nupkg_path, out_dir):
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    z = zipfile.ZipFile(nupkg_path)
    kept = []
    for name in z.namelist():
        if not name.startswith(NATIVE_PREFIX):
            continue
        base = os.path.basename(name)
        if not base:
            continue
        if base.lower() in SKIP_DLLS:
            continue
        if base.lower().endswith(".exe") and base not in KEEP_EXES:
            continue
        if not (base.lower().endswith(".dll") or base in KEEP_EXES):
            continue
        (out_dir / base).write_bytes(z.read(name))
        kept.append(base)
    # License files from the NuGet package
    lic_dir = out_dir.parent.parent / "licenses"
    lic_dir.mkdir(parents=True, exist_ok=True)
    for name in z.namelist():
        base = os.path.basename(name)
        if base in ("LICENSE.txt",) and not name.startswith(NATIVE_PREFIX):
            (lic_dir / ("imobiledevice-net-" + base)).write_bytes(z.read(name))
    (lic_dir / "THIRD_PARTY.txt").write_text(
        "Bundled command-line tools: iproxy, idevice_id, ideviceinfo\n"
        "Source: NuGet package iMobileDevice-net 1.3.17 (runtimes/win-x64/native)\n"
        "Package URL: " + NUGET_URL + "\n"
        "Upstream projects:\n"
        "  - libimobiledevice (https://github.com/libimobiledevice/libimobiledevice): LGPL-2.1 / GPL-2.0\n"
        "  - libimobiledevice-win32 / imobiledevice-net (https://github.com/libimobiledevice-win32/imobiledevice-net): LGPL-2.1\n"
        "These tools run as separate child processes and communicate over TCP/USB; they are not linked into the console.\n",
        encoding="utf-8",
    )
    print("[tools] extracted %d files to %s" % (len(kept), out_dir))

    # Smoke test in an isolated copy to prove all runtime DLLs are present
    smoke = ROOT / "build" / "pkg-smoke-tools"
    if smoke.exists():
        shutil.rmtree(smoke)
    shutil.copytree(out_dir, smoke)
    for exe in KEEP_EXES:
        proc = subprocess.run([str(smoke / exe), "--version" if exe != "iproxy.exe" else "--help"],
                              cwd=str(smoke), capture_output=True, timeout=15)
        if proc.returncode in (-1073741515, 3221225781):  # STATUS_DLL_NOT_FOUND
            raise RuntimeError("missing DLL for %s: %s" % (exe, proc.stderr[:300]))
        print("[tools] smoke %s rc=%d" % (exe, proc.returncode))
    shutil.rmtree(smoke)


def run_pyinstaller():
    dist_dir = ROOT / "dist" / "pyinstaller"
    work_dir = ROOT / "build" / "pyinstaller"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir", "--windowed",
        "--name", "IOSRecorderConsole",
        "--distpath", str(dist_dir),
        "--workpath", str(work_dir),
        "--specpath", str(work_dir),
        "--paths", str(ROOT / "app"),
        "--paths", str(ROOT / "scripts"),
        "--add-data", "%s;static" % (ROOT / "app" / "static"),
        "--add-data", "%s;schemas" % (ROOT / "schemas" / "recording.schema.json"),
        "--hidden-import", "validate_json",
        "--hidden-import", "control_lease",
        "--hidden-import", "convert_to_ascript",
        str(ROOT / "app" / "desktop_entry.py"),
    ]
    print("[pyinstaller]", " ".join(cmd))
    subprocess.check_call(cmd, cwd=str(ROOT))
    return dist_dir / "IOSRecorderConsole"


def find_deb(version, explicit):
    if explicit:
        p = Path(explicit)
        if not p.exists():
            raise RuntimeError("DEB not found: %s" % p)
        return p
    candidates = sorted((ROOT / "artifacts").glob("*/IOSRecorder-build-*/IOSRecorder_%s_iphoneos-arm64.deb" % version),
                        key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        raise RuntimeError("No built DEB for version %s under artifacts/; pass --deb" % version)
    return candidates[0]


def write_readme(dest, version):
    text = (
        "IOSRecorder 电脑端控制台（Windows 便携版 v%s）\r\n"
        "=====================================================\r\n"
        "\r\n"
        "一、使用前准备（必须满足）\r\n"
        "1. iPhone 为 Dopamine（多巴胺）rootless 越狱，iOS 15–16，已安装 IOSRecorder 插件。\r\n"
        "   - 方式 A（推荐，含前台 App 名称识别）：手机用 Filza 安装本压缩包 plugin\\IOSRecorder_%s_iphoneos-arm64.deb，\r\n"
        "     安装后重启 SpringBoard（respring）或重启手机。\r\n"
        "   - 方式 B：Sileo 添加软件源 https://hexyao6.github.io/repo/iosrecorder/ 安装（源内版本以页面为准）。\r\n"
        "2. 电脑已安装 Apple USB 驱动：安装过 iTunes 或微软商店版「Apple Devices」（Apple 设备）即可。\r\n"
        "3. 用 USB 数据线连接电脑与 iPhone，并在手机上点「信任此电脑」。\r\n"
        "\r\n"
        "二、启动与使用\r\n"
        "1. 解压整个 zip 到任意普通目录（不要只解压 exe，也不要放 C:\\Program Files 等需要管理员权限的目录）。\r\n"
        "2. 双击 IOSRecorderConsole.exe。\r\n"
        "   - 若弹出「Windows 已保护你的电脑」（SmartScreen）：点「更多信息」→「仍要运行」。\r\n"
        "   - 程序不弹黑框，会自动打开浏览器访问 http://127.0.0.1:%s/ 。\r\n"
        "3. 页面会自动尝试连接手机（约几秒内完成）。若未连上，确认数据线/驱动后点「连接手机」。\r\n"
        "4. 勾选要录的事件（点击/滑动/长按），按需调整「记录停顿」与「自动停止保险」（默认空闲 30 秒自动停止）。\r\n"
        "5. 点「开始录制」，在手机上操作；完成后点「停止录制」。\r\n"
        "6. 导出：\r\n"
        "   - 页面「导出 JSON」下载轨迹文件；停止录制也会自动归档到本程序同目录的 exports\\ 文件夹。\r\n"
        "   - 页面「导出 AScript」生成可直接运行的 mouse_actions 代码（move 步长默认 30ms 可改）。\r\n"
        "7. 关闭控制台直接关浏览器标签页并结束程序即可（可在任务管理器结束 IOSRecorderConsole.exe）；\r\n"
        "   由它启动的端口转发（iproxy 18080 / 18082）退出时会自动清理。\r\n"
        "\r\n"
        "三、常见问题\r\n"
        "- 提示未检测到 USB 设备：检查是否信任此电脑、是否装了 iTunes/Apple Devices 驱动、换数据线/USB 口。\r\n"
        "- 点开始录制提示 no_client_connected：控制通道未就绪，重新点「连接手机」。\r\n"
        "- 锁屏/息屏或控制台异常退出：本次录制会按设计丢弃（不导出），重新解锁后开始即可。\r\n"
        "- 归属说明：未单独注入的第三方 App 也会显示其真实名称（前台应用解析）；桌面/多任务等系统界面的操作显示为 SpringBoard。\r\n"
        "- 端口固定：页面固定使用 8766，转发固定使用 18080 / 18082。若启动失败提示端口被占用，\r\n"
        "  请关闭占用这些端口的其它程序（或已有的控制台实例），日志见同目录 console-error.log。\r\n"
        "- 本程序无需联网（不访问外网），所有数据只在本机与手机之间通过 USB 传输。\r\n"
    ) % (version, version, "8766")
    (dest / "使用说明.txt").write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--version", default=read_version())
    parser.add_argument("--deb", default=None)
    args = parser.parse_args()
    version = args.version
    deb = find_deb(version, args.deb)
    print("[pkg] version=%s deb=%s" % (version, deb))

    nupkg = download_nuget(ROOT / "build" / "pkg-cache")

    # Also place tools next to the python source layout for local testing if desired (not needed for frozen).
    built = run_pyinstaller()

    stage_root = ROOT / "dist" / ("staging-%s" % version)
    if stage_root.exists():
        shutil.rmtree(stage_root)
    stage = stage_root / "IOSRecorderConsole"
    shutil.copytree(built, stage)

    extract_tools(nupkg, stage / "tools" / "iproxy")

    plugin_dir = stage / "plugin"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(deb, plugin_dir / deb.name)
    (stage / "exports").mkdir(exist_ok=True)
    write_readme(stage, version)

    zip_path = ROOT / "dist" / ("IOSRecorderConsole-%s-win-x64.zip" % version)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                z.write(p, arcname=p.relative_to(stage_root).as_posix())
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    print(json.dumps({"zip": str(zip_path), "size_mb": round(size_mb, 2), "sha256": digest}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
