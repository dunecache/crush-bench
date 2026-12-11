# Investigation notes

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
