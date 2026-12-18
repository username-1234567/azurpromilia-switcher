"""比对两份清单，生成硬链接与增量下载计划。"""

from __future__ import annotations

import csv
import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from . import hashes, native
from .hashes import md5_of

FIELDS = ["action", "size", "md5", "path", "src_or_url", "hash_kind"]


def safe_rel(path: str) -> str:
    """清单和计划表都来自网路或手工编辑，路径必须先挡住绝对路径和 `..`。

    不挡住的话，`link` / `fetch` / `repair` 里的 `target / row["path"]` 能把文件
    写到目标目录外面（比如 `../../Windows/...`），删除类操作也会跟着越界。
    """
    text = str(path).replace("\\", "/").strip()
    win = PureWindowsPath(text)
    parts = [p for p in text.split("/") if p]
    if not text or not parts or win.drive or win.root or ".." in parts:
        raise ValueError(f"清单里有非法相对路径，已拒绝：{path!r}")
    return "/".join(parts)


def _as_int(text: str) -> int | None:
    try:
        return int(text)
    except (TypeError, ValueError):
        return None


def validate_dirs(base_dir: Path, target_dir: Path) -> None:
    base_resolved = base_dir.resolve()
    target_resolved = target_dir.resolve()
    if target_resolved == base_resolved:
        raise ValueError("目标目录和源区是同一个")
    if target_resolved.is_relative_to(base_resolved) or base_resolved.is_relative_to(target_resolved):
        raise ValueError("目标目录和源区不能互相包含")


def path_mapper(target: dict, base: dict | None = None):
    """目录名换算规则：把目标区的路径换成基区里的路径。

    `path_map` 记的是「自己 → 另一套名字」。所以目标区那份直接可用；基区那份要反过来用，
    否则拿日服当源区、台服当目标时，一条都对不上（日服在 `AzurPromiliaJP_Data` 下）。
    """
    rules: list[tuple[str, str]] = []

    def add(items, invert: bool = False) -> None:
        for item in items or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                first, second = str(item[0]), str(item[1])
                rules.append((second, first) if invert else (first, second))

    add(target.get("path_map"))
    if base is not None:
        add(base.get("path_map"), invert=True)

    def apply(path: str) -> str:
        for src, dst in rules:
            if path == src:
                return dst
            if src.endswith("/") and path.startswith(src):
                return dst + path[len(src):]
        return path

    return apply, [r[0].rstrip("/") for r in rules]


@dataclass
class PlanStats:
    link_files: int = 0
    link_bytes: int = 0
    reuse_files: int = 0
    reuse_bytes: int = 0
    ready_files: int = 0
    ready_bytes: int = 0
    download_files: int = 0
    download_bytes: int = 0

    def render(self, target_total: int) -> str:
        lines = [
            f"  硬链接 {self.link_files:,} 个，{self.link_bytes / 2**30:.2f} GiB",
        ]
        if self.reuse_files:
            lines.append(f"  复用 {self.reuse_files:,} 个，{self.reuse_bytes / 2**30:.2f} GiB")
        if self.ready_files:
            lines.append(
                f"  已就绪 {self.ready_files:,} 个，{self.ready_bytes / 2**30:.2f} GiB"
                "（目标区已有同大小文件，不重新下载）"
            )
        lines.append(f"  下载 {self.download_files:,} 个，{self.download_bytes / 2**30:.2f} GiB")
        lines.append(
            f"  新增占用 {self.download_bytes / 2**30:.2f} GiB"
            f"（完整安装 {target_total / 2**30:.2f} GiB）"
        )
        return "\n".join(lines)


def _scan_extra(local_dir: Path, base_paths: set[str]) -> dict[tuple[str, int], Path]:
    index: dict[tuple[str, int], Path] = {}

    def walk(folder: Path, prefix: str) -> None:
        try:
            with os.scandir(folder) as entries:
                children = list(entries)
        except OSError:
            return
        for entry in children:
            rel = f"{prefix}/{entry.name}" if prefix else entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    walk(Path(entry.path), rel)
                    continue
                if rel in base_paths:
                    continue
                size = entry.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            index.setdefault((entry.name, size), Path(entry.path))

    walk(local_dir, "")
    return index


def _md5_for(base_dir: Path, rels: list[str], cache: Path | None) -> dict[str, str]:
    if not rels:
        return {}
    md5_cache = cache.with_name("md5.json") if cache is not None else None
    stored: dict[str, list] = {}
    if md5_cache is not None and md5_cache.exists():
        try:
            raw = json.loads(md5_cache.read_text("utf-8"))
            if isinstance(raw, dict):
                stored = raw
        except (OSError, ValueError):
            stored = {}

    root_key = os.path.normcase(str(base_dir.resolve()))
    result: dict[str, str] = {}
    todo: list[tuple[str, str, int, int]] = []
    for rel in rels:
        key = f"{root_key}|{rel.lower()}"
        try:
            st = (base_dir / rel).stat()
        except OSError:
            continue
        hit = stored.get(key)
        if hit and len(hit) == 3 and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
            result[rel] = str(hit[2])
        else:
            todo.append((rel, key, st.st_size, st.st_mtime_ns))

    if todo:
        workers = min(8, os.cpu_count() or 4, len(todo))

        def _one(item: tuple[str, str, int, int]) -> tuple[str, str, int, int, str | None]:
            rel, key, size, mtime_ns = item
            try:
                return rel, key, size, mtime_ns, hashes.md5_of(base_dir / rel)
            except OSError:
                return rel, key, size, mtime_ns, None

        done = 0
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for rel, key, size, mtime_ns, digest in pool.map(_one, todo):
                done += 1
                if digest is not None:
                    result[rel] = digest
                    stored[key] = [size, mtime_ns, digest]
                if done % 2000 == 0:
                    print(f"    {done:,}/{len(todo):,}")
        if md5_cache is not None:
            try:
                md5_cache.parent.mkdir(parents=True, exist_ok=True)
                tmp = md5_cache.with_suffix(".tmp")
                tmp.write_text(json.dumps(stored, separators=(",", ":")), "utf-8")
                os.replace(tmp, md5_cache)
            except OSError:
                pass
    return result


def build(
    base: dict,
    target: dict,
    local_dir: Path | None = None,
    base_dir: Path | None = None,
    cache: Path | None = None,
    trust_names: bool = False,
    existing: Path | None = None,
) -> tuple[list[dict], PlanStats]:
    """比对两份清单，生成计划。

    `existing` 是已装好的目标目录：其中大小已符合清单的文件记为 `ready`，
    不再下载。目标目录即将被清空（`--reinstall`）时不要传。
    """
    a_files = base["files"]
    b_files = target["files"]
    # 两侧清单都是远端数据：目标侧决定写哪，源侧决定读哪、链哪，都得挡住越界路径
    for path in list(a_files) + list(b_files):
        safe_rel(path)
    host = target.get("cdn_host") or base.get("cdn_host") or ""
    a_lower = {k.lower(): k for k in a_files}
    a_kind = hashes.kind_of(base)
    b_kind = hashes.kind_of(target)
    cross_kind = a_kind != b_kind
    map_path, prefixes = path_mapper(target, base)
    if prefixes:
        print(f"  路径映射 {len(prefixes)} 条：{'、'.join(prefixes)}")

    extra: dict[tuple[str, int], Path] = {}
    if local_dir and local_dir.is_dir():
        print(f"  扫描本地额外文件 {local_dir}")
        extra = _scan_extra(local_dir, set(a_files))
        print(f"    清单外 {len(extra):,} 项")

    # 先找「路径对得上、大小也一致」的候选，再决定要不要核对内容
    pairs: list[tuple[str, str, dict]] = []
    for path, info in b_files.items():
        src = a_lower.get(path.lower())
        if src is None:
            mapped = map_path(path)
            if mapped != path:
                src = a_lower.get(mapped.lower())
        if src is not None and a_files[src]["size"] == info["size"]:
            pairs.append((path, src, info))

    src_of = {p: s for p, s, _i in pairs}
    verified: set[str] = set()
    if pairs and not cross_kind:
        verified = {p for p, s, i in pairs if a_files[s]["md5"] == i["md5"]}
    elif pairs and cross_kind:
        pool = sum(i["size"] for _p, _s, i in pairs)
        if trust_names:
            verified = {p for p, _s, _i in pairs}
            print(f"  同名同大小 {len(pairs):,} 个 / {pool / 2**30:.2f} GiB，"
                  "已按 --trust-names 直接采用，未核对内容")
        elif base_dir is None:
            print(f"  校验方式不同（{hashes.label(a_kind)} / {hashes.label(b_kind)}），"
                  "没给 --base-dir 无法核对内容，这 %d 个按下载处理" % len(pairs))
        elif b_kind == hashes.MD5:
            # 源区是 CRC64、目标区是 MD5：只能用 MD5 算源区文件，才能和目标清单比
            print(f"  校验方式不同（{hashes.label(a_kind)} / {hashes.label(b_kind)}），"
                  f"用 MD5 核对 {len(pairs):,} 个同名同大小文件 / {pool / 2**30:.2f} GiB")
            table = _md5_for(base_dir, [s for _p, s, _i in pairs], cache)
            verified = {p for p, s, i in pairs if table.get(s) == i["md5"]}
            print(f"  内容一致 {len(verified):,} 个，不一致 {len(pairs) - len(verified):,} 个")
        else:
            print(f"  校验方式不同（{hashes.label(a_kind)} / {hashes.label(b_kind)}），"
                  f"核对 {len(pairs):,} 个同名同大小文件 / {pool / 2**30:.2f} GiB")
            try:
                table = native.crc64_for(base_dir, [s for _p, s, _i in pairs], cache)
            except native.NativeError as exc:
                print(f"  核对失败：{exc}")
                table = {}
            verified = {p for p, s, i in pairs
                        if table.get(s) is not None and table[s] == _as_int(i["md5"])}
            print(f"  内容一致 {len(verified):,} 个，不一致 {len(pairs) - len(verified):,} 个")

    stats = PlanStats()
    rows: list[dict] = []
    for path, info in b_files.items():
        if path in verified:
            src = src_of[path]
            rows.append({"action": "link", "size": info["size"], "md5": info["md5"],
                         "path": path, "src_or_url": src, "hash_kind": b_kind})
            stats.link_files += 1
            stats.link_bytes += info["size"]
            continue

        cand = extra.get((path.rsplit("/", 1)[-1], info["size"]))
        if cand is not None:
            try:
                if b_kind == hashes.CRC64:
                    got = native.crc64_file(cand)
                    same = got is not None and str(got) == str(info["md5"])
                else:
                    same = hashes.digest(cand, b_kind) == info["md5"]
                if same:
                    rows.append({"action": "link_local", "size": info["size"], "md5": info["md5"],
                                 "path": path, "src_or_url": cand.relative_to(local_dir).as_posix(),
                                 "hash_kind": b_kind})
                    stats.reuse_files += 1
                    stats.reuse_bytes += info["size"]
                    continue
            except OSError:
                pass

        # 目标区已装过：大小对得上就先算就绪，避免把整套客户端重新算成下载量。
        # 内容对不对交给收尾的复核与 repair，这里只按大小判定，和 preflight 口径一致。
        if existing is not None:
            try:
                if (existing / path).stat().st_size == info["size"]:
                    rows.append({"action": "ready", "size": info["size"], "md5": info["md5"],
                                 "path": path, "src_or_url": "", "hash_kind": b_kind})
                    stats.ready_files += 1
                    stats.ready_bytes += info["size"]
                    continue
            except OSError:
                pass

        rel = info.get("url") or ""
        url = rel if rel.startswith("http") else f"{host}/{rel.lstrip('/')}"
        rows.append({"action": "download", "size": info["size"], "md5": info["md5"],
                     "path": path, "src_or_url": url, "hash_kind": b_kind})
        stats.download_files += 1
        stats.download_bytes += info["size"]

    rows.sort(key=lambda r: (r["action"] != "download", -r["size"]))
    return rows, stats


def write_csv(rows: list[dict], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as fh:
        rows = [
            {"action": r["action"], "size": int(r["size"]), "md5": r["md5"],
             "path": safe_rel(r["path"]), "src_or_url": r["src_or_url"],
             "hash_kind": r.get("hash_kind") or hashes.MD5}
            for r in csv.DictReader(fh)
        ]
    return rows


def kind_of_rows(rows: list[dict]) -> str:
    return rows[0]["hash_kind"] if rows else hashes.MD5
