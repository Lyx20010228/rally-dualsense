"""按用户在原生窗口内的操作移除旧启动项。不会退出 Steam 或启动游戏。

只识别已核实的三个 RallyDS 批处理路径和完整的 %command% 形式。
除对应值的字节外不重排 VDF。备份只含脚本代号，绝不复制整份账户配置。
"""
import json
from pathlib import Path
import re

import launcher
from settings import atomic_write


def wrapper_paths(directory):
    """Only recognise a game-local script or the original scripts beside this installation."""
    try:
        libraries = launcher._steam_libraries(launcher._read_steam_path)
    except ImportError:
        libraries = ()
    game = launcher._game_in_libraries(libraries, "wrc7")
    locations = {}
    for app, name, entry in (("621830", "wrc7", "launch.bat"),
                             ("1267540", "wrc9", "launch_wrc9.bat"),
                             ("690790", "dr2", "launch_dr2.bat")):
        candidates = [directory / entry, directory.parent / entry]
        if name == "wrc7" and game:
            candidates.insert(0, Path(game) / entry)
        locations[app] = name, str(next((p for p in candidates if p.is_file()), candidates[0]))
    return locations


WRAPPERS = wrapper_paths(Path.cwd())
APPS = ("userlocalconfigstore", "software", "valve", "steam", "apps")


def launch_value(app):
    return '"' + WRAPPERS[app][1] + '" %command%'


def quoted(value):
    return json.dumps(value, ensure_ascii=False)


def options(text, blocks=None):
    stack, key = [], None
    values = {}
    for match in launcher._TOKEN.finditer(text):
        token = match.group()
        if token.isspace() or token.startswith("//") or token == "\ufeff":
            continue
        if token == "{":
            if key is None:
                raise ValueError("missing key")
            stack.append(key)
            key = None
        elif token == "}":
            if key is not None or not stack:
                raise ValueError("unbalanced")
            if (blocks is not None and len(stack) == len(APPS) + 1
                    and tuple(stack[:-1]) == APPS and stack[-1] in WRAPPERS):
                if stack[-1] in blocks:
                    raise ValueError("duplicate game")
                blocks[stack[-1]] = match.start()
            stack.pop()
        else:
            if token.startswith('"'):
                if not token.endswith('"') or len(token) < 2:
                    raise ValueError("unterminated")
                token = re.sub(r'\\(["\\])', r'\1', token[1:-1])
            if key is None:
                key = token.casefold()
            else:
                if (len(stack) == len(APPS) + 1 and tuple(stack[:-1]) == APPS
                        and stack[-1] in WRAPPERS and key == "launchoptions"):
                    if stack[-1] in values:
                        raise ValueError("duplicate")
                    values[stack[-1]] = (match.start(), match.end(), token)
                key = None
    if stack or key is not None:
        raise ValueError("incomplete")
    return values


def known(values):
    return [key for key, (_, _, cmd) in values.items()
            if cmd.casefold() == launch_value(key).casefold()]


def rewrite(content, apps, restore):
    text = content.decode("utf-8")
    blocks = {}
    fields = options(text, blocks)
    edits = []
    if not apps or len(set(apps)) != len(apps):
        raise ValueError("empty or duplicate")
    for app in apps:
        if app not in WRAPPERS or app not in blocks:
            raise ValueError("missing")
        if restore and app not in fields:
            # Steam 可能会在下次退出时移除空字符串。只在已有游戏块中补回这一项。
            end = blocks[app]
            indent = text[text.rfind("\n", 0, end)+1:end]
            newline = "\r\n" if "\r\n" in text else "\n"
            field = '"LaunchOptions"\t\t' + quoted(launch_value(app))
            value = ("\t" + field + newline + indent if not indent.strip() else " " + field + " ")
            edits.append((end, end, value))
            continue
        if app not in fields:
            raise ValueError("missing")
        start, end, previous = fields[app]
        if restore:
            if previous:
                raise ValueError("custom value")
            value = launch_value(app)
        else:
            if previous.casefold() != launch_value(app).casefold():
                raise ValueError("unknown launcher")
            value = ""
        edits.append((start, end, quoted(value)))
    for start, end, new in sorted(edits, reverse=True):
        text = text[:start] + new + text[end:]
    result = options(text)
    if any(result[app][2] != (launch_value(app) if restore else "") for app in apps):
        raise ValueError("verification")
    return text.encode("utf-8")


def config_file(directory_id=None):
    import winreg
    try:
        steam = Path(launcher._read_steam_path())
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess") as key:
            account = winreg.QueryValueEx(key, "ActiveUser")[0]
    except OSError:
        try:
            steam, account = Path(launcher._read_steam_path()), 0
        except OSError:
            return None
    if account:
        selected = steam / "userdata" / str(int(account)) / "config" / "localconfig.vdf"
        return selected if selected.is_file() else None
    files = [p for p in (steam / "userdata").glob("*/config/localconfig.vdf")
             if p.parent.parent.name.isdigit() and p.parent.parent.name != "0"]
    if len(files) > 1:
        if directory_id:
            owned = [p for p in files if p.parent.stat().st_ino == directory_id]
            if len(owned) == 1:
                return owned[0]
        # 仅选中唯一有已知启动项的账户，不猜测其他账户或恢复对象。
        matched = [p for p in files if known(options(p.read_text("utf-8")))]
        if len(matched) == 1:
            return matched[0]
        if not matched and not directory_id:
            return None
        raise ValueError("ambiguous")
    return files[0] if files else None


def is_wrapper(app):
    path = Path(WRAPPERS[app][1])
    if not path.is_file() or path.stat().st_size > 65536:
        return False
    body = path.read_bytes().lower()
    return any(word in body for word in (b"rally-dualsense", b"wrc7-dualsense", b"wrc7_dualsense"))


def steam_open():
    return launcher.game_running("steam.exe")


def perform(action, root):
    if action not in ("scan", "migrate", "restore"):
        raise ValueError("invalid action")
    backup = root / "legacy-launchers.json"
    previous = []
    directory_id = None
    if backup.exists():
        record = json.loads(backup.read_text(encoding="utf-8"))
        if (not isinstance(record, dict) or type(record.get("folder")) is not int
                or not isinstance(record.get("apps"), list) or len(record["apps"]) > len(WRAPPERS)
                or not all(isinstance(k, str) and k in WRAPPERS for k in record["apps"])):
            return {}, "旧版启动项备份异常，未改动"
        previous = record["apps"]
        directory_id = record["folder"]
    try:
        cfg = config_file(directory_id)
    except (OSError, ValueError):
        return {}, "无法唯一确定旧版 Steam 配置，未改动"
    if not cfg:
        return {}, "" if action == "scan" else "未找到当前 Steam 配置"
    raw = cfg.read_bytes()
    found = known(options(raw.decode("utf-8")))
    folder = cfg.parent.stat().st_ino
    same = directory_id is None or (folder and directory_id == folder)
    status = dict(targets=[WRAPPERS[k][0] for k in found],
                  restore=bool(previous and same and not found), steam=steam_open())
    if action == "scan":
        return status, ""
    if not same or not folder:
        return status, "配置目录与备份不匹配，未改动"
    if status["steam"]:
        return status, "请从 Steam 菜单完全退出后重试，无需填写启动参数"
    restore = action == "restore"
    apps = previous if restore else found
    if not apps:
        return status, "没有需要处理的旧版启动项"
    if not all(is_wrapper(k) for k in apps):
        return status, "旧脚本缺失或不匹配，未改动启动项"
    if not restore and previous and set(previous) != set(apps):
        return status, "已有不同的旧版备份，未覆盖"
    try:
        updated = rewrite(raw, apps, restore)
    except ValueError:
        return status, "启动项已更改，未覆盖自定义设置"
    if not restore:
        atomic_write(backup, (json.dumps(dict(folder=folder, apps=apps)) + "\n").encode())
    if cfg.read_bytes() != raw or steam_open():
        return status, "Steam 已启动或文件有变化，未改动"
    atomic_write(cfg, updated)
    if cfg.read_bytes() != updated:
        return status, "复核时配置已变化，请重新检查"
    state = dict(targets=[WRAPPERS[k][0] for k in apps] if restore else [],
                 restore=not restore, steam=False)
    return state, ("已恢复原来的启动项" if restore else "已移除旧版启动项，直接从 RallyDS 或 Steam 启动即可")
