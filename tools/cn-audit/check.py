"""Read China Edition pins only. Never run code from a checked-out target."""
import hashlib
import json
import tarfile
import tempfile
import zipfile
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
SHARE = ROOT / "system/rootfs/usr/share/banana"


def pin(package):
    mk = ROOT / "buildroot/package" / package / (package + ".mk")
    name = package.upper().replace("-", "_")
    return re.search(rf"^{name}_VERSION\s*=\s*([0-9.-]+)\s*$", mk.read_text(), re.M)[1]


def shipped(folder):
    return (SHARE / folder / "VERSION").read_text().strip()


def entries():
    yield "CananaFileManager", shipped("filemanager"), "acggxx/CananaFileManager", "CananaFileManager-{}-aarch64.zip"
    yield "Syncthing", pin("banana-syncthing"), "syncthing/syncthing", "syncthing-linux-arm64-v{}.tar.gz"
    yield "LinkSave", pin("linksave"), "luguiyi/LinkSave", "linksave-v{}-linux-aarch64.tar.gz"
    yield "ONScripter Yuri", shipped("ons"), "zjz1012/bananaos-ons", "bananaos-ons-{}-aarch64.zip"
    yield "EasyRPG", pin("banana-easyrpg"), "xboo1985/easyrpg-banana", "EasyRPG-v{}-BananaOS-aarch64.zip"
    yield "BananOS-PC98", pin("banana-pc98"), "zjz1012/bananos-pc98", "bananos-pc98-{}-aarch64.zip"
    for name, version in zip(("Qmunana", "Bilinana", "Manganana"), pin("banana-media").split("-"), strict=True):
        yield name, version, "Majirefy/" + name, name + "-{}-aarch64.zip"
    yield "NetBoost", "系统集成版", "zjz1012/bananaos-net-boost", None
    yield "BezelSwitch", shipped("bezelswitch"), None, None


def numeric(value):
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", value):
        raise ValueError("unsupported tag")
    return tuple(map(int, value.split(".")))


BRIDGES = ("bin/easyrpg-app-bridge", "bin/easyrpg-ds-bridge")
EASY_FILES = ("launch.sh", "launch-game.sh", "gameinfo.py", "banana_appds.py",
              "easyrpg-picker.py", "easyrpg-menu.py", "assets/gameinfo.json",
              "assets/icon.png", "assets/gbk_table.bin", "bin/unpack-zip.py",
              "runtime/lib/libfmt.so.8", "runtime/easyrpg_libretro.so", *BRIDGES)


def arm64(stream, name):
    header = stream.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\xb7\x00":
        raise ValueError(f"{name} 不是 ARM64 ELF")


def check_zip(path, root, version, name, app=None):
    with zipfile.ZipFile(path) as archive:
        prefix = root + "/"
        files = {z.filename[len(prefix):]: z for z in archive.infolist()
                 if z.filename.startswith(prefix) and z.file_size}
        required = {"VERSION"}
        native = set()
        if name == "EasyRPG":
            required.update(EASY_FILES)
            native.update(BRIDGES)
        elif name == "BananOS-PC98":
            required.update(("merge-systems.py", "kairo98.conf", "kairo98-font.bmp"))
            native.add("bin/kairo98")
        elif name in ("Qmunana", "Bilinana", "Manganana"):
            native.add("bin/" + name.lower())
        elif name == "CananaFileManager":
            required.update(("CananaFileManager.py", "menu.py", "start.sh", "stop.sh"))
        elif name == "ONScripter Yuri":
            required.update(("onsyuri_libretro.so", "onsyuri_libretro.info", "launch.sh", "assets/icon-256.png"))
        # Discover new standalone ELF helpers, including ones absent from the catalog.
        for rel, member in files.items():
            if rel.startswith("bin/") and ".so" not in Path(rel).name:
                with archive.open(member) as stream:
                    if stream.read(4) == b"\x7fELF":
                        native.add(rel)
        if app:
            pkg, menu = app["package"], app["menu"]
            executable = set(pkg.get("executable", [])) | {pkg["check"]}
            required.update(executable | {menu["launch"], menu["media"]["image"], pkg["version_file"]})
            required.update(pkg[k] for k in ("post_install", "pre_remove") if k in pkg)
        missing = (required | native) - files.keys()
        if missing:
            raise ValueError("缺文件 " + ", ".join(sorted(missing)[:4]))
        if files["VERSION"].file_size > 100 or archive.read(files["VERSION"]).decode().strip() != version:
            raise ValueError("包内 VERSION 不符")
        for rel in native | (required & {"runtime/easyrpg_libretro.so", "onsyuri_libretro.so"}):
            with archive.open(files[rel]) as stream:
                arm64(stream, rel)
        if app:
            # Store explicitly chmods check, executable and shell scripts.
            for rel in native | {menu["launch"]}:
                if rel not in executable and not rel.endswith(".sh") and not (files[rel].external_attr >> 16 & 0o111):
                    raise ValueError("商店缺执行权限 " + rel)
        elif name == "EasyRPG":
            helper = (ROOT / "system/rootfs/usr/libexec/banana/cn-app").read_text()
            for rel in native:
                if f'"{rel}"' not in helper or "0o755 if executable" not in helper:
                    raise ValueError("核对向导执行权限 " + rel)


def inspect_release(name, repo, release, version, filename):
    catalog = json.loads((ROOT / "store/catalog.json").read_text())
    app = next((a for a in catalog["apps"] if a.get("release", {}).get("github") == repo), None)
    assets = {a["name"]: a for a in release["assets"]}
    targets = {filename: None}
    if app:
        targets[app["release"]["asset"].replace("{version}", version)] = app
    for asset_name, entry in targets.items():
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]+", asset_name) or asset_name not in assets:
            raise ValueError("缺少发布包 " + asset_name)
        info = assets[asset_name]
        if not 0 < info["size"] < 256 * 1024**2:
            raise ValueError("包大小超出巡检范围")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / asset_name
            subprocess.run(["gh", "release", "download", release["tag_name"], "-R", repo,
                            "-p", asset_name, "-D", folder], check=True, timeout=150)
            with path.open("rb") as stream:
                digest = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()
            if info.get("digest") != digest:
                raise ValueError("发布包 SHA256 未通过")
            if asset_name.endswith(".zip"):
                root = entry["package"]["root"] if entry else {"EasyRPG": "apps/easyrpg", "ONScripter Yuri": "ons"}[name]
                check_zip(path, root, version, name, entry)
            else:
                binary = name.lower()
                with tarfile.open(path, "r:gz") as archive:
                    member = next((m for m in archive if m.isfile() and Path(m.name).name == binary), None)
                    if not member or not member.mode & 0o111:
                        raise ValueError("未找到可执行程序 " + binary)
                    arm64(archive.extractfile(member), binary)


def report():
    print("## 国区内置应用每日巡检\n")
    print("应用 | 内置 | 最新正式版 | 结果\n---|---|---|---")
    errors = updates = 0
    for name, current, repo, pattern in entries():
        result, latest = "定制版，人工核对", "无独立发布源"
        if repo:
            try:
                release = json.loads(subprocess.check_output(
                    ["gh", "api", f"repos/{repo}/releases/latest"], timeout=45))
                tag = release["tag_name"]
                if not re.fullmatch(r"[A-Za-z0-9_.-]+", tag):
                    raise ValueError("unexpected tag")
                latest = f"[{tag}](https://github.com/{repo}/releases/tag/{tag})"
                if pattern:
                    version = tag.removeprefix("v")
                    new, old = numeric(version), numeric(current)
                    inspect_release(name, repo, release, version, pattern.format(version))
                    if new > old:
                        result = "可升级"
                        updates += 1
                    else:
                        result = "一致" if new == old else "内置版本较高，请核对"
            except (subprocess.SubprocessError, ValueError, KeyError, TypeError, OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
                result = "核查失败 " + (str(exc)[:140] if isinstance(exc, ValueError) else type(exc).__name__)
                errors += 1
        print(f"{name} | {current} | {latest} | {result}")
    print(f"\n可升级 {updates} 项，异常 {errors} 项。自动项核对发布包 SHA256、关键文件、架构及执行权限。定制项需人工检查。")
    return int(errors > 0)


if __name__ == "__main__":
    sys.exit(report())
