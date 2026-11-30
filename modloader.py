"""
Among Us Mod Loader   (version number: see APP_VERSION in engine.py)

The window is a web page (the ui folder) shown with pywebview. This file holds the bridge
between that page and the engine: every method of the Api class below can be called from
the page's JavaScript.

Run with:   python modloader.py        (needs:  pip install pywebview)
Build .exe: double-click build_exe.bat

Version history (bump APP_VERSION in engine.py and add a line here with every change)
  2.0.3  Fix: long lists (like the mod list) couldn't be scrolled; the cards were being squeezed to fit the window.
  2.0.2  Fix: the page's own code reused the name "chrome" and overwrote the browser's window.chrome, which
         pywebview needs to talk to Python. That is why the window said "Couldn't start".
  2.0.1  Fix: the window said "Couldn't start" because the page asked Python for its data before
         pywebview's connection was ready. It now waits and retries, and shows details if it still can't connect.
  2.0.0  New custom interface (HTML/CSS in a window) with an animated video background,
         a Settings screen, and the engine split out into engine.py.
  1.0.0  First numbered release (the older tkinter interface): launch profile, mod on/off list,
         presets, update checking, bundle reinstall, backups & restore, standalone .exe support.
"""

import functools
import os
import pathlib
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.error

import engine

UI_DEFAULTS = {"bg_enabled": True, "tint": 62, "paused": False, "crisp": False}
BG_EXTENSIONS = (".mp4", ".webm", ".gif", ".png", ".jpg", ".jpeg", ".webp")
ERROR_LOG = os.path.join(engine.CONFIG_DIR, "error.log")


class UserError(Exception):
    """A problem the person can fix; shown as-is and not written to the error log."""


def resource_path(rel):
    """Path to a file shipped with the program (works as a script and inside the .exe)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def log_error(exc):
    try:
        os.makedirs(engine.CONFIG_DIR, exist_ok=True)
        with open(ERROR_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S]") + f" v{engine.APP_VERSION}\n")
            f.write("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) + "\n")
    except OSError:
        pass


def friendly(exc):
    if isinstance(exc, PermissionError) and exc.errno is not None:
        return "A file is in use. Close Among Us and try again."
    if isinstance(exc, urllib.error.HTTPError):
        return f"GitHub error {exc.code}."
    if isinstance(exc, urllib.error.URLError):
        return f"Network problem: {exc.reason}"
    return str(exc) or exc.__class__.__name__


def endpoint(fn):
    """Wrap an Api method: one call at a time, errors come back as {"ok": False, "error": ...}."""
    @functools.wraps(fn)
    def wrapper(self, *args):
        with self._lock:
            try:
                out = fn(self, *args)
                return out if isinstance(out, dict) else self._ok()
            except Exception as exc:  # noqa: BLE001 - the page needs an answer, whatever happened
                if not isinstance(exc, (UserError, PermissionError, RuntimeError, urllib.error.URLError)):
                    log_error(exc)
                return {"ok": False, "error": friendly(exc), "state": self._safe_state()}
    return wrapper


def _startfile(target):
    if not hasattr(os, "startfile"):
        raise UserError("This only works on Windows.")
    os.startfile(target)


class Api:
    def __init__(self):
        # Everything is underscore-named so the bridge only exposes the methods meant for the page.
        self._lock = threading.RLock()
        self._window = None
        self._config = engine.load_config()
        for key in ("presets", "mod_sources", "ui"):
            self._config.setdefault(key, {})
        self._latest = {}    # mod key -> {"tag", "release"}
        self._errors = {}    # mod key -> message
        self._pending = None  # a downloaded bundle waiting for the person's OK

    # ---------- helpers ----------

    def _profile(self):
        return self._config.get("profile_path")

    def _profile_ok(self):
        p = self._profile()
        return bool(p) and os.path.exists(os.path.join(p, "Among Us.exe"))

    def _plugins_dir(self):
        return os.path.join(self._profile(), "BepInEx", "plugins") if self._profile() else None

    def _plugins_ok(self):
        return self._profile_ok() and os.path.isdir(self._plugins_dir())

    def _need_plugins(self):
        if not self._plugins_ok():
            raise UserError("Pick a modded profile that has a BepInEx\\plugins folder first.")

    def _save(self):
        engine.save_config(self._config)

    def _mods(self):
        return engine.scan_mods(self._plugins_dir()) if self._plugins_ok() else []

    def _find_mod(self, name):
        for mod_name, _enabled, full in self._mods():
            if mod_name.lower() == str(name).lower():
                return mod_name, full
        raise UserError("That mod isn't in the plugins folder any more.")

    def _status_for(self, key):
        src = self._config["mod_sources"].get(key)
        if not src:
            return "Not linked"
        if key in self._errors:
            return "Error: " + self._errors[key]
        if key not in self._latest:
            return "Not checked yet"
        if src.get("tag") is None:
            return "Installed version unknown"
        return "Up to date" if src["tag"] == self._latest[key]["tag"] else "Update available"

    def _background(self):
        custom = self._config["ui"].get("custom_bg")
        if custom:
            path = os.path.join(engine.CONFIG_DIR, custom)
            if os.path.exists(path):
                kind = "video" if path.lower().endswith((".mp4", ".webm")) else "image"
                return {"src": pathlib.Path(path).as_uri(), "kind": kind, "custom": True}
        if os.path.exists(resource_path(os.path.join("ui", "assets", "background.mp4"))):
            return {"src": "assets/background.mp4", "kind": "video", "custom": False}
        return None

    def _state(self):
        cfg = self._config
        mods = []
        for name, enabled, _full in self._mods():
            key = name.lower()
            src = cfg["mod_sources"].get(key)
            mods.append({
                "name": name, "enabled": enabled,
                "repo": src["repo"] if src else None,
                "asset": src.get("asset", "") if src else "",
                "installed": src.get("tag") if src else None,
                "latest": self._latest[key]["tag"] if key in self._latest else None,
                "status": self._status_for(key),
            })
        enabled_set = {m["name"].lower() for m in mods if m["enabled"]}
        presets = []
        for pname, plist in sorted(cfg["presets"].items(), key=lambda kv: kv[0].lower()):
            presets.append({"name": pname, "mods": list(plist), "count": len(plist),
                            "active": bool(mods) and {x.lower() for x in plist} == enabled_set})
        bundle = cfg.get("bundle") or {}
        return {
            "version": engine.APP_VERSION,
            "profile": {"path": self._profile() or "", "valid": self._profile_ok(), "plugins": self._plugins_ok()},
            "mods": mods,
            "presets": presets,
            "bundle": {"repo": bundle.get("repo", ""), "filter": bundle.get("filter", "steam"), "tag": bundle.get("tag")},
            "ui": {**UI_DEFAULTS, **cfg["ui"]},
            "background": self._background(),
        }

    def _safe_state(self):
        try:
            return self._state()
        except Exception:  # noqa: BLE001
            return None

    def _ok(self, **extra):
        return {"ok": True, "state": self._state(), **extra}

    # ---------- state, profile, launching ----------

    @endpoint
    def get_state(self):
        return self._ok()

    @endpoint
    def choose_profile(self):
        import webview
        kind = webview.FileDialog.FOLDER if hasattr(webview, "FileDialog") else webview.FOLDER_DIALOG
        picked = self._window.create_file_dialog(kind, directory=self._profile() or "")
        if not picked:
            return self._ok(cancelled=True)
        folder = os.path.normpath(picked[0] if isinstance(picked, (list, tuple)) else picked)
        if not os.path.exists(os.path.join(folder, "Among Us.exe")):
            raise UserError("That folder doesn't contain Among Us.exe.")
        self._config["profile_path"] = folder
        self._latest.clear()
        self._errors.clear()
        self._save()
        return self._ok()

    @endpoint
    def launch_profile(self):
        if not self._profile_ok():
            raise UserError("Pick a modded profile first.")
        subprocess.Popen([os.path.join(self._profile(), "Among Us.exe")], cwd=self._profile())
        return self._ok()

    @endpoint
    def launch_vanilla(self):
        _startfile(f"steam://rungameid/{engine.AMONG_US_STEAM_APP_ID}")
        return self._ok()

    @endpoint
    def open_folder(self, which):
        if which == "plugins":
            self._need_plugins()
            _startfile(self._plugins_dir())
        elif which == "backups":
            os.makedirs(engine.BACKUP_DIR, exist_ok=True)
            _startfile(engine.BACKUP_DIR)
        elif which == "settings":
            os.makedirs(engine.CONFIG_DIR, exist_ok=True)
            _startfile(engine.CONFIG_DIR)
        elif which == "errorlog":
            if not os.path.exists(ERROR_LOG):
                raise UserError("No errors have been recorded.")
            _startfile(ERROR_LOG)
        return self._ok()

    # ---------- mods ----------

    @endpoint
    def set_mod(self, name, enabled):
        _name, full = self._find_mod(name)
        engine.set_mod_enabled(full, bool(enabled))
        return self._ok()

    @endpoint
    def set_all(self, enabled):
        self._need_plugins()
        failed = 0
        for _name, _en, full in self._mods():
            try:
                engine.set_mod_enabled(full, bool(enabled))
            except Exception:  # noqa: BLE001
                failed += 1
        return self._ok(failed=failed)

    # ---------- presets ----------

    def _enabled_names(self):
        return sorted(name for name, enabled, _f in self._mods() if enabled)

    @endpoint
    def save_preset(self, name, overwrite=False):
        self._need_plugins()
        name = (name or "").strip()
        if not name:
            raise UserError("Give the preset a name.")
        if name in self._config["presets"] and not overwrite:
            return {"ok": False, "exists": True, "error": f"A preset named '{name}' already exists.",
                    "state": self._state()}
        self._config["presets"][name] = self._enabled_names()
        self._save()
        return self._ok()

    @endpoint
    def update_preset(self, name):
        self._need_plugins()
        if name not in self._config["presets"]:
            raise UserError("That preset no longer exists.")
        self._config["presets"][name] = self._enabled_names()
        self._save()
        return self._ok()

    @endpoint
    def delete_preset(self, name):
        self._config["presets"].pop(name, None)
        self._save()
        return self._ok()

    @endpoint
    def apply_preset(self, name, launch=False):
        self._need_plugins()
        if name not in self._config["presets"]:
            raise UserError("That preset no longer exists.")
        errors, missing = engine.apply_preset(self._plugins_dir(), self._config["presets"][name])
        if launch and not errors:
            subprocess.Popen([os.path.join(self._profile(), "Among Us.exe")], cwd=self._profile())
        return self._ok(errors=errors, missing=missing)

    # ---------- update checking ----------

    @endpoint
    def set_source(self, name, repo_text, asset):
        self._need_plugins()
        mod_name, _full = self._find_mod(name)
        repo = engine.parse_repo(repo_text)
        if not repo:
            raise UserError("Couldn't read that. Use owner/repo or a github.com address.")
        key = mod_name.lower()
        current = self._config["mod_sources"].get(key, {})
        self._config["mod_sources"][key] = {
            "repo": repo, "asset": (asset or "").strip(),
            "tag": current.get("tag") if current.get("repo") == repo else None}
        self._latest.pop(key, None)
        self._errors.pop(key, None)
        self._save()
        return self._ok()

    @endpoint
    def remove_source(self, name):
        key = str(name).lower()
        self._config["mod_sources"].pop(key, None)
        self._latest.pop(key, None)
        self._errors.pop(key, None)
        self._save()
        return self._ok()

    @endpoint
    def mark_up_to_date(self, names):
        done = 0
        for name in names:
            key = str(name).lower()
            if key in self._config["mod_sources"] and key in self._latest:
                self._config["mod_sources"][key]["tag"] = self._latest[key]["tag"]
                done += 1
        if not done:
            raise UserError("Click 'Check for updates' first.")
        self._save()
        return self._ok()

    @endpoint
    def check_updates(self, include_pre=False):
        self._need_plugins()
        present = {name.lower() for name, _e, _f in self._mods()}
        linked = {k: s for k, s in self._config["mod_sources"].items() if k in present}
        if not linked:
            raise UserError("Link at least one mod to a GitHub repo first.")
        results = {}
        for repo in sorted({s["repo"] for s in linked.values()}):
            try:
                results[repo] = engine.get_latest_release(repo, bool(include_pre))
            except Exception as exc:  # noqa: BLE001
                results[repo] = exc
        for key, src in linked.items():
            res = results[src["repo"]]
            if isinstance(res, Exception):
                self._errors[key] = friendly(res)
                self._latest.pop(key, None)
            else:
                self._errors.pop(key, None)
                self._latest[key] = {"tag": res.get("tag_name") or "?", "release": res}
        return self._ok(count=sum(1 for k in linked if self._status_for(k) == "Update available"))

    @endpoint
    def update_mods(self, names):
        self._need_plugins()
        by_key = {name.lower(): (name, full) for name, _e, full in self._mods()}
        results = []
        for raw in names:
            key = str(raw).lower()
            try:
                if key not in by_key:
                    raise UserError("That mod isn't in the plugins folder any more.")
                src = self._config["mod_sources"].get(key)
                if not src or key not in self._latest:
                    raise UserError("Check for updates first.")
                name, full = by_key[key]
                release = self._latest[key]["release"]
                dll_name = os.path.basename(name)
                asset = engine.pick_asset(release, dll_name, src.get("asset"))
                if asset is None:
                    names_found = ", ".join(a["name"] for a in release.get("assets", [])) or "none"
                    raise UserError("Couldn't tell which release file to use. Available: " + names_found
                                    + ". Set the file name under 'Source...'.")
                data = engine.http_get(asset["browser_download_url"], accept="application/octet-stream", timeout=120)
                engine.install_update(full, engine.extract_dll(asset["name"], data, dll_name), engine.BACKUP_DIR)
                src["tag"] = self._latest[key]["tag"]
                self._errors.pop(key, None)
                results.append({"name": name, "ok": True, "tag": src["tag"]})
            except Exception as exc:  # noqa: BLE001
                if not isinstance(exc, (UserError, PermissionError, RuntimeError, urllib.error.URLError)):
                    log_error(exc)
                results.append({"name": str(raw), "ok": False, "error": friendly(exc)})
        self._save()
        return self._ok(results=results)

    # ---------- bundles (mods that ship as a full zip) ----------

    @endpoint
    def bundle_prepare(self, repo_text, name_filter, include_pre=False):
        self._need_plugins()
        repo = engine.parse_repo(repo_text)
        if not repo:
            raise UserError("Couldn't read that repo. Use owner/repo or a github.com address.")
        flt = (name_filter or "").strip()
        release = engine.get_latest_release(repo, bool(include_pre))
        asset, all_zips = engine.pick_bundle_asset(release, flt)
        if asset is None:
            raise UserError("Couldn't pick a single zip from this release. Zips found: "
                            + (", ".join(all_zips) or "none") + ". Try a more specific file name part.")
        data = engine.http_get(asset["browser_download_url"], accept="application/octet-stream", timeout=300)
        bundle = self._config.get("bundle") or {}
        same = bundle.get("repo") == repo
        plan = engine.plan_bundle(self._profile(), data, list(bundle.get("manifest", [])) if same else [])
        tag = release.get("tag_name") or "?"
        self._pending = {"repo": repo, "filter": flt, "tag": tag, "data": data, "plan": plan}
        return self._ok(summary={
            "tag": tag, "installed": bundle.get("tag") if same else None, "file": asset["name"],
            "write": len(plan["write"]), "stale": len(plan["stale"]), "first": not (same and bundle.get("manifest")),
            "kept_config": bool(plan["kept_config"]), "others": plan["others"][:8],
            "others_more": max(0, len(plan["others"]) - 8)})

    @endpoint
    def bundle_commit(self, clear_cache=False):
        p = self._pending
        if not p:
            raise UserError("Nothing is prepared. Start the reinstall again.")
        backup = engine.install_bundle(self._profile(), p["data"], p["plan"], engine.BACKUP_DIR, bool(clear_cache))
        self._config["bundle"] = {"repo": p["repo"], "filter": p["filter"], "tag": p["tag"],
                                  "manifest": p["plan"]["manifest"]}
        self._save()
        self._pending = None
        return self._ok(written=len(p["plan"]["write"]), removed=len(p["plan"]["stale"]), backup=bool(backup))

    @endpoint
    def bundle_cancel(self):
        self._pending = None
        return self._ok()

    # ---------- backups ----------

    def _backup(self, bid):
        for item in engine.list_backups(engine.BACKUP_DIR):
            if os.path.basename(item["path"]) == bid:
                return item
        raise UserError("That backup no longer exists.")

    @endpoint
    def backups_list(self):
        items = [{"id": os.path.basename(i["path"]), "kind": i["kind"], "label": i["label"],
                  "when": engine._stamp_text(i["stamp"]), "size": engine.human_size(i["size"])}
                 for i in engine.list_backups(engine.BACKUP_DIR)]
        return self._ok(items=items)

    @endpoint
    def restore_preview(self, bid):
        self._need_plugins()
        item = self._backup(bid)
        when = engine._stamp_text(item["stamp"])
        if item["kind"] == "mod":
            return self._ok(kind="mod", when=when, label=item["label"], lines=[
                "The version installed now is saved to a new backup first."])
        plan = engine.plan_bundle_restore(self._profile(), item["path"])
        lines = [f"{len(plan['write'])} file(s) will be put back to their old versions."]
        lines.append(f"{len(plan['remove'])} file(s) that install added will be removed." if plan["remove"]
                     else "No added files are recorded in this backup, so none will be removed.")
        lines.append("Your settings in BepInEx\\config aren't touched.")
        lines.append("Your current files are saved to a new backup first, so you can undo this.")
        return self._ok(kind="bundle", when=when, label=item["label"], lines=lines)

    @endpoint
    def restore_do(self, bid):
        self._need_plugins()
        item = self._backup(bid)
        if item["kind"] == "mod":
            dest, found = engine.restore_mod_backup(self._plugins_dir(), item["path"], engine.BACKUP_DIR)
            rel = os.path.relpath(dest, self._plugins_dir()).replace("\\", "/")
            if rel.lower().endswith(engine.DISABLED_SUFFIX):
                rel = rel[:-len(engine.DISABLED_SUFFIX)]
            src = self._config["mod_sources"].get(rel.lower())
            if src:
                src["tag"] = None
            self._latest.pop(rel.lower(), None)
            self._save()
            return self._ok(found=found)
        plan = engine.plan_bundle_restore(self._profile(), item["path"])
        engine.restore_bundle_backup(self._profile(), item["path"], plan, engine.BACKUP_DIR)
        if self._config.get("bundle"):
            self._config["bundle"]["tag"] = None
        self._save()
        return self._ok(found=True)

    @endpoint
    def backup_delete(self, bid):
        os.remove(self._backup(bid)["path"])
        return self._ok()

    # ---------- look and feel ----------

    @endpoint
    def set_ui(self, key, value):
        if key == "tint":
            value = max(0, min(100, int(value)))
        elif key in ("bg_enabled", "paused", "crisp"):
            value = bool(value)
        else:
            raise UserError("Unknown setting.")
        self._config["ui"][key] = value
        self._save()
        return self._ok()

    @endpoint
    def choose_background(self):
        import webview
        kind = webview.FileDialog.OPEN if hasattr(webview, "FileDialog") else webview.OPEN_DIALOG
        picked = self._window.create_file_dialog(
            kind, allow_multiple=False,
            file_types=("Images and videos (*.gif;*.png;*.jpg;*.jpeg;*.webp;*.mp4;*.webm)",))
        if not picked:
            return self._ok(cancelled=True)
        source = picked[0] if isinstance(picked, (list, tuple)) else picked
        ext = os.path.splitext(source)[1].lower()
        if ext not in BG_EXTENSIONS:
            raise UserError("Use a .mp4, .webm, .gif, .png, .jpg or .webp file.")
        os.makedirs(engine.CONFIG_DIR, exist_ok=True)
        name = "background" + ext
        shutil.copyfile(source, os.path.join(engine.CONFIG_DIR, name))
        old = self._config["ui"].get("custom_bg")
        if old and old != name:
            try:
                os.remove(os.path.join(engine.CONFIG_DIR, old))
            except OSError:
                pass
        self._config["ui"]["custom_bg"] = name
        self._save()
        return self._ok()

    @endpoint
    def reset_background(self):
        old = self._config["ui"].pop("custom_bg", None)
        if old:
            try:
                os.remove(os.path.join(engine.CONFIG_DIR, old))
            except OSError:
                pass
        self._save()
        return self._ok()


def _fatal(message):
    """Last-resort error box (the .exe has no console)."""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, message, "Among Us Mod Loader", 0x10)
    except Exception:  # noqa: BLE001
        print(message, file=sys.stderr)


def main():
    if "--version" in sys.argv[1:]:
        print(engine.APP_VERSION)  # used by build_exe.bat to name the .exe
        return
    try:
        import webview
        api = Api()
        window = webview.create_window(
            f"Among Us Mod Loader v{engine.APP_VERSION}",
            url=resource_path(os.path.join("ui", "index.html")),
            js_api=api, width=1320, height=840, min_size=(1000, 640), background_color="#14161a")
        api._window = window
        webview.start()
    except Exception as exc:  # noqa: BLE001
        log_error(exc)
        _fatal(f"The program couldn't start:\n\n{exc}\n\nDetails were saved to:\n{ERROR_LOG}")


if __name__ == "__main__":
    main()
