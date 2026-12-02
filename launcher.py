"""发现 Steam 游戏目录，并检查游戏进程和遥测补丁。"""

import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
import re
import time
from typing import Optional


# 顺序也是自动查找安装目录时的优先级。
GAMES = {
    "wrc7": {"display_name": "WRC 7", "exe": "WRC7.exe", "app_ids": (621830, 621020),
             "match_name": "WRC 7", "config_dir": "WRC7"},
    "wrc9": {"display_name": "WRC 9", "exe": "WRC9.exe", "app_ids": (1267540,),
             "match_name": "WRC 9", "config_dir": "WRC9"},
    "dr2": {"display_name": "DiRT Rally 2.0", "exe": "dirtrally2.exe", "app_ids": (690790,),
            "match_name": "DiRT Rally 2.0", "config_dir": "DiRT Rally 2.0", "udp": True},
}
PATCH_FILES = ("WrcInjectionPayload.dll", "PhysXCooking64_s_org.dll")
# 游戏退出后多久收尾：走 Steam 启动项时程序与游戏同生命周期，
# 宽限太长会白白多占手柄和音圈，8 秒足够覆盖切场景/重启赛道。
GAME_GRACE = 8.0

# 只还原引号和反斜杠，避免把 Windows 路径里的 \t 等误解成控制字符。
_TOKEN = re.compile(r'\s+|//[^\r\n]*|"(?:\\.|[^"\\])*"|[{}]|[^\s{}"]+|.', re.DOTALL)


def _read_vdf(path):
    root = {}
    stack = [root]
    key = None
    for match in _TOKEN.finditer(path.read_text(encoding="utf-8-sig")):
        token = match.group()
        if token.isspace() or token.startswith("//"):
            continue
        if token == "}":
            if key is not None or len(stack) == 1:
                raise ValueError("文字表的右括号位置无效")
            stack.pop()
        elif token == "{":
            if key is None:
                raise ValueError("文字表的子表缺少键")
            child = {}
            stack[-1][key] = child
            stack.append(child)
            key = None
        else:
            if token.startswith('"'):
                if len(token) == 1:
                    raise ValueError("文字表的引号未闭合")
                token = re.sub(r'\\(["\\])', r'\1', token[1:-1])
            if key is None:
                key = token.casefold()
            else:
                stack[-1][key], key = token, None
    if len(stack) != 1 or key is not None:
        raise ValueError("文字表不完整")
    return root


def _read_steam_path():
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
        return winreg.QueryValueEx(key, "SteamPath")[0]


def _steam_libraries(steam_path_reader):
    try:
        steam_path = steam_path_reader()
        if not steam_path:
            return ()
        root = Path(steam_path)
        folders = _read_vdf(root / "steamapps" / "libraryfolders.vdf")["libraryfolders"]
        if not isinstance(folders, dict):
            return ()
        # 即使旧格式只列额外的库，Steam 根目录本身也是一个库。
        libraries = [root]
        for index, entry in folders.items():
            if index.isdecimal():
                path = entry.get("path") if isinstance(entry, dict) else entry
                if not isinstance(path, str) or not path:
                    return ()
                library = Path(path)
                if library not in libraries:
                    libraries.append(library)
        return libraries
    except (ImportError, OSError, KeyError, TypeError, ValueError):
        return ()


def _game_in_libraries(libraries, game):
    spec = GAMES[game]
    match_name = spec["match_name"].casefold()
    preferred = {f"appmanifest_{appid}.acf": rank for rank, appid in enumerate(spec["app_ids"])}
    for library in libraries:
        steamapps = library / "steamapps"
        # 标准清单位于 steamapps，也兼容单独放在 apps 的布局。
        manifests = []
        for folder in (steamapps, steamapps / "apps", library / "apps"):
            try:
                manifests.extend(folder.glob("appmanifest_*.acf"))
            except (OSError, ValueError):
                continue
        for manifest in sorted(manifests, key=lambda item: preferred.get(item.name.casefold(), len(preferred))):
            try:
                app = _read_vdf(manifest).get("appstate")
            except (OSError, ValueError):
                continue
            if not isinstance(app, dict):
                continue
            install_dir = app.get("installdir")
            name = app.get("name")
            if not any(isinstance(value, str) and match_name in value.casefold()
                       for value in (name, install_dir)):
                continue
            # WRC 7 保留旧版固定路径；WRC 9 使用 Steam 记录的实际目录名。
            if game == "wrc7":
                install_dir = spec["display_name"]
            if isinstance(install_dir, str) and install_dir:
                return str(steamapps / "common" / install_dir)
    return None


def find_game_dir(game=None, *, steam_path_reader=None) -> Optional[str]:
    """按游戏键查找；不指定时按游戏表顺序查找，兼容位置参数传入读取函数。"""
    if callable(game) and steam_path_reader is None:
        steam_path_reader, game = game, None
    if steam_path_reader is None:
        steam_path_reader = _read_steam_path
    if game is not None and game not in GAMES:
        return None
    libraries = _steam_libraries(steam_path_reader)
    for key in GAMES if game is None else (game,):
        game_dir = _game_in_libraries(libraries, key)
        if game_dir is not None:
            return game_dir
    return None


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _load_kernel32():
    return ctypes.WinDLL("kernel32")


def _running_exe(wanted):
    """返回首个匹配的进程名（已折叠大小写）；查询失败按未运行处理。"""
    try:
        kernel = _load_kernel32()
        snapshot = kernel.CreateToolhelp32Snapshot
        first = kernel.Process32FirstW
        next_process = kernel.Process32NextW
        close = kernel.CloseHandle
        # 句柄是指针宽度；不声明签名会在 64 位下按整数截断。
        snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
        snapshot.restype = wintypes.HANDLE
        for step in (first, next_process):
            step.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
            step.restype = wintypes.BOOL
        close.argtypes = (wintypes.HANDLE,)
        close.restype = wintypes.BOOL
        handle = snapshot(0x00000002, 0)
        if handle in (None, 0, ctypes.c_void_p(-1).value):
            return None
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            if first(handle, ctypes.byref(entry)):
                while True:
                    exe = entry.szExeFile.casefold()
                    if exe in wanted:
                        return exe
                    if not next_process(handle, ctypes.byref(entry)):
                        break
        finally:
            close(handle)
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        pass
    return None


def running_game() -> Optional[str]:
    """返回自动检测到的 WRC 游戏键；都未检测到时返回空值。"""
    keys_by_exe = {spec["exe"].casefold(): key for key, spec in GAMES.items() if not spec.get("udp")}
    return keys_by_exe.get(_running_exe(keys_by_exe))


def game_running(name=None) -> bool:
    """指定文件名时只查该进程；不指定时走 WRC 自动检测。"""
    if name is None:
        return running_game() is not None
    return isinstance(name, str) and _running_exe({name.casefold()}) is not None


def wait_game_exit(poll=2.0, grace=None) -> bool:
    """只在连续未探测到进程达到宽限时间后返回。"""
    if grace is None:
        grace = GAME_GRACE
    absent_since = None
    while True:
        running = game_running(GAMES["wrc7"]["exe"])
        now = time.monotonic()
        if running:
            absent_since = None
        else:
            if absent_since is None:
                absent_since = now
            if now - absent_since >= grace:
                return True
        time.sleep(poll)


def patch_installed(game_dir, *, game=None) -> bool:
    if GAMES.get(game, {}).get("udp"):
        return True
    if not game_dir:
        return False
    try:
        return all((Path(game_dir) / name).is_file() for name in PATCH_FILES)
    except (OSError, ValueError, TypeError):
        return False


def telemetry_status(game_dir, game):
    if GAMES[game].get("udp"):
        return "遥测：原生 UDP，无需补丁"
    return f"遥测补丁：{'已安装' if patch_installed(game_dir, game=game) else '未检测到'}"


def main(argv=None):
    parser = argparse.ArgumentParser(usage="python launcher.py --find")
    parser.add_argument("--find", action="store_true", help="查找游戏并检查补丁")
    if not parser.parse_args(argv).find:
        parser.print_usage()
        return 0
    libraries = _steam_libraries(_read_steam_path)
    found = [(key, path) for key in GAMES if (path := _game_in_libraries(libraries, key)) is not None]
    if not found:
        print("游戏目录：未找到")
        print("遥测补丁：未检测到")
    for key, path in found:
        if len(found) > 1 or key != "wrc7":
            print(f"游戏={GAMES[key]['display_name']}")
        print(f"游戏目录：{path}")
        print(telemetry_status(path, key))
    print(f"Steam 库数量：{len(libraries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
