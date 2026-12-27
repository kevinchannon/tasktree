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
]


def create_files(base: Path) -> None:
    """Create the files that the cases look for."""
    for name in FILES:
        path = base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(name)
