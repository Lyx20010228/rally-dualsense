"""可移植的手感设置。单项校验、按游戏保存、原子替换。"""
import json
import os
from pathlib import Path
import tempfile

from launcher import GAMES

LIMITS = dict(rt=100, lt=100, left=150, right=150, road=150, hits=150)
PRESETS = {
    "light": dict(rt=50, lt=50, left=72, right=72, road=75, hits=80),
    "normal": dict(rt=70, lt=70, left=100, right=100, road=100, hits=100),
    "sport": dict(rt=85, lt=85, left=115, right=115, road=125, hits=120),
}
KEYS = tuple(game + ".dualsense" for game in GAMES)


def atomic_write(path, data):
    path = Path(path)
    with tempfile.NamedTemporaryFile("wb", prefix=".rallyds-", suffix=".tmp",
                                     dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def valid(name, value):
    return name in LIMITS and type(value) is int and 0 <= value <= LIMITS[name]


class Preferences:
    def __init__(self, path=None):
        self.path = path
        self.game = "auto"
        self.theme = "dark"
        self.paused = False
        self.error = ""
        self.dirty = False
        self.profiles = {key: dict(PRESETS["normal"]) for key in KEYS}
        self.custom = {}
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text("utf-8-sig"))
            if not isinstance(data, dict) or data.get("schema") != 1:
                raise ValueError("settings format")
            for key in ("game", "theme", "paused"):
                self.apply({"cmd": key, "value": data.get(key)})
            profiles, custom = data.get("profiles", {}), data.get("custom", {})
            if not isinstance(profiles, dict) or not isinstance(custom, dict):
                raise ValueError("profiles")
            for key in KEYS:
                raw = profiles.get(key)
                if isinstance(raw, dict):
                    for name, value in raw.items():
                        if valid(name, value):
                            self.profiles[key][name] = value
                last = custom.get(key)
                if isinstance(last, dict) and all(valid(name, last.get(name)) for name in LIMITS):
                    self.custom[key] = {name: last[name] for name in LIMITS}
                elif self.profiles[key] not in PRESETS.values():
                    self.custom[key] = dict(self.profiles[key])
        except (OSError, ValueError, RecursionError):
            # 保留格式异常的原文件，避免覆盖较新版本。
            self.error = "无法读取设置，本次更改仅在当前会话生效"
            self.path = None
        # 从旧版迁入时只保留当前支持的配置。未来版本或损坏的文件不会覆盖。
        self.dirty = bool(self.path and ("controller" in data or
                          set(profiles).difference(KEYS) or set(custom).difference(KEYS)))

    def apply(self, command):
        cmd = command.get("cmd")
        value = command.get("value")
        key = command.get("key")
        name = command.get("name")
        if cmd == "game" and value in ("auto", *GAMES):
            self.game = value
        elif cmd == "theme" and value in ("dark", "light"):
            self.theme = value
        elif cmd == "paused" and type(value) is bool:
            self.paused = value
        elif cmd == "preset" and key in KEYS and isinstance(value, str) and value in PRESETS:
            self.profiles[key] = dict(PRESETS[value])
        elif cmd == "preset" and key in KEYS and value == "custom" and key in self.custom:
            self.profiles[key] = dict(self.custom[key])
        elif cmd == "tune" and key in KEYS and isinstance(name, str) and valid(name, value):
            self.profiles[key] = dict(self.profiles[key], **{name: value})
            if self.profiles[key] not in PRESETS.values():
                self.custom[key] = dict(self.profiles[key])
        else:
            return False
        self.dirty = True
        return True

    def pending(self):
        if self.path is None or not self.dirty:
            return
        data = dict(schema=1, theme=self.theme, game=self.game,
                    paused=self.paused, profiles=self.profiles, custom=self.custom)
        self.dirty = False
        return (json.dumps(data, indent=2) + "\n").encode()

    def store(self, payload):
        if not payload:
            return
        try:
            atomic_write(self.path, payload)
            self.error = ""
        except OSError:
            self.error = "设置未保存，请检查程序目录写入权限"

    def save(self):
        self.store(self.pending())
