"""What each kind of glob pattern finds, as a table any file lookup can be run against."""

from pathlib import Path

FILES = [
    "a.js",
    "b.js",
    ".hidden.js",
    "x[1].js",
    "foo/top.bar",
    "foo/.hidden/h.bar",
    "foo/one/mid.bar",
    "foo/one/two/deep.bar",
    "foo/one/two/other.txt",
    "my dir/s p.js",
]

# (pattern, the files it finds)
CASES = [
    ("a.js", ["a.js"]),
    ("./a.js", ["a.js"]),
    ("absent.js", []),
    ("foo", []),
    ("?.js", ["a.js", "b.js"]),
    ("*.js", [".hidden.js", "a.js", "b.js", "x[1].js"]),
    ("*.JS", []),
    ("*", [".hidden.js", "a.js", "b.js", "x[1].js"]),
    ("[ab].js", ["a.js", "b.js"]),
    ("[!a].js", ["b.js"]),
    ("x[[]1].js", ["x[1].js"]),
    ("a**.js", ["a.js"]),
    ("my dir/*.js", ["my dir/s p.js"]),
    ("foo/*.bar", ["foo/top.bar"]),
    ("foo/*/*.bar", ["foo/.hidden/h.bar", "foo/one/mid.bar"]),
    ("*/one/*.bar", ["foo/one/mid.bar"]),
    (
        "foo/**/*.bar",
        [
            "foo/.hidden/h.bar",
            "foo/one/mid.bar",
            "foo/one/two/deep.bar",
            "foo/top.bar",
        ],
    ),
    ("**/two/*", ["foo/one/two/deep.bar", "foo/one/two/other.txt"]),
    ("**/d*.bar", ["foo/one/two/deep.bar"]),
    (
        "foo/one/**",
        ["foo/one/mid.bar", "foo/one/two/deep.bar", "foo/one/two/other.txt"],
    ),
    ("absent/**/*.bar", []),
    ("foo/one/../*.bar", ["foo/one/../top.bar"]),
    ("foo/*/../*.bar", ["foo/top.bar"]),
]

# As CASES, for the tree that create_links makes. Only "**" stops at a link to a
# directory: every other part of a pattern passes through it.
LINK_CASES = [
    ("packages/one/**/*.ts", ["packages/one/src/deep/a.ts"]),
    ("packages/*/src/**/*.ts", ["packages/one/src/deep/a.ts"]),
    ("packages/**/one/src/*/*.ts", ["packages/one/src/deep/a.ts"]),
    ("packages/**/*.ts", []),
    ("packages/**", []),
    ("*.c", ["a.c", "linked.c"]),
    ("**/*.c", ["a.c", "linked.c"]),
    ("linked.c", ["linked.c"]),
    ("dangling.c", []),
    ("loop/*/*.c", ["loop/loop/a.c", "loop/loop/linked.c"]),
]

# Legal everywhere but Windows, and easily mangled by reading a list of files as
# lines of text. The Finder really does make files called "Icon\r".
ODD_NAMES = ["Icon\r", "\n", "odd/\nstart.txt", "odd/a\nb.txt", "odd/\u00e9 \\t.txt"]
ODD_NAME_CASES = [
    ("**", sorted(ODD_NAMES)),
    ("odd/*.txt", ["odd/\nstart.txt", "odd/a\nb.txt", "odd/\u00e9 \\t.txt"]),
    ("odd/a?b.txt", ["odd/a\nb.txt"]),
    ("odd/a\nb.txt", ["odd/a\nb.txt"]),
    ("Icon?", ["Icon\r"]),
]


def create_oddly_named_files(base: Path) -> None:
    """Create the files that ODD_NAME_CASES looks for."""
    create_files(base, ODD_NAMES)


def create_files(base: Path, names: list[str] = FILES) -> None:
    """Create the files that CASES looks for, or others."""
    for name in names:
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)


def create_links(base: Path) -> None:
    """Create the files and links that LINK_CASES looks for."""
    deep = base / "real" / "src" / "deep"
    deep.mkdir(parents=True)
    (deep / "a.ts").write_text("a")
    (base / "packages").mkdir()
    (base / "packages" / "one").symlink_to(base / "real", target_is_directory=True)
    (base / "a.c").write_text("a")
    (base / "linked.c").symlink_to(base / "a.c")
    (base / "dangling.c").symlink_to(base / "absent")
    (base / "self.c").symlink_to(base / "self.c")
    (base / "loop").symlink_to(base, target_is_directory=True)
