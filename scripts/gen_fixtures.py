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


FIXTURES = {
    "prose": prose,
    "fence": fence,
    "list": list_fixture,
    "mixed": mixed,
    "small": small,
}


def generate(out_dir=OUT_DIR):
    os.makedirs(out_dir, exist_ok=True)
    written = {}
    for name, fn in FIXTURES.items():
        path = os.path.join(out_dir, f"{name}.md")
        data = fn().encode()
        with open(path, "wb") as f:
            f.write(data)
        written[name] = {"path": path, "bytes": len(data)}
    return written


if __name__ == "__main__":
    for name, info in generate().items():
        print(f"{name}: {info['bytes']} B -> {info['path']}")
