package main

// Equivalence harness: render markdown from stdin with stock glamour
// (dark style, fixed wrap width) to stdout. Deliberately the simplest
// possible Go counterpart of the Rust render binary.

import (
	"flag"
	"fmt"
	"io"
	"os"

	"charm.land/glamour/v2"
)

func main() {
	width := flag.Int("width", 80, "wrap width")
	flag.Parse()
	data, err := io.ReadAll(os.Stdin)
	if err != nil { fmt.Fprintln(os.Stderr, err); os.Exit(1) }
	r, err := glamour.NewTermRenderer(glamour.WithStandardStyle("dark"), glamour.WithWordWrap(*width))
	if err != nil { fmt.Fprintln(os.Stderr, err); os.Exit(1) }
	out, err := r.Render(string(data))
	if err != nil { fmt.Fprintln(os.Stderr, err); os.Exit(1) }
	fmt.Print(out)
}
