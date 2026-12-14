"""Command-line interface: ``python -m minigit <command>``."""

from __future__ import annotations

import argparse
import datetime
import sys

from .repository import MiniGitError, Repository


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="minigit", description="A tiny version-control system built from scratch."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create a new repository")
    p.add_argument("path", nargs="?", default=".")

    p = sub.add_parser("add", help="stage files or directories")
    p.add_argument("paths", nargs="+")

    p = sub.add_parser("commit", help="commit the staged snapshot")
    p.add_argument("-m", "--message", required=True)
    p.add_argument("--author", default="MiniGit User")

    sub.add_parser("log", help="show commit history, newest first")
    sub.add_parser("status", help="show staged / modified / untracked files")

    p = sub.add_parser(
        "diff",
        help="no args: worktree vs HEAD; two args: diff between two commits",
    )
    p.add_argument("revisions", nargs="*", metavar="REV")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "init":
            repo = Repository.init(args.path)
            print(f"Initialized empty MiniGit repository in {repo.gitdir}")
            return 0

        repo = Repository.discover(".")

        if args.command == "add":
            for path in repo.add(args.paths):
                print(f"staged {path}")
        elif args.command == "commit":
            commit = repo.commit(args.message, author=args.author)
            print(f"[{commit.hash[:7]}] {commit.message}")
        elif args.command == "log":
            commits = repo.log()
            if not commits:
                print("no commits yet")
            for commit in commits:
                when = datetime.datetime.fromtimestamp(
                    commit.timestamp, tz=datetime.timezone.utc
                ).strftime("%Y-%m-%d %H:%M UTC")
                print(f"commit {commit.hash}")
                print(f"Author: {commit.author}")
                print(f"Date:   {when}")
                print(f"\n    {commit.message}\n")
        elif args.command == "status":
            status = repo.status()
            if status.is_clean():
                print("nothing to commit, working tree clean")
            for label, paths in [
                ("Changes to be committed:", status.staged),
                ("Changes not staged for commit:", status.modified),
                ("Deleted (not staged):", status.deleted),
                ("Untracked files:", status.untracked),
            ]:
                if paths:
                    print(label)
                    for path in paths:
                        print(f"  {path}")
        elif args.command == "diff":
            if len(args.revisions) == 0:
                output = repo.diff_worktree()
            elif len(args.revisions) == 2:
                output = repo.diff_commits(args.revisions[0], args.revisions[1])
            else:
                raise MiniGitError("diff takes zero or two revisions")
            sys.stdout.write(output if output else "no differences\n")
    except MiniGitError as exc:
        print(f"minigit: error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
