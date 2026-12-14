# MiniGit — Version Control From Scratch

A small but genuinely working version-control system written in pure Python
(standard library only), built to understand how Git works under the hood:
content-addressed objects, a staging area, tree snapshots, and a commit
history linked by parent pointers.

> MiniGit is *inspired by* Git's object model. It is **not** compatible with
> real Git repositories — the tree encoding is a simpler text format and the
> metadata lives in `.minigit/`, not `.git/`.

## Features

| Command | What it does |
|---|---|
| `init [path]` | Create a `.minigit/` repository directory |
| `add <path>...` | Stage files/directories (recursive); staging a deleted tracked file stages its deletion |
| `commit -m "msg" [--author NAME]` | Snapshot the staging area as a new commit |
| `log` | Walk the commit history from `HEAD`, newest first |
| `status` | Staged / modified / deleted / untracked files |
| `diff` | Unified diff of the working tree against the last commit |
| `diff <revA> <revB>` | Unified diff between two commits (full hash, unique prefix, or `HEAD`) |

## Quick start

No dependencies. Python 3.10+.

```bash
git clone https://github.com/ARTEMIST06/mini-git.git
cd mini-git

# Use it on a demo project (PYTHONPATH makes the package importable)
mkdir /tmp/demo && cd /tmp/demo
export PYTHONPATH=/path/to/mini-git

python3 -m minigit init
echo "hello world" > notes.txt
mkdir src && echo 'print("hi")' > src/main.py
python3 -m minigit add notes.txt src
python3 -m minigit status
python3 -m minigit commit -m "initial commit"

echo "hello brave new world" > notes.txt
python3 -m minigit diff
python3 -m minigit add notes.txt
python3 -m minigit commit -m "update greeting"
python3 -m minigit log
```

Verified output of that flow (hashes will differ on your machine because
commit timestamps differ):

```
Initialized empty MiniGit repository in /tmp/demo/.minigit
staged notes.txt
staged src/main.py
Changes to be committed:
  notes.txt
  src/main.py
[24b0ca2] initial commit
--- HEAD/notes.txt
+++ worktree/notes.txt
@@ -1 +1 @@
-hello world
+hello brave new world
[1306516] update greeting
```

From inside this repository you can also run `python3 minigit.py <command>`
(the shim at the repo root) or `python3 -m minigit <command>` directly.

## Architecture

```
minigit/
├── __init__.py      public API: Repository, Commit, Status, MiniGitError
├── __main__.py      `python -m minigit` entry point
├── cli.py           argparse front-end; thin layer over the engine
└── repository.py    the whole storage engine (objects, index, trees, diff)
tests/
└── test_minigit.py  14 unittest tests (init/add/commit/log/status/diff/CLI)
minigit.py           convenience entry-point shim
```

### On-disk layout

```
<worktree>/
└── .minigit/
    ├── HEAD                  "ref: refs/heads/main"
    ├── index                 JSON staging area: {"path": "<blob hash>", ...}
    ├── refs/heads/main       hash of the latest commit (empty before commit 1)
    └── objects/
        ├── 24/b0ca276b...    one zlib-compressed object per file
        └── 13/06516ff2...
```

### The object model (the core idea)

Everything stored is one of three object types. Each object is written as
`"<type> <length>\0<payload>"`, compressed with zlib, and stored under the
**SHA-1 hash of that byte string**, fanned out into a two-character
sub-directory (the same trick Git uses so one directory never holds
hundreds of thousands of files).

- **blob** — the raw bytes of one file. No filename inside; the name lives
  in the tree that points at it. Two files with identical content hash to
  the same blob and are stored **once** (deduplication falls out of
  content addressing for free).
- **tree** — one directory level. Payload lines look like
  `100644 blob <hash>\t<name>` or `040000 tree <hash>\t<dirname>`.
  A commit's root tree plus its nested sub-trees describe a full snapshot
  of the project at that moment.
- **commit** — a small text header (`tree`, optional `parent`, `author`
  with a Unix timestamp), a blank line, then the message. The parent
  pointer is what turns isolated snapshots into a *history*: `log` simply
  follows parent links from `HEAD` until a commit has no parent.

### How each command works

- **`add`** reads each file, hashes it into a blob object, and records
  `path -> blob hash` in the JSON index. Directories are walked
  recursively, skipping `.minigit/`, `.git/` and `__pycache__/`. Adding a
  tracked path that no longer exists removes it from the index, which is
  how deletions get staged.
- **`commit`** converts the flat index (`{"src/main.py": hash, ...}`) into
  nested tree objects by recursively grouping paths on their first path
  component, then writes a commit object pointing at the root tree and at
  the previous `HEAD` as its parent, and finally moves
  `refs/heads/main` to the new commit. If the new tree hash equals the
  parent commit's tree hash, nothing changed and the commit is refused —
  comparing one hash replaces comparing every file.
- **`status`** is a three-way comparison: index vs `HEAD` tree gives
  *staged* changes; working-tree file hashes vs index gives *modified* and
  *deleted*; files on disk that are in neither give *untracked*. Note the
  working tree is compared by re-hashing file contents, not by timestamps,
  so touching a file without changing it does not dirty the status.
- **`diff`** flattens two snapshots to `{path: blob hash}` maps (or hashes
  the current working tree), skips paths whose hashes match, and feeds the
  remaining file contents to `difflib.unified_diff`. Hash comparison first
  means unchanged files cost nothing.
- **Revision resolution** accepts `HEAD`, a full 40-char hash, or any
  unambiguous hash prefix of 4+ characters.

### Design decisions worth explaining

- **Content addressing over filenames:** identity = hash of content. This
  gives deduplication, integrity checking (re-hash and compare), and cheap
  equality tests everywhere.
- **Snapshots, not deltas:** each commit points at a complete tree. Storage
  stays small because unchanged files/sub-trees are shared objects, not
  copies — only changed paths produce new blobs and new trees on the path
  from the root to the changed file.
- **JSON index instead of Git's binary index:** less efficient, but you can
  open `.minigit/index` and *see* the staging area, which is the point of
  this project.
- **Atomic object writes:** objects are written to a `.tmp` file and then
  renamed into place, so a crash mid-write cannot leave a half-written
  object under a valid-looking hash name.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

14 tests, all passing, covering: repository layout on `init`, re-init
rejection, exact SHA-1 header hashing, deduplication of identical content,
recursive directory staging, commit parent chains and `log` order, nested
tree round-trips, nothing-to-commit detection, hash-prefix resolution, all
four `status` categories, staging a deletion, worktree-vs-HEAD diff,
commit-vs-commit diff, and an end-to-end run through the real CLI in a
subprocess.

## Honest limitations

- **Single branch** (`main`). No branching, merging, checkout, stash,
  remotes, clone/push/pull, or packfiles.
- **Not Git-compatible** — real `git` cannot read `.minigit/` and vice versa.
- File modes are fixed (`100644`); the executable bit is not preserved.
  Empty directories are not tracked (same behaviour as Git). Symlinks are
  followed and stored as the target file's content.
- `diff` decodes blobs as text with `errors="replace"`, so diffing binary
  files produces noisy output rather than Git's "Binary files differ".
- SHA-1 is used because Git historically used it and it keeps the format
  recognisable; it is not collision-resistant against a motivated attacker
  and would be the wrong choice for a security-sensitive new design.
- No `.minigitignore` support yet; the ignore list is hard-coded.
- The whole working tree is re-hashed on `status`/`diff` (no stat cache),
  which is fine for small projects and slow for huge ones.

## Possible extensions

Branching (a branch is just another ref file + a `HEAD` switch), `checkout`
(materialise a tree into the working directory), a `.minigitignore` parser,
and rename detection in `status`/`diff` via identical blob hashes.

## Explaining this project in a viva

1. *"Where is a file's content stored?"* — As a blob object named by the
   SHA-1 of `blob <len>\0<content>`, zlib-compressed under
   `.minigit/objects/xx/...`. The filename is stored in the tree, not the blob.
2. *"How does a commit know the previous state?"* — The commit object
   contains the hash of its root tree (full snapshot) and the hash of its
   parent commit. History is a linked list of commits; each snapshot shares
   unchanged objects with its parent.
3. *"What is the staging area?"* — A JSON map from path to blob hash. `add`
   updates it; `commit` turns exactly that map into trees, so you can stage
   part of your changes and commit only those.
4. *"How does status know a file changed?"* — It re-hashes the file and
   compares hashes (index vs HEAD = staged, worktree vs index = modified).
   Content comparison, not timestamps.
5. *"Why hash at all?"* — Deduplication, integrity, and O(1) "did this
   change?" checks at every level: file, directory tree, whole snapshot.
