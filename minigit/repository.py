"""Core storage engine for MiniGit.

MiniGit is a deliberately small, readable re-implementation of the ideas
behind Git's object model.  It is *inspired by* Git but is not byte-for-byte
compatible with it (the tree encoding, for example, is a simple text format).

On-disk layout of a repository::

    <worktree>/
        .minigit/
            HEAD                  -> "ref: refs/heads/main"
            index                 -> JSON staging area {path: blob_hash}
            refs/heads/main       -> hash of the latest commit (or empty)
            objects/ab/cdef...    -> zlib-compressed objects, named by SHA-1

Three object types exist:

* ``blob``   -- the raw bytes of one file.
* ``tree``   -- one directory level: entries pointing at blobs / sub-trees.
* ``commit`` -- a pointer to a root tree, an optional parent commit,
                author/timestamp metadata and a message.

Every object is stored under the SHA-1 of ``"<type> <length>\\0<payload>"``.
Because the name is derived from the content (content addressing), identical
content always maps to the same object and is stored only once.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path

REPO_DIR = ".minigit"
IGNORED_DIRS = {REPO_DIR, ".git", "__pycache__"}


class MiniGitError(Exception):
    """Raised for user-facing errors (bad path, nothing to commit, ...)."""


@dataclass
class Commit:
    hash: str
    tree: str
    parent: str | None
    author: str
    timestamp: int
    message: str


@dataclass
class Status:
    """Three-way comparison: HEAD tree vs index vs working tree."""

    staged: list[str] = field(default_factory=list)      # index != HEAD
    modified: list[str] = field(default_factory=list)    # worktree != index
    deleted: list[str] = field(default_factory=list)     # in index, gone on disk
    untracked: list[str] = field(default_factory=list)   # on disk, not in index

    def is_clean(self) -> bool:
        return not (self.staged or self.modified or self.deleted or self.untracked)


class Repository:
    def __init__(self, worktree: Path):
        self.worktree = Path(worktree).resolve()
        self.gitdir = self.worktree / REPO_DIR
        self.objects_dir = self.gitdir / "objects"
        self.index_path = self.gitdir / "index"
        self.head_path = self.gitdir / "HEAD"
        self.main_ref = self.gitdir / "refs" / "heads" / "main"

    # ------------------------------------------------------------------ init
    @classmethod
    def init(cls, path: str | Path = ".") -> "Repository":
        worktree = Path(path).resolve()
        worktree.mkdir(parents=True, exist_ok=True)
        repo = cls(worktree)
        if repo.gitdir.exists():
            raise MiniGitError(f"already a MiniGit repository: {worktree}")
        repo.objects_dir.mkdir(parents=True)
        repo.main_ref.parent.mkdir(parents=True)
        repo.main_ref.write_text("", encoding="utf-8")
        repo.head_path.write_text("ref: refs/heads/main\n", encoding="utf-8")
        repo._write_index({})
        return repo

    @classmethod
    def discover(cls, start: str | Path = ".") -> "Repository":
        """Walk up from *start* looking for a ``.minigit`` directory."""
        current = Path(start).resolve()
        for candidate in [current, *current.parents]:
            if (candidate / REPO_DIR).is_dir():
                return cls(candidate)
        raise MiniGitError("not a MiniGit repository (run `minigit init` first)")

    # ------------------------------------------------------------ object store
    def _object_path(self, obj_hash: str) -> Path:
        # Fan-out by the first two hex chars, exactly like Git, so no single
        # directory accumulates hundreds of thousands of files.
        return self.objects_dir / obj_hash[:2] / obj_hash[2:]

    def hash_object(self, obj_type: str, payload: bytes, write: bool = True) -> str:
        header = f"{obj_type} {len(payload)}\0".encode()
        obj_hash = hashlib.sha1(header + payload).hexdigest()
        if write:
            path = self._object_path(obj_hash)
            if not path.exists():  # deduplication: same content, same name
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(".tmp")
                tmp.write_bytes(zlib.compress(header + payload))
                tmp.replace(path)  # atomic-ish publish of the object
        return obj_hash

    def read_object(self, obj_hash: str) -> tuple[str, bytes]:
        path = self._object_path(obj_hash)
        if not path.exists():
            raise MiniGitError(f"object not found: {obj_hash}")
        raw = zlib.decompress(path.read_bytes())
        header, _, payload = raw.partition(b"\0")
        obj_type, _, size = header.partition(b" ")
        if int(size) != len(payload):
            raise MiniGitError(f"corrupt object {obj_hash}: size mismatch")
        return obj_type.decode(), payload

    def resolve(self, ref: str) -> str:
        """Resolve ``HEAD``, a full hash, or an unambiguous hash prefix."""
        if ref in ("HEAD", "main"):
            head = self.head_hash()
            if head is None:
                raise MiniGitError("no commits yet")
            return head
        if len(ref) == 40 and self._object_path(ref).exists():
            return ref
        matches = []
        if len(ref) >= 4:
            shard = self.objects_dir / ref[:2]
            if shard.is_dir():
                matches = [
                    ref[:2] + p.name
                    for p in shard.iterdir()
                    if (ref[:2] + p.name).startswith(ref)
                ]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise MiniGitError(f"ambiguous object prefix: {ref}")
        raise MiniGitError(f"unknown revision: {ref}")

    # ------------------------------------------------------------------- HEAD
    def head_hash(self) -> str | None:
        text = self.main_ref.read_text(encoding="utf-8").strip()
        return text or None

    def _set_head(self, commit_hash: str) -> None:
        self.main_ref.write_text(commit_hash + "\n", encoding="utf-8")

    # ------------------------------------------------------------------ index
    def _read_index(self) -> dict[str, str]:
        if not self.index_path.exists():
            return {}
        return json.loads(self.index_path.read_text(encoding="utf-8"))

    def _write_index(self, index: dict[str, str]) -> None:
        self.index_path.write_text(
            json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    # -------------------------------------------------------------------- add
    def _iter_files(self, path: Path):
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file() and not (set(child.parts) & IGNORED_DIRS):
                    yield child
        elif path.is_file():
            yield path

    def add(self, paths: list[str]) -> list[str]:
        """Stage files/directories: hash each file into a blob, record it
        in the index.  Staging a tracked-but-deleted path removes it."""
        index = self._read_index()
        staged: list[str] = []
        for raw in paths:
            target = (self.worktree / raw).resolve() if not Path(raw).is_absolute() \
                else Path(raw).resolve()
            try:
                rel = target.relative_to(self.worktree)
            except ValueError:
                raise MiniGitError(f"path is outside the repository: {raw}")
            if not target.exists():
                rel_str = rel.as_posix()
                if rel_str in index:  # stage a deletion
                    del index[rel_str]
                    staged.append(rel_str)
                    continue
                raise MiniGitError(f"pathspec did not match any files: {raw}")
            for file_path in self._iter_files(target):
                rel_str = file_path.relative_to(self.worktree).as_posix()
                blob_hash = self.hash_object("blob", file_path.read_bytes())
                index[rel_str] = blob_hash
                staged.append(rel_str)
        self._write_index(index)
        return staged

    # ------------------------------------------------------------------- tree
    def _write_tree(self, entries: dict[str, str]) -> str:
        """Build nested tree objects from a flat {path: blob_hash} mapping.

        Recursion mirrors the directory structure: paths are grouped by
        their first component; groups with a remainder become sub-trees.
        """
        lines: list[str] = []
        subdirs: dict[str, dict[str, str]] = {}
        for path, blob_hash in sorted(entries.items()):
            head, sep, rest = path.partition("/")
            if sep:
                subdirs.setdefault(head, {})[rest] = blob_hash
            else:
                lines.append(f"100644 blob {blob_hash}\t{head}")
        for name, sub_entries in sorted(subdirs.items()):
            sub_hash = self._write_tree(sub_entries)
            lines.append(f"040000 tree {sub_hash}\t{name}")
        payload = ("\n".join(sorted(lines)) + ("\n" if lines else "")).encode()
        return self.hash_object("tree", payload)

    def _flatten_tree(self, tree_hash: str, prefix: str = "") -> dict[str, str]:
        """Inverse of _write_tree: {path: blob_hash} for a whole snapshot."""
        obj_type, payload = self.read_object(tree_hash)
        if obj_type != "tree":
            raise MiniGitError(f"object {tree_hash} is a {obj_type}, not a tree")
        result: dict[str, str] = {}
        for line in payload.decode().splitlines():
            meta, _, name = line.partition("\t")
            _mode, entry_type, entry_hash = meta.split(" ")
            path = f"{prefix}{name}"
            if entry_type == "tree":
                result.update(self._flatten_tree(entry_hash, prefix=path + "/"))
            else:
                result[path] = entry_hash
        return result

    def head_tree_entries(self) -> dict[str, str]:
        head = self.head_hash()
        if head is None:
            return {}
        return self._flatten_tree(self.read_commit(head).tree)

    # ----------------------------------------------------------------- commit
    def commit(self, message: str, author: str = "MiniGit User") -> Commit:
        if not message.strip():
            raise MiniGitError("commit message must not be empty")
        index = self._read_index()
        tree_hash = self._write_tree(index)
        parent = self.head_hash()
        if parent is not None and self.read_commit(parent).tree == tree_hash:
            raise MiniGitError("nothing to commit, working tree clean")
        if parent is None and not index:
            raise MiniGitError("nothing to commit (stage files with `add` first)")
        timestamp = int(time.time())
        header_lines = [f"tree {tree_hash}"]
        if parent:
            header_lines.append(f"parent {parent}")
        header_lines.append(f"author {author} {timestamp}")
        payload = ("\n".join(header_lines) + "\n\n" + message.strip() + "\n").encode()
        commit_hash = self.hash_object("commit", payload)
        self._set_head(commit_hash)
        return Commit(commit_hash, tree_hash, parent, author, timestamp, message.strip())

    def read_commit(self, commit_hash: str) -> Commit:
        obj_type, payload = self.read_object(commit_hash)
        if obj_type != "commit":
            raise MiniGitError(f"object {commit_hash} is a {obj_type}, not a commit")
        header, _, message = payload.decode().partition("\n\n")
        fields: dict[str, str] = {}
        for line in header.splitlines():
            key, _, value = line.partition(" ")
            fields[key] = value
        author, _, ts = fields.get("author", "unknown 0").rpartition(" ")
        return Commit(
            hash=commit_hash,
            tree=fields["tree"],
            parent=fields.get("parent"),
            author=author,
            timestamp=int(ts) if ts.isdigit() else 0,
            message=message.strip(),
        )

    def log(self) -> list[Commit]:
        """Walk the parent chain from HEAD, newest first."""
        commits: list[Commit] = []
        current = self.head_hash()
        seen: set[str] = set()  # guard against a corrupt cycle
        while current and current not in seen:
            seen.add(current)
            commit = self.read_commit(current)
            commits.append(commit)
            current = commit.parent
        return commits

    # ----------------------------------------------------------------- status
    def _worktree_files(self) -> dict[str, Path]:
        files: dict[str, Path] = {}
        for path in self.worktree.rglob("*"):
            if path.is_file() and not (set(path.relative_to(self.worktree).parts) & IGNORED_DIRS):
                files[path.relative_to(self.worktree).as_posix()] = path
        return files

    def status(self) -> Status:
        index = self._read_index()
        head_entries = self.head_tree_entries()
        worktree = self._worktree_files()
        status = Status()
        for path in sorted(set(index) | set(head_entries)):
            if index.get(path) != head_entries.get(path):
                status.staged.append(path)
        for path, blob_hash in sorted(index.items()):
            if path not in worktree:
                status.deleted.append(path)
            else:
                current = self.hash_object(
                    "blob", worktree[path].read_bytes(), write=False
                )
                if current != blob_hash:
                    status.modified.append(path)
        status.untracked = sorted(set(worktree) - set(index))
        return status

    # ------------------------------------------------------------------- diff
    def _blob_text(self, blob_hash: str | None) -> list[str]:
        if blob_hash is None:
            return []
        _type, payload = self.read_object(blob_hash)
        return payload.decode(errors="replace").splitlines(keepends=True)

    def _diff_entries(
        self, before: dict[str, str], after: dict[str, str],
        before_label: str, after_label: str,
    ) -> str:
        chunks: list[str] = []
        for path in sorted(set(before) | set(after)):
            if before.get(path) == after.get(path):
                continue
            diff = difflib.unified_diff(
                self._blob_text(before.get(path)),
                self._blob_text(after.get(path)),
                fromfile=f"{before_label}/{path}",
                tofile=f"{after_label}/{path}",
            )
            chunks.extend(diff)
        return "".join(chunks)

    def diff_worktree(self) -> str:
        """Unified diff of the working tree against the last commit (HEAD).

        Untracked files are included as additions so the output answers
        "what would change if I committed everything right now?".
        """
        before = self.head_tree_entries()
        after: dict[str, str] = {}
        for rel, path in self._worktree_files().items():
            after[rel] = self.hash_object("blob", path.read_bytes(), write=True)
        return self._diff_entries(before, after, "HEAD", "worktree")

    def diff_commits(self, rev_a: str, rev_b: str) -> str:
        """Unified diff between two commits (hashes, prefixes or HEAD)."""
        commit_a = self.read_commit(self.resolve(rev_a))
        commit_b = self.read_commit(self.resolve(rev_b))
        return self._diff_entries(
            self._flatten_tree(commit_a.tree),
            self._flatten_tree(commit_b.tree),
            rev_a[:7],
            rev_b[:7],
        )
