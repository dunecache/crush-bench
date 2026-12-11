//! Rust markdown renderer experiment (Track B).
//!
//! Boundary under measurement: parse (pulldown-cmark) -> wrap/style prose
//! -> highlight fenced code (syntect) -> ANSI emit. This mirrors the Go
//! boundary (goldmark -> glamour wrap/style -> chroma -> ANSI) so the
//! comparison is apples-to-apples at the component level.

use pulldown_cmark::{CodeBlockKind, Event, LinkType, Options, Parser, Tag, TagEnd};
use syntect::easy::HighlightLines;
use syntect::highlighting::{Style, Theme};
use syntect::parsing::SyntaxSet;
use syntect::util::LinesWithEndings;

pub fn segs_to_ansi(segs: &[(Style, &str)], out: &mut String) {
    for (st, text) in segs {
        let fg = st.foreground;
        out.push_str(&format!(
            "\x1b[38;2;{};{};{}m{}\x1b[0m",
            fg.r, fg.g, fg.b, text
        ));
    }
}

fn wrap_text(text: &str, width: usize, out: &mut String) {
    let mut col = 0usize;
    for word in text.split_whitespace() {
        let wl = word.chars().count();
        if col > 0 && col + 1 + wl > width {
            out.push('\n');
            col = 0;
        }
        if col > 0 {
            out.push(' ');
            col += 1;
        }
        out.push_str(word);
        col += wl;
    }
    out.push_str("\n\n");
}

/// Parse-only pass: flatten events to text. Lower bound for any renderer.
pub fn render_parse_only(md: &str) -> String {
    let mut out = String::with_capacity(md.len() * 2);
    for ev in Parser::new(md) {
        match ev {
            Event::Text(t) | Event::Code(t) => out.push_str(&t),
            Event::SoftBreak | Event::HardBreak | Event::End(_) => out.push('\n'),
            _ => {}
        }
    }
    out
}

/// Full from-scratch render: parse + syntect-highlight every fenced line.
pub fn render_fence_full(ss: &SyntaxSet, theme: &Theme, md: &str) -> String {
    let syntax = ss.find_syntax_by_token("go").unwrap();
    let mut hl = HighlightLines::new(syntax, theme);
    let mut out = String::with_capacity(md.len() * 4);
    let mut in_fence = false;
    for line in LinesWithEndings::from(md) {
        if line.starts_with("```") {
            in_fence = !in_fence;
            continue;
        }
        if in_fence {
            let segs: Vec<(Style, &str)> = hl.highlight_line(line, ss).unwrap();
            segs_to_ansi(&segs, &mut out);
        } else {
            out.push_str(line);
        }
    }
    out
}

/// Fair e2e render: pulldown parse -> styled (bold/code) + word-wrapped
/// prose at `width`, fences through syntect with ANSI.
pub fn render_e2e(ss: &SyntaxSet, theme: &Theme, md: &str, width: usize) -> String {
    let mut out = String::with_capacity(md.len() * 3);
    let mut buf = String::new();
    let mut in_fence = false;
    let mut hl: Option<HighlightLines> = None;
    let mut link_dest = String::new();
    let mut list_stack: Vec<Option<u64>> = Vec::new();
    let opts = Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS;
    for ev in Parser::new_ext(md, opts) {
        match ev {
            Event::Start(Tag::CodeBlock(kind)) => {
                if matches!(kind, CodeBlockKind::Fenced(_)) {
                    let syntax = ss.find_syntax_by_token("go").unwrap();
                    hl = Some(HighlightLines::new(syntax, theme));
                    in_fence = true;
                }
            }
            Event::End(TagEnd::CodeBlock) => {
                in_fence = false;
                hl = None;
            }
            Event::Start(Tag::Heading { level, .. }) => {
                buf.push_str("\x1b[1m");
                let lvl = match level {
                    pulldown_cmark::HeadingLevel::H1 => 1,
                    pulldown_cmark::HeadingLevel::H2 => 2,
                    pulldown_cmark::HeadingLevel::H3 => 3,
                    pulldown_cmark::HeadingLevel::H4 => 4,
                    pulldown_cmark::HeadingLevel::H5 => 5,
                    pulldown_cmark::HeadingLevel::H6 => 6,
                };
                if lvl >= 2 {
                    buf.push_str(&"#".repeat(lvl));
                    buf.push(' ');
                }
            }
            Event::End(TagEnd::Heading(_)) => {
                buf.push_str("\x1b[0m");
                if !buf.trim().is_empty() {
                    wrap_text(&buf, width, &mut out);
                    buf.clear();
                }
            }
            Event::Text(t) => {
                if in_fence {
                    if let Some(h) = hl.as_mut() {
                        let segs: Vec<(Style, &str)> = h.highlight_line(&t, ss).unwrap();
                        segs_to_ansi(&segs, &mut out);
                    } else {
                        out.push_str(&t);
                    }
                } else {
                    buf.push_str(&t);
                }
            }
            Event::SoftBreak => {
                if !in_fence {
                    buf.push(' ');
                }
            }
            Event::HardBreak => {
                if !in_fence {
                    buf.push(' ');
                }
            }
            Event::Code(t) => {
                buf.push_str(&format!("\x1b[36m{}\x1b[0m", t));
            }
            Event::Start(Tag::Strong) => buf.push_str("\x1b[1m"),
            Event::End(TagEnd::Strong) => buf.push_str("\x1b[0m"),
            Event::Start(Tag::List(first)) => list_stack.push(first.map(|n| n as u64)),
            Event::End(TagEnd::List(_)) => {
                list_stack.pop();
            }
            Event::Start(Tag::Item) => {
                match list_stack.last_mut() {
                    Some(Some(n)) => {
                        buf.push_str(&format!("{}. ", n));
                        *n += 1;
                    }
                    _ => buf.push_str("- "),
                }
            }
            Event::Start(Tag::Link { dest_url, .. }) => {
                let _ = LinkType::Inline;
                link_dest = dest_url.to_string();
            }
            Event::End(TagEnd::Link) => {
                if !link_dest.is_empty() {
                    buf.push_str(&format!(" {}", link_dest));
                    link_dest.clear();
                }
            }
            Event::End(TagEnd::TableCell) => buf.push(' '),
            Event::End(TagEnd::TableRow) => {
                if !buf.trim().is_empty() {
                    wrap_text(&buf, width, &mut out);
                    buf.clear();
                }
            }
            Event::End(TagEnd::Paragraph) | Event::End(TagEnd::Item) => {
                if !buf.trim().is_empty() {
                    wrap_text(&buf, width, &mut out);
                    buf.clear();
                }
            }
            _ => {}
        }
    }
    if !buf.trim().is_empty() {
        wrap_text(&buf, width, &mut out);
    }
    out
}

/// Incremental fence-highlight growth: one syntect HighlightLines state
/// carried across lines; each line highlighted exactly once.
pub fn fence_growth_incremental(ss: &SyntaxSet, theme: &Theme, fence_md: &str) -> String {
    let syntax = ss.find_syntax_by_token("go").unwrap();
    let mut hl = HighlightLines::new(syntax, theme);
    let mut acc = String::new();
    let mut in_fence = false;
    for line in LinesWithEndings::from(fence_md) {
        if line.starts_with("```") {
            in_fence = !in_fence;
            acc.push_str(line);
            continue;
        }
        if in_fence {
            let segs: Vec<(Style, &str)> = hl.highlight_line(line, ss).unwrap();
            segs_to_ansi(&segs, &mut acc);
        } else {
            acc.push_str(line);
        }
    }
    acc
}

/// Quadratic growth: full re-render after every appended line.
/// The whole growth is one criterion sample via iter_custom.
pub fn fence_growth_full(ss: &SyntaxSet, theme: &Theme, fence_md: &str) -> usize {
    let mut acc = String::new();
    let mut total = 0usize;
    for line in LinesWithEndings::from(fence_md) {
        acc.push_str(line);
        total += render_fence_full(ss, theme, &acc).len();
    }
    total
}

pub fn prose_growth_full(ss: &SyntaxSet, theme: &Theme, prose_md: &str, width: usize) -> usize {
    let mut acc = String::new();
    let mut total = 0usize;
    for para in prose_md.split_inclusive("\n\n") {
        acc.push_str(para);
        total += render_e2e(ss, theme, &acc, width).len();
    }
    total
}
