package bench

// Track A/B shared Go baselines for the markdown component experiment.
// Fixtures are generated deterministically by scripts/gen_fixtures.py
// into ../fixtures and shared byte-for-byte with the Rust side.

import (
	"bytes"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"charm.land/glamour/v2"
	"github.com/alecthomas/chroma/v2/formatters"
	"github.com/alecthomas/chroma/v2/lexers"
	"github.com/alecthomas/chroma/v2/styles"
	"github.com/yuin/goldmark"
	"github.com/yuin/goldmark/ast"
	"github.com/yuin/goldmark/text"
)

func fixture(t testing.TB, name string) string {
	_, file, _, _ := runtime.Caller(0)
	path := filepath.Join(filepath.Dir(file), "..", "fixtures", name)
	data, err := os.ReadFile(path)
	if err != nil {
		t.Fatalf("fixture %s: %v (run scripts/gen_fixtures.py)", name, err)
	}
	return string(data)
}

func newRenderer() *glamour.TermRenderer {
	r, err := glamour.NewTermRenderer(glamour.WithStandardStyle("dark"), glamour.WithWordWrap(120))
	if err != nil {
		panic(err)
	}
	return r
}

func BenchmarkGlamourProse(b *testing.B) {
	r := newRenderer()
	src := fixture(b, "prose.md")
	b.ReportAllocs()
	for b.Loop() {
		out, err := r.Render(src)
		if err != nil {
			b.Fatal(err)
		}
		_ = out
	}
}

func BenchmarkGlamourFenceFull(b *testing.B) {
	r := newRenderer()
	src := fixture(b, "fence.md")
	b.ReportAllocs()
	for b.Loop() {
		out, err := r.Render(src)
		if err != nil {
			b.Fatal(err)
		}
		_ = out
	}
}

func BenchmarkGlamourList2000(b *testing.B) {
	r := newRenderer()
	src := fixture(b, "list.md")
	b.ReportAllocs()
	for b.Loop() {
		out, err := r.Render(src)
		if err != nil {
			b.Fatal(err)
		}
		_ = out
	}
}

func BenchmarkGlamourMixed(b *testing.B) {
	r := newRenderer()
	src := fixture(b, "mixed.md")
	b.ReportAllocs()
	for b.Loop() {
		out, err := r.Render(src)
		if err != nil {
			b.Fatal(err)
		}
		_ = out
	}
}

// Line/paragraph-at-a-time growth with a full glamour render per flush:
// the quadratic streaming shape. Run with -benchtime=1x only.
func BenchmarkGlamourFenceGrowth(b *testing.B) {
	r := newRenderer()
	lines := strings.SplitAfter(fixture(b, "fence.md"), "\n")
	b.ReportAllocs()
	for b.Loop() {
		acc := ""
		for _, ln := range lines {
			acc += ln
			out, err := r.Render(acc)
			if err != nil {
				b.Fatal(err)
			}
			_ = out
		}
	}
}

func BenchmarkGlamourProseGrowth(b *testing.B) {
	r := newRenderer()
	paras := strings.SplitAfter(fixture(b, "prose.md"), "\n\n")
	b.ReportAllocs()
	for b.Loop() {
		acc := ""
		for _, p := range paras {
			acc += p
			out, err := r.Render(acc)
			if err != nil {
				b.Fatal(err)
			}
			_ = out
		}
	}
}

func BenchmarkGoldmarkParseWalkProse(b *testing.B) {
	md := goldmark.New()
	src := fixture(b, "prose.md")
	b.ReportAllocs()
	for b.Loop() {
		doc := md.Parser().Parse(text.NewReader([]byte(src)))
		var sb strings.Builder
		_ = ast.Walk(doc, func(n ast.Node, entering bool) (ast.WalkStatus, error) {
			if entering {
				if t, ok := n.(*ast.Text); ok {
					sb.Write(t.Segment.Value([]byte(src)))
				}
			}
			return ast.WalkContinue, nil
		})
		_ = sb.String()
	}
}

func BenchmarkChromaHighlightFenceOnce(b *testing.B) {
	// Highlight-only boundary: fence interior lines only (matches the
	// Rust fence_parse_highlight scenario; see config/scenario-map.json).
	var interior []string
	inFence := false
	for _, ln := range strings.SplitAfter(fixture(b, "fence.md"), "\n") {
		if strings.HasPrefix(ln, "```") {
			inFence = !inFence
			continue
		}
		if inFence {
			interior = append(interior, ln)
		}
	}
	code := strings.Join(interior, "")
	lexer := lexers.Get("go")
	style := styles.Get("monokai")
	f := formatters.Get("terminal16m")
	b.ReportAllocs()
	for b.Loop() {
		it, _ := lexer.Tokenise(nil, code)
		var buf bytes.Buffer
		_ = f.Format(&buf, style, it)
		_ = buf.String()
	}
}
