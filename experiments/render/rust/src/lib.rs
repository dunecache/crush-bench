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

fn visible_len(s: &str) -> usize {
    let mut n = 0usize;
    let mut chars = s.chars();
    while let Some(c) = chars.next() {
        if c == '\x1b' {
            match chars.next() {
                Some('[') => {
                    for c2 in chars.by_ref() {
                        if c2.is_ascii_alphabetic() { break; }
                    }
                }
                Some(']') => {
                    for c2 in chars.by_ref() {
                        if c2 == '\x07' { break; }
                    }
                }
                _ => {}
            }
            continue;
        }
        n += 1;
    }
    n
}

fn wrap_text(text: &str, width: usize, out: &mut String) {
    let mut col = 0usize;
    for word in text.split_whitespace() {
        let wl = visible_len(word);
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
fn syntax_for<'a>(ss: &'a SyntaxSet, info: &str) -> &'a syntect::parsing::SyntaxReference {
    let token = info.split_whitespace().next().unwrap_or("go");
    ss.find_syntax_by_token(token)
        .or_else(|| ss.find_syntax_by_token("go"))
        .unwrap_or_else(|| ss.find_syntax_plain_text())
}

pub fn render_fence_full(ss: &SyntaxSet, theme: &Theme, md: &str) -> String {
    let mut hl = HighlightLines::new(syntax_for(ss, "go"), theme);
    let mut out = String::with_capacity(md.len() * 4);
    let mut in_fence = false;
    for line in LinesWithEndings::from(md) {
        if line.starts_with("```") {
            if !in_fence {
                hl = HighlightLines::new(syntax_for(ss, line.trim_start_matches('`')), theme);
            }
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
    let mut link_text = String::new();
    let mut link_depth = 0usize;
    let mut image_dest = String::new();
    let mut image_alt = String::new();
    let mut in_image = false;
    let mut list_stack: Vec<Option<u64>> = Vec::new();
    let mut pending_marker: Vec<Option<String>> = Vec::new();
    let opts = Options::ENABLE_TABLES | Options::ENABLE_STRIKETHROUGH | Options::ENABLE_TASKLISTS;
    for ev in Parser::new_ext(md, opts) {
        match ev {
            Event::Start(Tag::CodeBlock(kind)) => {
                if let CodeBlockKind::Fenced(info) = kind {
                    hl = Some(HighlightLines::new(syntax_for(ss, &info), theme));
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
                } else if in_image {
                    image_alt.push_str(&t);
                } else {
                    if let Some(Some(m)) = pending_marker.last_mut() {
                        let m = m.clone();
                        buf.push_str(&m);
                        *pending_marker.last_mut().unwrap() = None;
                    }
                    if link_depth > 0 {
                        link_text.push_str(&t);
                    }
                    let mut text = t.replace(" www.", " http://www.");
                    if text.starts_with("www.") {
                        text = format!("http://{}", text);
                    }
                    buf.push_str(&text);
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
                if let Some(Some(m)) = pending_marker.last() {
                    let m = m.clone();
                    buf.push_str(&m);
                    *pending_marker.last_mut().unwrap() = None;
                }
                buf.push_str(&format!("\x1b[36m{}\x1b[0m", t));
            }
            Event::Start(Tag::Strong) => buf.push_str("\x1b[1m"),
            Event::End(TagEnd::Strong) => buf.push_str("\x1b[0m"),
            Event::Start(Tag::List(first)) => list_stack.push(first.map(|n| n as u64)),
            Event::End(TagEnd::List(_)) => {
                list_stack.pop();
            }
            Event::Start(Tag::Item) => {
                if !buf.trim().is_empty()
                    && buf.chars().any(|c| !c.is_whitespace())
                    && list_stack.len() > 1
                {
                    wrap_text(&buf, width, &mut out);
                    buf.clear();
                }
                let prefix = match list_stack.last_mut() {
                    Some(Some(n)) => {
                        let p = format!("{}. ", n);
                        *n += 1;
                        p
                    }
                    _ => "- ".to_string(),
                };
                pending_marker.push(Some(prefix));
            }
            Event::End(TagEnd::Item) => {
                pending_marker.pop();
                if !buf.trim().is_empty() {
                    wrap_text(&buf, width, &mut out);
                    buf.clear();
                }
            }
            Event::Start(Tag::Link { dest_url, .. }) => {
                let _ = LinkType::Inline;
                link_dest = dest_url.to_string();
                link_text.clear();
                link_depth += 1;
            }
            Event::End(TagEnd::Link) => {
                link_depth = link_depth.saturating_sub(1);
                if !link_dest.is_empty() && link_dest.trim() != link_text.trim() {
                    buf.push_str(&format!(" {}", link_dest));
                }
                link_dest.clear();
                link_text.clear();
            }
            Event::TaskListMarker(checked) => {
                if let Some(top) = pending_marker.last_mut() {
                    *top = None;
                }
                buf.push_str(if checked { "[✓] " } else { "[ ] " });
            }
            Event::Start(Tag::Image { dest_url, .. }) => {
                image_dest = dest_url.to_string();
                image_alt.clear();
                in_image = true;
            }
            Event::End(TagEnd::Image) => {
                in_image = false;
                if let Some(Some(m)) = pending_marker.last() {
                    let m = m.clone();
                    buf.push_str(&m);
                    *pending_marker.last_mut().unwrap() = None;
                }
                buf.push_str(&format!("Image: {} → {}", image_alt.trim(), image_dest));
                image_dest.clear();
                image_alt.clear();
            }
            Event::Html(h) | Event::InlineHtml(h) => {
                // Strip tags, keep text (glamour sanitizes HTML similarly via bluemonday).
                let mut cur = String::new();
                let mut in_tag = false;
                for ch in h.chars() {
                    match ch {
                        '<' => in_tag = true,
                        '>' => in_tag = false,
                        _ => if !in_tag { cur.push(ch); }
                    }
                }
                if in_fence {
                    out.push_str(&cur);
                } else {
                    buf.push_str(&cur);
                }
            }
            Event::End(TagEnd::TableHead) => {
                if !buf.trim().is_empty() {
                    wrap_text(&buf, width, &mut out);
                    buf.clear();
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
