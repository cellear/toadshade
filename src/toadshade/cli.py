"""The `toadshade` command.

    toadshade validate ROOT     check bundles and the tree, report errors + warnings
    toadshade render   ROOT     write {slug}.html previews (and refresh index.json in a tree)
    toadshade index    ROOT     regenerate index.json from the bundles
    toadshade status   ROOT     diff index.json against the bundles; exit 1 on drift
    toadshade new      DIR SLUG scaffold an empty bundle
    toadshade list     ROOT     show the bundle tree

ROOT is a tree root (the folder holding `toadshade.json` and `content/`), a
bare directory of bundles as in 0.1, or one bundle directory.

Standard library only, so the whole thing runs from a checkout with no install.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .render import render_bundle
from .tree import build_index, diff_index, locate, read_index, write_index
from .validate import validate_tree

TEMPLATE_JSON = {
    "toadshade": "0.2",
    "slug": "",
    "type": "page",
    "title": "",
    "alias": "",
    "components": [
        {
            "id": "s1",
            "type": "rich-text",
            "props": {
                "heading": "",
                "body": "",
            },
        }
    ],
}

TEMPLATE_MD = """# {title}

*alias: `{alias}`*

---

## 1. {title}

*id: `s1` · type: `rich-text`*

Write the page's opening copy here.
"""


# --------------------------------------------------------------------------


def cmd_validate(args) -> int:
    result = validate_tree(args.root)
    if not result.reports:
        print(f"no bundles found under {args.root}", file=sys.stderr)
        return 1

    for report in result.reports:
        if report.errors or report.warnings or args.verbose:
            mark = "FAIL" if report.errors else ("warn" if report.warnings else "ok")
            print(f"[{mark}] {report.bundle}")
            for message in report.errors:
                print(f"    error: {message}")
            for message in report.warnings:
                print(f"    warn:  {message}")
            if args.verbose:
                for message in report.skipped:
                    print(f"    skip:  {message}")
    if result.errors or result.warnings:
        layout = f" (layout: {result.layout})" if result.layout else " (no manifest)"
        print(f"[{'FAIL' if result.errors else 'warn'}] tree {result.root}{layout}")
        for message in result.errors:
            print(f"    error: {message}")
        for message in result.warnings:
            print(f"    warn:  {message}")

    sys.stdout.flush()  # keep the summary below the findings when piped
    print(
        f"\n{len(result.reports)} bundle(s): {result.error_count} error(s), "
        f"{result.warning_count} warning(s)",
        file=sys.stderr,
    )
    return 0 if result.ok else 1


def cmd_render(args) -> int:
    tree = locate(args.root)
    bundles = tree.bundles()
    if not bundles:
        print(f"no bundles found under {args.root}", file=sys.stderr)
        return 1
    for bundle in bundles:
        print(render_bundle(bundle.path))
    # In a tree the index is derived, so rendering brings it up to date too
    # (SPEC §7a). A bare directory of bundles gets one only on `toadshade index`.
    if tree.root is not None or tree.index_path.exists():
        print(write_index(args.root))
    return 0


def cmd_index(args) -> int:
    tree = locate(args.root)
    if tree.bundle is not None:
        print(f"{args.root} is a single bundle; an index lists a tree", file=sys.stderr)
        return 1
    if not tree.bundles():
        print(f"no bundles found under {args.root}", file=sys.stderr)
        return 1
    print(write_index(args.root))
    return 0


def cmd_status(args) -> int:
    tree = locate(args.root)
    stored = read_index(args.root)
    if stored is None:
        print(f"no {tree.index_path.name} at {tree.base}; run `toadshade index` to create one",
              file=sys.stderr)
        return 1
    drift = diff_index(stored, build_index(args.root))
    if not drift:
        print(f"index matches the tree: {len(stored.get('bundles') or [])} bundle(s)", file=sys.stderr)
        return 0
    for kind, alias, detail in drift:
        print(f"{kind:<12} {alias:<44} {detail or ''}".rstrip())
    sys.stdout.flush()
    print(f"\n{len(drift)} change(s) since {tree.index_path.name} was written", file=sys.stderr)
    return 1


def cmd_list(args) -> int:
    for bundle in locate(args.root).bundles():
        count = sum(1 for _ in bundle.walk())
        alias = bundle.data.get("alias", "?")
        print(f"{alias:<44} {count:>3} components  {bundle.path}")
    return 0


def cmd_new(args) -> int:
    slug = args.slug
    target = Path(args.parent) / slug
    if target.exists():
        print(f"{target} already exists", file=sys.stderr)
        return 1

    title = args.title or slug.replace("-", " ").title()
    alias = args.alias or f"/{slug}"

    (target / "assets").mkdir(parents=True)

    data = dict(TEMPLATE_JSON, slug=slug, title=title, alias=alias)
    (target / f"{slug}.json").write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (target / f"{slug}.md").write_text(
        TEMPLATE_MD.format(title=title, alias=alias), encoding="utf-8"
    )
    render_bundle(target)
    print(target)
    return 0


# --------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="toadshade",
        description="Toadshade page bundles: one page, one directory.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("validate", help="check bundles for errors and warnings")
    p.add_argument("root", nargs="?", default=".")
    p.add_argument("-v", "--verbose", action="store_true", help="also list clean bundles")
    p.set_defaults(func=cmd_validate)

    p = sub.add_parser("render", help="write {slug}.html previews; in a tree, refresh index.json too")
    p.add_argument("root", nargs="?", default=".")
    p.set_defaults(func=cmd_render)

    p = sub.add_parser("index", help="regenerate index.json from the bundles")
    p.add_argument("root", nargs="?", default=".")
    p.set_defaults(func=cmd_index)

    p = sub.add_parser("status", help="diff index.json against the bundles; exit 1 on drift")
    p.add_argument("root", nargs="?", default=".")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("list", help="show the bundles under a content root")
    p.add_argument("root", nargs="?", default=".")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("new", help="scaffold an empty bundle")
    p.add_argument("parent", help="directory to create the bundle in")
    p.add_argument("slug")
    p.add_argument("--title")
    p.add_argument("--alias")
    p.set_defaults(func=cmd_new)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
