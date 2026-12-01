"""A stand-in for the server's saves API, shared by the sync and GUI-flow tests."""

import zipfile
from pathlib import Path


class FakeServer:
    """The server's saves API, holding uploaded archives in memory."""

    def __init__(self, own_device=1):
        self.versions: list[dict] = []
        self.blobs: dict[int, bytes] = {}
        self.devices = {1: {"id": 1, "name": "desktop"}, 2: {"id": 2, "name": "desktop-2"}}
        self.uploads = []
        self.manifest: list[str] | None = []  # what save_paths answers; None is a server that cannot say
        self.manifest_asked = 0
        self.rules = {"blacklist": [], "whitelist": []}  # what save_rules answers; None is a server that cannot say
        self.removed_files: list[tuple[int, list[str]]] = []

    def upload_save(self, game_id, device_id, archive, trigger, source=None):
        data = Path(archive).read_bytes()
        keys = sorted(zipfile.ZipFile(archive).namelist())
        version = {
            "id": len(self.versions) + 1,
            "device_id": device_id,
            "trigger": trigger,
            "source": source,
            "created_at": f"2026-10-04T10:00:{len(self.versions):02d}Z",
        }
        self.versions.append(version)
        self.blobs[version["id"]] = data
        self.uploads.append((trigger, keys))
        return {"version": version, "created": True}

    def save_rules(self, game_id):
        return None if self.rules is None else {k: list(v) for k, v in self.rules.items()}

    def add_save_rules(self, game_id, kind, paths):
        other = "whitelist" if kind == "blacklist" else "blacklist"
        self.rules[other] = [p for p in self.rules[other] if p not in paths]
        self.rules[kind] += [p for p in paths if p not in self.rules[kind]]
        return self.save_rules(game_id)

    def remove_save_rules(self, game_id, paths):
        for kind in ("blacklist", "whitelist"):
            self.rules[kind] = [p for p in self.rules[kind] if p not in paths]
        return self.save_rules(game_id)

    def get_save(self, version_id):
        keys = zipfile.ZipFile(__import__("io").BytesIO(self.blobs[version_id])).infolist()
        files = [{"path": m.filename, "size": m.file_size} for m in keys if not m.is_dir()]
        return {"id": version_id, "file_count": len(files), "manifest": files}

    def remove_save_files(self, version_id, paths):
        self.removed_files.append((version_id, list(paths)))
        return self.get_save(version_id)

    def save_paths(self, game_id):
        self.manifest_asked += 1
        return self.manifest

    def list_saves(self, game_id):
        by_device = {}
        for v in self.versions:
            by_device.setdefault(v["device_id"], []).append(v)
        return {
            "devices": [{"device": self.devices[d], "versions": list(reversed(vs))} for d, vs in by_device.items()],
            "keep_versions": 3,
        }

    def save_restored(self, version_id, device_id, files):
        self.restored_notices = getattr(self, "restored_notices", [])
        self.restored_notices.append((version_id, device_id, files))
        return True

    def download_save(self, version_id, dest, on_progress=None):
        Path(dest).parent.mkdir(parents=True, exist_ok=True)
        if on_progress:
            on_progress(len(self.blobs[version_id]), len(self.blobs[version_id]))
        Path(dest).write_bytes(self.blobs[version_id])

    def add_foreign_version(self, files: dict[str, bytes], device_id=2, game_id=None, fs_name=None):
        import io

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for key, data in files.items():
                z.writestr(key, data)
        version = {"id": len(self.versions) + 1, "device_id": device_id, "created_at": f"2026-10-05T10:00:{len(self.versions):02d}Z"}
        if game_id is not None:  # made by another version of the title
            version.update(game_id=game_id, fs_name=fs_name)
        self.versions.append(version)
        self.blobs[version["id"]] = buf.getvalue()
        return version
