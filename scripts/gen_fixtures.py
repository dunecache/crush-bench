#!/usr/bin/env python3
"""Deterministic fixture generation for markdown workloads.

Every fixture is a pure function of its name: same bytes on every machine,
every run. No randomness without a fixed seed.
"""
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "experiments", "render", "fixtures")


def prose(target_bytes=144 * 1024):
    parts = []
    size = 0
    i = 0
    while size < target_bytes:
        p = (f"Paragraph {i} explains another step of the plan in some detail, "
             f"with enough words to wrap across a couple of lines in the chat view.\n\n")
        parts.append(p)
        size += len(p)
        i += 1
    return "".join(parts)


def fence(lines=600):
    out = ["Here is the code:\n\n```go\n"]
    for i in range(lines):
        out.append(
            f'func f{i}() {{ x := compute({i}, "some string value here"); '
            f"return x*2 + helper(x) }}\n")
    out.append("```\n")
    return "".join(out)


def list_fixture(items=2000):
    return "".join(
        f"- item {i} with some **bold** text and `code` inline here\n"
        for i in range(items))


def mixed():
    return """# Investigation notes

We traced the slowdown to rendering. The short version:

- parsing dominates on prose
- highlighting dominates inside fences
- **allocation churn** is the multiplier everywhere

## Reproducer

```go
func render(doc string) (string, error) {
	defer guard() // multi-line constructs must keep lexer state
	return glamour.Render(doc)
}
```

## Measurements so far

| Workload | Go (glamour) | Rust (pulldown) |
|---|---|---|
| Prose 144 KB | slow | fast |
| Fence growth | quadratic | incremental |

> Streaming re-renders the accumulated document on every flush unless
> a safe prefix boundary exists.

1. First measure.
2. Then profile.
3. Then optimize — in that order.
"""


def small():
    return """# Title

One paragraph with **bold**, *italic*, `code`, and a [link](https://example.com).

```rust
fn main() { println!("hi"); }
```
"""


def extensions():
    return """# Extensions

- [ ] unchecked task
- [x] checked task
- parent item
  - nested child one
  - nested child two

Some **bold**, ~~struck~~ text, a bare www.example.com link, and
<https://example.com/autolink> inline. Plus <b>inline html</b> here.

![alt text](https://example.com/img.png)

<div class="x">raw html block text</div>

| A | B |
|---|---|
| 1 | 2 |
| 3 | 4 |
| 5 | 6 |

Unicode: cafe\u0301 \u2014 na\u00efve \u2026 emoji \U0001f980\U0001f525 CJK \u4e2d\u6587\u30c6\u30b9\u30c8 and averylongtokenwithoutanyspaces____________________end.
"""


FIXTURES = {
    "prose": prose,
    "fence": fence,
    "list": list_fixture,
    "mixed": mixed,
    "small": small,
    "extensions": extensions,
}


def generate(out_dir=OUT_DIR):
    """Write fixtures only when missing or byte-identical. Drift vs a
    committed fixture is an error, never a silent overwrite (reviewer m3)."""
    os.makedirs(out_dir, exist_ok=True)
    written = {}
    for name, fn in FIXTURES.items():
        path = os.path.join(out_dir, f"{name}.md")
        data = fn().encode()
        if os.path.exists(path):
            with open(path, "rb") as f:
                if f.read() != data:
                    raise ValueError(
                        f"fixture {name}.md differs from committed bytes; "
                        "refusing to overwrite (update generator + fixture together)")
        else:
            with open(path, "wb") as f:
                f.write(data)
        written[name] = {"path": path, "bytes": len(data)}
    return written


if __name__ == "__main__":
    for name, info in generate().items():
        print(f"{name}: {info['bytes']} B -> {info['path']}")
