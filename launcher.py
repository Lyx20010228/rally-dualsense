"""发现 Steam 游戏目录，并检查游戏进程和遥测补丁。"""

import argparse
import ctypes
from ctypes import wintypes
from pathlib import Path
import re
import time
from typing import Optional


GAME_DIR = "WRC 7"
GAME_EXE = "WRC7.exe"
GAME_APP_ID = 621020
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


def _game_in_libraries(libraries):
    preferred = f"appmanifest_{GAME_APP_ID}.acf"
    for library in libraries:
        steamapps = library / "steamapps"
        # 标准清单位于 steamapps，也兼容单独放在 apps 的布局。
        manifests = []
        for folder in (steamapps, steamapps / "apps", library / "apps"):
            try:
                manifests.extend(folder.glob("appmanifest_*.acf"))
            except (OSError, ValueError):
                continue
        for manifest in sorted(manifests, key=lambda item: item.name.casefold() != preferred):
            try:
                app = _read_vdf(manifest).get("appstate")
            except (OSError, ValueError):
                continue
            if not isinstance(app, dict):
                continue
            install_dir = app.get("installdir")
            name = app.get("name")
            if ((isinstance(install_dir, str) and install_dir.casefold() == GAME_DIR.casefold())
                    or (isinstance(name, str) and GAME_DIR.casefold() in name.casefold())):
                return str(steamapps / "common" / GAME_DIR)
    return None


def find_game_dir(steam_path_reader=None) -> Optional[str]:
    """没找到或无法读取时返回空值；可注入 Steam 路径读取函数。"""
    if steam_path_reader is None:
        steam_path_reader = _read_steam_path
    return _game_in_libraries(_steam_libraries(steam_path_reader))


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


def game_running(name=GAME_EXE) -> bool:
    """按文件名查找进程；查询失败按未运行处理。"""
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
            return False
        try:
            entry = _ProcessEntry()
            entry.dwSize = ctypes.sizeof(entry)
            wanted = name.casefold()
            if first(handle, ctypes.byref(entry)):
                while True:
                    if entry.szExeFile.casefold() == wanted:
                        return True
                    if not next_process(handle, ctypes.byref(entry)):
                        break
        finally:
            close(handle)
    except (AttributeError, OSError, TypeError, ValueError, ctypes.ArgumentError):
        pass
    return False


def wait_game_exit(poll=2.0, grace=None) -> bool:
    """只在连续未探测到进程达到宽限时间后返回。"""
    if grace is None:
        grace = GAME_GRACE
    absent_since = None
    while True:
        running = game_running()
        now = time.monotonic()
        if running:
            absent_since = None
        else:
            if absent_since is None:
                absent_since = now
            if now - absent_since >= grace:
                return True
        time.sleep(poll)


def patch_installed(game_dir) -> bool:
    if not game_dir:
        return False
    try:
        return all((Path(game_dir) / name).is_file() for name in PATCH_FILES)
    except (OSError, ValueError, TypeError):
        return False


def main(argv=None):
    parser = argparse.ArgumentParser(usage="python launcher.py --find")
    parser.add_argument("--find", action="store_true", help="查找游戏并检查补丁")
    if not parser.parse_args(argv).find:
        parser.print_usage()
        return 0
    libraries = _steam_libraries(_read_steam_path)
    game_dir = _game_in_libraries(libraries)
    print(f"游戏目录：{game_dir or '未找到'}")
    print(f"遥测补丁：{'已安装' if patch_installed(game_dir) else '未检测到'}")
    print(f"Steam 库数量：{len(libraries)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
