"""
Engine for the Among Us Mod Loader: everything that touches files, settings and GitHub.
There is no user-interface code in here (the interface lives in the ui folder).
"""

import io
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.request
import zipfile

APP_VERSION = "2.0.3"  # MAJOR.MINOR.PATCH - bumped with every change (history is in modloader.py)

AMONG_US_STEAM_APP_ID = "945360"

CONFIG_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "AmongUsModLoader")

CONFIG_FILE = os.path.join(CONFIG_DIR, "config.json")

DISABLED_SUFFIX = ".disabled"

def load_config():
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}

def save_config(config):
    os.makedirs(CONFIG_DIR, exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)

def scan_mods(plugins_dir):
    """Return a sorted list of (name, enabled, full_path) for every mod file.
    'name' is the path relative to the plugins folder, always with '/' separators
    and always ending in .dll (even when the file is currently disabled)."""
    mods = []
    for folder, _dirs, files in os.walk(plugins_dir):
        for fname in files:
            lower = fname.lower()
            if lower.endswith(".dll"):
                enabled = True
            elif lower.endswith(".dll" + DISABLED_SUFFIX):
                enabled = False
            else:
                continue
            full = os.path.join(folder, fname)
            rel = os.path.relpath(full, plugins_dir).replace("\\", "/")
            if not enabled:
                rel = rel[: -len(DISABLED_SUFFIX)]
            mods.append((rel, enabled, full))
    mods.sort(key=lambda m: m[0].lower())
    return mods

def set_mod_enabled(full_path, enable):
    """Rename a mod file to enable or disable it. Returns the new path."""
    if enable and full_path.lower().endswith(DISABLED_SUFFIX):
        new_path = full_path[: -len(DISABLED_SUFFIX)]
    elif not enable and not full_path.lower().endswith(DISABLED_SUFFIX):
        new_path = full_path + DISABLED_SUFFIX
    else:
        return full_path
    if os.path.exists(new_path):
        raise FileExistsError(f"Both versions of this file exist:\n{new_path}")
    os.rename(full_path, new_path)
    return new_path

def apply_preset(plugins_dir, enabled_names):
    """Make exactly the mods in 'enabled_names' enabled and everything else disabled.
    Returns (errors, missing): errors = mods that couldn't be changed,
    missing = mods named in the preset that aren't in the plugins folder anymore."""
    wanted = {n.lower() for n in enabled_names}
    present = set()
    errors = []
    for name, _enabled, full in scan_mods(plugins_dir):
        present.add(name.lower())
        try:
            set_mod_enabled(full, name.lower() in wanted)
        except Exception as e:
            errors.append(f"{name}: {e}")
    missing = [n for n in enabled_names if n.lower() not in present]
    return errors, missing

GITHUB_API = "https://api.github.com"

USER_AGENT = f"AmongUsModLoader/{APP_VERSION}"

BACKUP_DIR = os.path.join(CONFIG_DIR, "backups")

def parse_repo(text):
    """Accept 'owner/repo' or a GitHub web address; return 'owner/repo' or None."""
    text = (text or "").strip()
    m = re.search(r"github\.com/([\w.-]+)/([\w.-]+)", text)
    if m:
        repo = m.group(2)
        if repo.endswith(".git"):
            repo = repo[:-4]
        return f"{m.group(1)}/{repo}"
    if re.fullmatch(r"[\w.-]+/[\w.-]+", text):
        return text
    return None

def http_get(url, accept="application/vnd.github+json", timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()

def get_latest_release(repo, include_prerelease=False):
    """Return GitHub's release info (a dict) for the newest release of 'repo'."""
    try:
        if include_prerelease:
            releases = json.loads(http_get(f"{GITHUB_API}/repos/{repo}/releases?per_page=10"))
            releases = [r for r in releases if not r.get("draft")]
            if not releases:
                raise RuntimeError("No releases found.")
            return releases[0]
        return json.loads(http_get(f"{GITHUB_API}/repos/{repo}/releases/latest"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise RuntimeError("No release found (check the repo name, or tick 'Include pre-releases').")
        if e.code == 403:
            raise RuntimeError("GitHub rate limit reached - wait a while and try again.")
        raise RuntimeError(f"GitHub error {e.code}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network problem: {e.reason}")

def pick_asset(release, dll_name, saved_asset=None):
    """Choose which downloadable file of a release holds the mod. Returns None if unclear."""
    assets = release.get("assets", [])
    by_name = {a["name"].lower(): a for a in assets}
    if saved_asset and saved_asset.lower() in by_name:
        return by_name[saved_asset.lower()]
    if dll_name.lower() in by_name:
        return by_name[dll_name.lower()]
    dlls = [a for a in assets if a["name"].lower().endswith(".dll")]
    if len(dlls) == 1:
        return dlls[0]
    zips = [a for a in assets if a["name"].lower().endswith(".zip")]
    if len(zips) == 1:
        return zips[0]
    return None

def extract_dll(asset_name, data, dll_name):
    """Get the mod's .dll bytes out of a downloaded release file (.dll or .zip)."""
    lower = asset_name.lower()
    if lower.endswith(".dll"):
        dll = data
    elif lower.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            matches = sorted((n for n in z.namelist()
                              if os.path.basename(n).lower() == dll_name.lower()), key=len)
            if not matches:
                raise RuntimeError(f"{dll_name} wasn't found inside {asset_name}.")
            dll = z.read(matches[0])
    else:
        raise RuntimeError(f"Don't know how to handle {asset_name} (only .dll and .zip).")
    if not dll.startswith(b"MZ"):
        raise RuntimeError("Downloaded file doesn't look like a valid .dll - not installing it.")
    return dll

def install_update(full_path, new_bytes, backup_dir):
    """Back up the current file, then replace it. Keeps the .disabled suffix if the mod is disabled.
    Returns the backup's path."""
    os.makedirs(backup_dir, exist_ok=True)
    t = time.time()
    while True:  # never overwrite an earlier backup made in the same second
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(t))
        backup = os.path.join(backup_dir, f"{os.path.basename(full_path)}.{stamp}.bak")
        if not os.path.exists(backup):
            break
        t += 1
    shutil.copy2(full_path, backup)
    tmp = full_path + ".new"
    try:
        with open(tmp, "wb") as f:
            f.write(new_bytes)
        os.replace(tmp, full_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return backup

BUNDLE_KEEP_PREFIXES = ("BepInEx/config/",)

def pick_bundle_asset(release, name_filter=""):
    """Pick the one .zip of a release whose name contains 'name_filter'.
    Returns (asset or None, list of all zip names)."""
    zips = [a for a in release.get("assets", []) if a["name"].lower().endswith(".zip")]
    if name_filter:
        matches = [a for a in zips if name_filter.lower() in a["name"].lower()]
    else:
        matches = zips
    return (matches[0] if len(matches) == 1 else None), [a["name"] for a in zips]

def _bundle_entries(zf):
    """(zip_name, relative_path) for every file in the zip. If everything is wrapped in an
    extra top-level folder, that folder is stripped. Unsafe paths are skipped."""
    names = [n for n in zf.namelist() if not n.endswith("/")]
    prefix = ""
    for n in names:
        i = n.find("BepInEx/")
        if i >= 0 and (i == 0 or n[i - 1] == "/"):
            prefix = n[:i]
            break
    out = []
    for n in names:
        if not n.startswith(prefix):
            continue
        rel = n[len(prefix):]
        parts = rel.split("/")
        if rel.startswith("/") or ".." in parts or ":" in parts[0]:
            continue
        out.append((n, rel))
    return out

def _target_path(profile, rel):
    root = os.path.normpath(profile)
    full = os.path.normpath(os.path.join(root, *rel.split("/")))
    if not full.startswith(root + os.sep):
        raise RuntimeError(f"Unsafe path in zip: {rel}")
    return full

def plan_bundle(profile, zip_bytes, previous_manifest):
    """Work out what installing this bundle zip would do, without changing anything."""
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
            entries = _bundle_entries(z)
    except zipfile.BadZipFile:
        raise RuntimeError("The downloaded file isn't a valid zip.")
    if not any(rel.startswith("BepInEx/") for _n, rel in entries):
        raise RuntimeError("This zip doesn't look like a BepInEx mod bundle (no BepInEx folder inside).")

    new_rel = {rel for _n, rel in entries}
    write, kept_config = [], []
    for zname, rel in entries:
        target = _target_path(profile, rel)
        if rel.startswith(BUNDLE_KEEP_PREFIXES) and os.path.exists(target):
            kept_config.append(rel)
            continue
        dest = target
        # a mod you've disabled stays disabled (we update the .disabled file instead)
        if (target.lower().endswith(".dll") and not os.path.exists(target)
                and os.path.exists(target + DISABLED_SUFFIX)):
            dest = target + DISABLED_SUFFIX
        write.append((zname, rel, dest))

    # files the previous bundle install put there that the new zip no longer has
    stale = []
    for rel in previous_manifest or []:
        if rel in new_rel or rel.startswith(BUNDLE_KEEP_PREFIXES):
            continue
        base = _target_path(profile, rel)
        for cand in (base, base + DISABLED_SUFFIX):
            if os.path.exists(cand):
                stale.append(cand)

    # mods in the plugins folder that aren't part of this bundle (they're left alone)
    plugins = os.path.join(profile, "BepInEx", "plugins")
    plugin_prefix = "bepinex/plugins/"
    bundle_names = {rel.lower()[len(plugin_prefix):] for rel in new_rel if rel.lower().startswith(plugin_prefix)}
    previous_names = {rel.lower()[len(plugin_prefix):] for rel in (previous_manifest or [])
                      if rel.lower().startswith(plugin_prefix)}
    others = []
    if os.path.isdir(plugins):
        others = [name for name, _e, _f in scan_mods(plugins)
                  if name.lower() not in bundle_names and name.lower() not in previous_names]

    return {"write": write, "stale": stale, "kept_config": kept_config,
            "others": others, "manifest": sorted(new_rel)}

def install_bundle(profile, zip_bytes, plan, backup_dir, clear_cache=False):
    """Apply a plan from plan_bundle. Backs up every file it replaces or removes into one zip.
    Returns the backup's path (or None if there was nothing to back up)."""
    touched = [dest for _z, _r, dest in plan["write"] if os.path.exists(dest)] + plan["stale"]

    # 1. check nothing is locked (the game running) BEFORE changing anything
    for p in touched:
        try:
            with open(p, "r+b"):
                pass
        except OSError:
            raise PermissionError(f"{os.path.relpath(p, profile)} is in use - close Among Us and try again.")

    # 2. back up (also records which files this install adds, so a rollback can remove them)
    added = [dest for _z, _r, dest in plan["write"] if not os.path.exists(dest)]
    backup = _write_backup_zip(profile, touched, added, backup_dir)

    # 3. remove leftovers from the previous bundle version
    for p in plan["stale"]:
        os.remove(p)

    # 4. optionally clear BepInEx's generated files (rebuilt on the next launch)
    if clear_cache:
        for sub in ("cache", "interop"):
            d = os.path.join(profile, "BepInEx", sub)
            if os.path.isdir(d):
                shutil.rmtree(d)

    # 5. write the new files
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        for zname, _rel, dest in plan["write"]:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".new"
            try:
                with open(tmp, "wb") as f:
                    f.write(z.read(zname))
                os.replace(tmp, dest)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
    return backup

BACKUP_MOD_RE = re.compile(r"^(?P<name>.+)\.(?P<stamp>\d{8}-\d{6})\.bak$")

BACKUP_BUNDLE_RE = re.compile(r"^bundle-(?P<stamp>\d{8}-\d{6})\.zip$")

ADDED_LIST_NAME = "modloader_added.txt"

def _write_backup_zip(profile, touched, added, backup_dir):
    """Save 'touched' files (they're about to be replaced/removed) into a new bundle-<time>.zip.
    'added' files don't exist yet; they're only listed so a rollback knows to remove them."""
    if not touched and not added:
        return None
    os.makedirs(backup_dir, exist_ok=True)
    t = time.time()
    while True:
        path = os.path.join(backup_dir, f"bundle-{time.strftime('%Y%m%d-%H%M%S', time.localtime(t))}.zip")
        if not os.path.exists(path):
            break
        t += 1
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as bz:
        for p in touched:
            bz.write(p, os.path.relpath(p, profile))
        if added:
            bz.writestr(ADDED_LIST_NAME,
                        "\n".join(os.path.relpath(p, profile).replace(os.sep, "/") for p in added))
    return path

def _stamp_text(stamp):
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.strptime(stamp, "%Y%m%d-%H%M%S"))
    except ValueError:
        return stamp

def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024

def list_backups(backup_dir):
    """Every backup the loader has made, newest first."""
    items = []
    if not os.path.isdir(backup_dir):
        return items
    for fname in os.listdir(backup_dir):
        full = os.path.join(backup_dir, fname)
        if not os.path.isfile(full):
            continue
        m = BACKUP_BUNDLE_RE.match(fname)
        if m:
            try:
                with zipfile.ZipFile(full) as z:
                    count = len([n for n in z.namelist() if n != ADDED_LIST_NAME])
                label = f"{count} file(s) replaced or removed by a bundle install"
            except zipfile.BadZipFile:
                label = "(unreadable zip)"
            items.append({"path": full, "kind": "bundle", "label": label,
                          "stamp": m.group("stamp"), "size": os.path.getsize(full)})
            continue
        m = BACKUP_MOD_RE.match(fname)
        if m:
            items.append({"path": full, "kind": "mod", "label": m.group("name"),
                          "stamp": m.group("stamp"), "size": os.path.getsize(full)})
    items.sort(key=lambda i: i["stamp"], reverse=True)
    return items

def restore_mod_backup(plugins_dir, backup_path, backup_dir):
    """Put an old copy of a single mod back (keeping its current on/off state).
    The version being replaced is backed up first. Returns (destination_path, mod_was_found)."""
    m = BACKUP_MOD_RE.match(os.path.basename(backup_path))
    if not m:
        raise RuntimeError("That isn't a single-mod backup.")
    original = m.group("name")  # e.g. Cool.dll or Cool.dll.disabled
    base = original[:-len(DISABLED_SUFFIX)] if original.lower().endswith(DISABLED_SUFFIX) else original
    dest = None
    for name, _enabled, full in scan_mods(plugins_dir):
        if os.path.basename(name).lower() == base.lower():
            dest = full
            break
    found = dest is not None
    if dest is None:
        dest = os.path.join(plugins_dir, original)
    with open(backup_path, "rb") as f:
        data = f.read()
    if os.path.exists(dest):
        install_update(dest, data, backup_dir)  # backs up what's there now, then replaces it
    else:
        with open(dest, "wb") as f:
            f.write(data)
    return dest, found

def plan_bundle_restore(profile, backup_path):
    """What restoring a bundle backup would do, without changing anything."""
    write, remove = [], []
    with zipfile.ZipFile(backup_path) as z:
        names = z.namelist()
        added = []
        if ADDED_LIST_NAME in names:
            added = [ln.strip() for ln in z.read(ADDED_LIST_NAME).decode("utf-8").splitlines() if ln.strip()]
    for member in names:
        if member == ADDED_LIST_NAME:
            continue
        try:
            target = _target_path(profile, member)
        except RuntimeError:
            continue
        dest = target
        if target.lower().endswith(DISABLED_SUFFIX):
            base = target[:-len(DISABLED_SUFFIX)]
            if os.path.exists(base) and not os.path.exists(target):
                dest = base  # you've re-enabled it since; keep it enabled
        elif (target.lower().endswith(".dll") and not os.path.exists(target)
              and os.path.exists(target + DISABLED_SUFFIX)):
            dest = target + DISABLED_SUFFIX  # you've disabled it since; keep it disabled
        write.append((member, dest))
    for rel in added:
        if rel.startswith(BUNDLE_KEEP_PREFIXES):
            continue
        try:
            base = _target_path(profile, rel)
        except RuntimeError:
            continue
        for cand in (base, base + DISABLED_SUFFIX):
            if os.path.exists(cand):
                remove.append(cand)
    return {"write": write, "remove": remove}

def restore_bundle_backup(profile, backup_path, plan, backup_dir):
    """Apply plan_bundle_restore. What gets replaced or removed is backed up first.
    Returns the new safety backup's path."""
    touched = [dest for _m, dest in plan["write"] if os.path.exists(dest)] + plan["remove"]
    for p in touched:  # make sure nothing is locked before changing anything
        try:
            with open(p, "r+b"):
                pass
        except OSError:
            raise PermissionError(f"{os.path.relpath(p, profile)} is in use - close Among Us and try again.")
    added = [dest for _m, dest in plan["write"] if not os.path.exists(dest)]
    safety = _write_backup_zip(profile, touched, added, backup_dir)
    for p in plan["remove"]:
        os.remove(p)
    with zipfile.ZipFile(backup_path) as z:
        for member, dest in plan["write"]:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".new"
            try:
                with open(tmp, "wb") as f:
                    f.write(z.read(member))
                os.replace(tmp, dest)
            finally:
                if os.path.exists(tmp):
                    os.remove(tmp)
    return safety
