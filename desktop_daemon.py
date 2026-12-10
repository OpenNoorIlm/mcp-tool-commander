"""
desktop_daemon.py -- screen capture + mouse/keyboard control for Wayland (and X11)
through xdg-desktop-portal. PyAutoGUI cannot do this on Wayland.

Protocol: JSON lines. One request per stdin line:
    {"id": 1, "cmd": "click", "args": {...}}
one response per stdout line:
    {"id": 1, "ok": true, "result": {...}}   or   {"id": 1, "ok": false, "error": "..."}

The RemoteDesktop portal session lives as long as this process, so the first
input command shows GNOME's approval dialog once; the approval is persisted
(restore token) so later sessions start silently.

Coordinates: the AI sees a screenshot scaled to fit `max_width`. All mouse
commands take coordinates in THAT image's space; this daemon converts them to
real screen coordinates using the view of the most recent screenshot.
"""
import json
import os
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import unquote, urlparse

from jeepney import DBusAddress, MatchRule, MessageType, message_bus, new_method_call
from jeepney.io.blocking import Proxy, open_dbus_connection

PORTAL_NAME = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
RD = "org.freedesktop.portal.RemoteDesktop"
SC = "org.freedesktop.portal.ScreenCast"
SS = "org.freedesktop.portal.Screenshot"
TOKEN_FILE = Path.home() / ".config" / "fs-shell-mcp" / "portal_token.json"

BUTTONS = {"left": 0x110, "right": 0x111, "middle": 0x112, "back": 0x113, "forward": 0x114}

KEYSYMS = {
    "enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "esc": 0xFF1B, "escape": 0xFF1B,
    "backspace": 0xFF08, "delete": 0xFFFF, "del": 0xFFFF, "insert": 0xFF63,
    "home": 0xFF50, "left": 0xFF51, "up": 0xFF52, "right": 0xFF53, "down": 0xFF54,
    "pageup": 0xFF55, "pgup": 0xFF55, "pagedown": 0xFF56, "pgdn": 0xFF56, "end": 0xFF57,
    "space": 0x20, "capslock": 0xFFE5, "numlock": 0xFF7F, "scrolllock": 0xFF14,
    "printscreen": 0xFF61, "prtsc": 0xFF61, "pause": 0xFF13, "menu": 0xFF67,
    "shift": 0xFFE1, "shiftleft": 0xFFE1, "shiftright": 0xFFE2,
    "ctrl": 0xFFE3, "control": 0xFFE3, "ctrlleft": 0xFFE3, "ctrlright": 0xFFE4,
    "alt": 0xFFE9, "altleft": 0xFFE9, "altright": 0xFFEA, "altgr": 0xFE03,
    "super": 0xFFEB, "win": 0xFFEB, "winleft": 0xFFEB, "cmd": 0xFFEB, "meta": 0xFFEB,
}


def keysym_for(name: str) -> int:
    n = str(name)
    low = n.lower()
    if low in KEYSYMS:
        return KEYSYMS[low]
    if low.startswith("f") and low[1:].isdigit() and 1 <= int(low[1:]) <= 35:
        return 0xFFBE + int(low[1:]) - 1
    if len(n) == 1:
        return ord(n) if 0x20 <= ord(n) <= 0x7E else 0x01000000 + ord(n)
    raise ValueError(f"unknown key '{name}'")


class Desktop:
    def __init__(self):
        self.conn = open_dbus_connection(bus="SESSION")
        self.bus = Proxy(message_bus, self.conn)
        self.sender = self.conn.unique_name.lstrip(":").replace(".", "_")
        self.session = None
        self.stream = None
        self.size = None            # logical screen size (w, h) from the portal stream
        self.pos = None             # last pointer position we set, logical coords
        # view of the last screenshot: phys_px = o + img_px * s ; phys = portal image pixels
        self.view = {"ox": 0.0, "oy": 0.0, "sx": 1.0, "sy": 1.0, "pw": None, "ph": None}

    # ------------------------------------------------------------ D-Bus plumbing
    def _addr(self, iface, path=PORTAL_PATH):
        return DBusAddress(path, bus_name=PORTAL_NAME, interface=iface)

    @staticmethod
    def _check(reply):
        if reply.header.message_type == MessageType.error:
            raise RuntimeError(f"D-Bus error: {reply.header.fields.get(4, '')} {reply.body}")
        return reply

    def request(self, iface, method, sig, build_args, timeout=180):
        """Call a portal method that answers through a Request/Response signal."""
        token = "mcp" + uuid.uuid4().hex[:12]
        req_path = f"{PORTAL_PATH}/request/{self.sender}/{token}"
        rule = MatchRule(type="signal", interface="org.freedesktop.portal.Request",
                         member="Response", path=req_path)
        self.bus.AddMatch(rule)
        try:
            with self.conn.filter(rule) as queue:
                msg = new_method_call(self._addr(iface), method, sig, build_args(token))
                self._check(self.conn.send_and_get_reply(msg, timeout=30))
                resp = self.conn.recv_until_filtered(queue, timeout=timeout)
        finally:
            try:
                self.bus.RemoveMatch(rule)
            except Exception:
                pass
        code, results = resp.body
        return code, results

    def notify(self, method, sig, *args):
        msg = new_method_call(self._addr(RD), method, sig, (self.session, {}) + args)
        self._check(self.conn.send_and_get_reply(msg, timeout=10))

    # ------------------------------------------------------------ session
    def _load_token(self):
        try:
            return json.loads(TOKEN_FILE.read_text()).get("restore_token")
        except Exception:
            return None

    def _save_token(self, tok):
        TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        TOKEN_FILE.write_text(json.dumps({"restore_token": tok}))
        try:
            TOKEN_FILE.chmod(0o600)
        except OSError:
            pass

    def _start(self, restore_token):
        code, res = self.request(RD, "CreateSession", "a{sv}", lambda t: ({
            "handle_token": ("s", t), "session_handle_token": ("s", "mcp" + uuid.uuid4().hex[:10])},))
        if code != 0:
            raise RuntimeError("could not create remote-desktop session")
        session = res["session_handle"][1]
        self.session = session
        opts = lambda t: {"handle_token": ("s", t), "types": ("u", 3), "persist_mode": ("u", 2)}
        if restore_token:
            def opts(t, _o=opts):
                d = _o(t)
                d["restore_token"] = ("s", restore_token)
                return d
        code, _ = self.request(RD, "SelectDevices", "oa{sv}", lambda t: (session, opts(t)))
        if code != 0:
            raise RuntimeError("SelectDevices failed")
        code, _ = self.request(SC, "SelectSources", "oa{sv}", lambda t: (session, {
            "handle_token": ("s", t), "types": ("u", 1), "multiple": ("b", False), "cursor_mode": ("u", 1)}))
        if code != 0:
            raise RuntimeError("SelectSources failed")
        code, res = self.request(RD, "Start", "osa{sv}", lambda t: (session, "", {"handle_token": ("s", t)}),
                                 timeout=240)
        if code != 0:
            raise RuntimeError("the desktop-control request was cancelled or denied in the GNOME dialog")
        streams = res.get("streams", (None, []))[1]
        if not streams:
            raise RuntimeError("portal gave no screen stream (absolute pointer positioning unavailable)")
        node, props = streams[0]
        self.stream = node
        size = props.get("size")
        if size:
            self.size = tuple(size[1])
        tok = res.get("restore_token")
        if tok:
            self._save_token(tok[1])

    def ensure_session(self):
        if self.session:
            return
        tok = self._load_token()
        attempts = [tok, None] if tok else [None]
        last = None
        for t in attempts:
            try:
                self._start(t)
                return
            except Exception as e:      # stale token etc: retry fresh
                last = e
                self.close_session()
                if t:
                    try:
                        TOKEN_FILE.unlink()
                    except OSError:
                        pass
        raise RuntimeError(str(last))

    def close_session(self):
        if self.session:
            try:
                msg = new_method_call(DBusAddress(self.session, bus_name=PORTAL_NAME,
                                                  interface="org.freedesktop.portal.Session"), "Close")
                self.conn.send_and_get_reply(msg, timeout=5)
            except Exception:
                pass
        self.session = self.stream = None

    # ------------------------------------------------------------ screenshot
    def screenshot(self, max_width=1280, region=None, show_cursor=True, quality=80):
        from PIL import Image, ImageDraw
        code, res = self.request(SS, "Screenshot", "sa{sv}", lambda t: (
            "", {"handle_token": ("s", t), "interactive": ("b", False)}), timeout=120)
        if code != 0 or "uri" not in res:
            raise RuntimeError("screenshot was denied or cancelled (GNOME portal)")
        src = unquote(urlparse(res["uri"][1]).path)
        im = Image.open(src).convert("RGB")
        im.load()
        try:
            os.remove(src)       # the portal saved a copy in ~/Pictures; do not leave clutter
        except OSError:
            pass
        pw, ph = im.size
        v = self.view
        ox, oy, sx, sy = 0.0, 0.0, 1.0, 1.0
        if region:
            x, y, w, h = region
            px, py = v["ox"] + x * v["sx"], v["oy"] + y * v["sy"]
            pwid, phei = w * v["sx"], h * v["sy"]
            left, top = max(0, int(px)), max(0, int(py))
            right, bottom = min(pw, int(px + pwid)), min(ph, int(py + phei))
            if right - left < 2 or bottom - top < 2:
                raise ValueError("region is outside the screen")
            im = im.crop((left, top, right, bottom))
            ox, oy = float(left), float(top)
        cw, ch = im.size
        if max_width and cw > max_width:
            nh = max(1, round(ch * max_width / cw))
            sx, sy = cw / max_width, ch / nh
            im = im.resize((max_width, nh), Image.LANCZOS)
        self.view = {"ox": ox, "oy": oy, "sx": sx, "sy": sy, "pw": pw, "ph": ph}
        if show_cursor and self.pos and self.size:
            cx = (self.pos[0] * pw / self.size[0] - ox) / sx
            cy = (self.pos[1] * ph / self.size[1] - oy) / sy
            if 0 <= cx < im.width and 0 <= cy < im.height:
                d = ImageDraw.Draw(im)
                d.ellipse((cx - 9, cy - 9, cx + 9, cy + 9), outline=(255, 0, 60), width=2)
                d.line((cx - 14, cy, cx + 14, cy), fill=(255, 0, 60), width=1)
                d.line((cx, cy - 14, cx, cy + 14), fill=(255, 0, 60), width=1)
        out = os.path.join(tempfile.gettempdir(), f"mcp_shot_{uuid.uuid4().hex[:8]}.jpg")
        im.save(out, "JPEG", quality=quality)
        return {"path": out, "image_width": im.width, "image_height": im.height,
                "screen_physical": [pw, ph], "screen_logical": list(self.size) if self.size else None,
                "cursor_marker_drawn": bool(show_cursor and self.pos)}

    # ------------------------------------------------------------ coordinate math
    def to_logical(self, x, y):
        """Convert screenshot-image coordinates to logical screen coordinates."""
        v = self.view
        if not self.size:
            raise RuntimeError("screen size unknown; session not started")
        pw = v["pw"] or self.size[0]
        ph = v["ph"] or self.size[1]
        lx = (v["ox"] + x * v["sx"]) * self.size[0] / pw
        ly = (v["oy"] + y * v["sy"]) * self.size[1] / ph
        lx = min(max(lx, 0), self.size[0] - 1)
        ly = min(max(ly, 0), self.size[1] - 1)
        return lx, ly

    def to_image(self, lx, ly):
        v = self.view
        pw = v["pw"] or self.size[0]
        ph = v["ph"] or self.size[1]
        return ((lx * pw / self.size[0] - v["ox"]) / v["sx"], (ly * ph / self.size[1] - v["oy"]) / v["sy"])

    # ------------------------------------------------------------ input primitives
    def _abs(self, lx, ly):
        self.notify("NotifyPointerMotionAbsolute", "oa{sv}udd", self.stream, float(lx), float(ly))
        self.pos = (lx, ly)

    def move(self, x, y, duration=0.0):
        self.ensure_session()
        tx, ty = self.to_logical(x, y)
        if duration and duration > 0 and self.pos:
            steps = max(2, int(duration / 0.012))
            sx0, sy0 = self.pos
            for i in range(1, steps + 1):
                f = i / steps
                f = f * f * (3 - 2 * f)          # smoothstep easing
                self._abs(sx0 + (tx - sx0) * f, sy0 + (ty - sy0) * f)
                time.sleep(duration / steps)
        else:
            self._abs(tx, ty)
        ix, iy = self.to_image(tx, ty)
        return {"pointer_image_xy": [round(ix), round(iy)], "pointer_logical_xy": [round(tx), round(ty)]}

    def button(self, name, down: bool):
        code = BUTTONS.get(str(name).lower())
        if code is None:
            raise ValueError(f"unknown mouse button '{name}' (use left/right/middle/back/forward)")
        self.notify("NotifyPointerButton", "oa{sv}iu", code, 1 if down else 0)

    def click(self, x=None, y=None, button="left", clicks=1, interval=0.08, move_duration=0.0):
        self.ensure_session()
        info = {}
        if x is not None and y is not None:
            info = self.move(x, y, move_duration)
            time.sleep(0.03)
        elif self.pos is None:
            raise ValueError("pointer position unknown: pass x and y for the first click")
        for i in range(max(1, int(clicks))):
            self.button(button, True)
            time.sleep(0.03)
            self.button(button, False)
            if i < clicks - 1:
                time.sleep(interval)
        return info

    def drag(self, x1, y1, x2, y2, button="left", duration=0.5):
        self.ensure_session()
        self.move(x1, y1, 0.15)
        time.sleep(0.05)
        self.button(button, True)
        time.sleep(0.08)
        info = self.move(x2, y2, max(duration, 0.1))
        time.sleep(0.08)
        self.button(button, False)
        return info

    def scroll(self, amount, horizontal=False):
        """amount > 0 scrolls down (or right), < 0 up (or left); units are wheel notches."""
        self.ensure_session()
        self.notify("NotifyPointerAxisDiscrete", "oa{sv}ui", 1 if horizontal else 0, int(amount))

    def key(self, name, action="press"):
        self.ensure_session()
        sym = keysym_for(name)
        if action in ("press", "down"):
            self.notify("NotifyKeyboardKeysym", "oa{sv}iu", sym, 1)
        if action in ("press", "up"):
            if action == "press":
                time.sleep(0.02)
            self.notify("NotifyKeyboardKeysym", "oa{sv}iu", sym, 0)

    def hotkey(self, keys):
        self.ensure_session()
        syms = [keysym_for(k) for k in keys]
        for s in syms:
            self.notify("NotifyKeyboardKeysym", "oa{sv}iu", s, 1)
            time.sleep(0.02)
        time.sleep(0.04)
        for s in reversed(syms):
            self.notify("NotifyKeyboardKeysym", "oa{sv}iu", s, 0)
            time.sleep(0.02)

    def type_text(self, text, interval=0.015):
        self.ensure_session()
        for ch in text:
            if ch == "\n":
                sym = 0xFF0D
            elif ch == "\t":
                sym = 0xFF09
            else:
                sym = keysym_for(ch)
            self.notify("NotifyKeyboardKeysym", "oa{sv}iu", sym, 1)
            self.notify("NotifyKeyboardKeysym", "oa{sv}iu", sym, 0)
            if interval:
                time.sleep(interval)


def handle(d: Desktop, cmd: str, a: dict):
    if cmd == "ping":
        return {"pong": True}
    if cmd == "status":
        return {"session_active": bool(d.session), "screen_logical": list(d.size) if d.size else None,
                "pointer_logical_xy": list(d.pos) if d.pos else None}
    if cmd == "screenshot":
        region = a.get("region")
        return d.screenshot(int(a.get("max_width", 1280)), region, bool(a.get("show_cursor", True)))
    if cmd == "start":
        d.ensure_session()
        return {"screen_logical": list(d.size) if d.size else None}
    if cmd == "move":
        return d.move(a["x"], a["y"], float(a.get("duration", 0.2)))
    if cmd == "click":
        return d.click(a.get("x"), a.get("y"), a.get("button", "left"), int(a.get("clicks", 1)),
                       float(a.get("interval", 0.08)), float(a.get("move_duration", 0.15)))
    if cmd == "button":
        d.ensure_session()
        d.button(a.get("button", "left"), a.get("action", "down") == "down")
        return {}
    if cmd == "drag":
        return d.drag(a["x1"], a["y1"], a["x2"], a["y2"], a.get("button", "left"), float(a.get("duration", 0.5)))
    if cmd == "scroll":
        d.scroll(a["amount"], bool(a.get("horizontal", False)))
        return {}
    if cmd == "key":
        d.key(a["name"], a.get("action", "press"))
        return {}
    if cmd == "hotkey":
        d.hotkey(a["keys"])
        return {}
    if cmd == "type":
        d.type_text(a["text"], float(a.get("interval", 0.015)))
        return {}
    if cmd == "position":
        if not d.pos:
            return {"known": False}
        ix, iy = d.to_image(*d.pos)
        return {"known": True, "image_xy": [round(ix), round(iy)], "logical_xy": [round(d.pos[0]), round(d.pos[1])]}
    if cmd == "release":
        d.close_session()
        d.pos = None
        return {}
    raise ValueError(f"unknown command '{cmd}'")


def main():
    real_stdout = sys.stdout
    sys.stdout = sys.stderr          # stray prints must never corrupt the protocol
    d = Desktop()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        rid = None
        try:
            req = json.loads(line)
            rid = req.get("id")
            result = handle(d, req["cmd"], req.get("args") or {})
            out = {"id": rid, "ok": True, "result": result}
        except Exception as e:
            out = {"id": rid, "ok": False, "error": f"{type(e).__name__}: {e}"}
        real_stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        real_stdout.flush()
    d.close_session()


if __name__ == "__main__":
    main()
