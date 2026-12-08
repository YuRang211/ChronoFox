//! 메모 Markdown 원문을 Rich Edit가 읽는 RTF로 바꾼다.
//!
//! 기준은 기존 Qt 메모의 보기 화면이다(`memo_window.py` `preview_markdown()` +
//! `QTextBrowser.setMarkdown`). 측정값은 `out/probe-memo-markdown-*-20261118.json`:
//! 본문 9pt, 제목 굵게(Windows 화면 실측 크기), 목록 단계당 22px, 인용 40px,
//! 표 1px 테두리·4px 여백, 빈 줄은 한 줄 공백, 코드는 Courier New(Qt `monospace`의 Windows 해석)다.
//! 원문의 줄바꿈은 그대로 보이고(Qt 쪽은 줄 끝에 강제 줄바꿈을 붙인다) 저장 원문은 바뀌지 않는다.

use std::{collections::HashMap, fmt::Write};

use crate::images::LoadedImage;

/// 1 논리 픽셀을 RTF twip으로. RTF twip과 Qt 논리 픽셀 모두 배율을 따라 커지므로 고정 비율이다.
pub const TWIPS_PER_PX: i32 = 15;

pub struct Style {
    pub ink: u32,
    pub accent: u32,
    pub rule: u32,
    pub body_half_points: i32,
    pub tab_twips: i32,
    /// 이미지·표가 쓸 수 있는 폭(논리 px). Qt 메모는 보기 폭에서 28px를 뺀다.
    pub available_px: i32,
    pub image_placeholder: String,
}

const LIST_INDENT_PX: i32 = 22;
const QUOTE_INDENT_PX: i32 = 40;
const MARKER_GAP_PX: i32 = 5;
/// 제목 단계별 글자 크기(본문 대비). Qt 문서는 FontSizeAdjustment로 2/1.5/1.2/1/0.8/0.7배를 보고하지만
/// Windows에서 실제로 그려지는 대문자 높이는 H1 17px, H2 15px, H3~H6 10px였다(2026-11-18 캡처 실측).
/// 보이는 모습을 맞추려고 실측값을 쓴다.
const HEADING_SCALE: [f32; 6] = [2.0, 1.72, 1.1, 1.1, 1.1, 1.1];
/// Windows의 Qt 메모 보기 줄 높이(QT_QPA_PLATFORM=windows 측정): 문단 16px, 목록 항목 17px,
/// 표 행 23px, 제목 29/25/16/16/16/16px. Rich Edit 기본 줄 높이(본문 14px)는 글꼴 줄 간격을
/// 넣지 않아 더 촘촘하므로 "최소 높이"로 맞춘다. 그림 줄은 자기 높이를 쓴다.
const LINE_TWIPS: i32 = 16 * TWIPS_PER_PX;
const LIST_LINE_TWIPS: i32 = 17 * TWIPS_PER_PX;
const TABLE_ROW_TWIPS: i32 = 23 * TWIPS_PER_PX;
const HEADING_LINE_PX: [i32; 6] = [29, 25, 16, 16, 16, 16];
/// Qt 기본 Markdown의 코드 글꼴 `monospace`는 Windows에서 Courier New로 풀린다.
const CODE_FONT: &str = "Courier New";

fn rgb(color: u32) -> (u32, u32, u32) {
    (color & 255, (color >> 8) & 255, (color >> 16) & 255)
}

pub fn literal(out: &mut String, text: &str) {
    for ch in text.encode_utf16() {
        match ch {
            92 | 123 | 125 => {
                out.push('\\');
                out.push(char::from_u32(ch.into()).unwrap());
            }
            9 => out.push_str("\\tab "),
            32..=126 => out.push(char::from_u32(ch.into()).unwrap()),
            _ => {
                let _ = write!(out, "\\u{}?", ch as i16);
            }
        }
    }
}

struct Ctx<'a> {
    style: &'a Style,
    images: &'a dyn Fn(&str) -> Option<LoadedImage>,
}

fn is_punct(ch: char) -> bool {
    ch.is_ascii_punctuation()
}

fn find_closing_backticks(chars: &[char], from: usize, run: usize) -> Option<usize> {
    let mut index = from;
    while index < chars.len() {
        if chars[index] == '`' {
            let start = index;
            while index < chars.len() && chars[index] == '`' {
                index += 1;
            }
            if index - start == run {
                return Some(start);
            }
        } else {
            index += 1;
        }
    }
    None
}

/// `[` 위치에서 균형 잡힌 `]`를 찾는다.
fn find_bracket_end(chars: &[char], open: usize) -> Option<usize> {
    let mut depth = 0;
    let mut index = open;
    while index < chars.len() {
        match chars[index] {
            '\\' => index += 1,
            '[' => depth += 1,
            ']' => {
                depth -= 1;
                if depth == 0 {
                    return Some(index);
                }
            }
            _ => {}
        }
        index += 1;
    }
    None
}

/// `(` 위치의 링크 대상을 읽어 (대상, 끝 다음 위치)를 돌려준다. `<...>` 형식과 제목 인용은 허용한다.
fn parse_destination(chars: &[char], open: usize) -> Option<(String, usize)> {
    if chars.get(open) != Some(&'(') {
        return None;
    }
    let mut index = open + 1;
    while chars.get(index).is_some_and(|c| *c == ' ') {
        index += 1;
    }
    let mut target = String::new();
    if chars.get(index) == Some(&'<') {
        index += 1;
        while let Some(&ch) = chars.get(index) {
            if ch == '>' {
                break;
            }
            target.push(ch);
            index += 1;
        }
        chars.get(index)?;
        index += 1;
    } else {
        let mut depth = 0;
        while let Some(&ch) = chars.get(index) {
            if ch == ' ' || (ch == ')' && depth == 0) {
                break;
            }
            if ch == '(' {
                depth += 1;
            } else if ch == ')' {
                depth -= 1;
            }
            target.push(ch);
            index += 1;
        }
    }
    // 선택적 제목 "..." 또는 '...'
    while chars.get(index).is_some_and(|c| *c == ' ') {
        index += 1;
    }
    if let Some(&quote) = chars.get(index).filter(|c| **c == '"' || **c == '\'') {
        index += 1;
        while chars.get(index).is_some_and(|c| *c != quote) {
            index += 1;
        }
        index += 1;
        while chars.get(index).is_some_and(|c| *c == ' ') {
            index += 1;
        }
    }
    (chars.get(index) == Some(&')')).then_some((target, index + 1))
}

fn url_end(chars: &[char], start: usize) -> usize {
    let mut end = start;
    while end < chars.len() && !chars[end].is_whitespace() && chars[end] != '<' {
        end += 1;
    }
    // GitHub 자동 링크처럼 끝의 문장부호와 짝 없는 닫는 괄호는 링크에서 뺀다.
    while let Some(&last) = chars[start..end].last() {
        let opens = chars[start..end].iter().filter(|c| **c == '(').count();
        let closes = chars[start..end].iter().filter(|c| **c == ')').count();
        if ".,:;!?\"'*_~".contains(last) || (last == ')' && closes > opens) {
            end -= 1;
        } else {
            break;
        }
    }
    end
}

fn starts_bare_url(chars: &[char], index: usize) -> bool {
    if index > 0 && (chars[index - 1].is_alphanumeric() || chars[index - 1] == '/') {
        return false;
    }
    let rest: String = chars[index..chars.len().min(index + 8)].iter().collect();
    let lower = rest.to_ascii_lowercase();
    (lower.starts_with("http://") || lower.starts_with("https://") || lower.starts_with("www."))
        && url_end(chars, index) > index + 4
}

/// 강조 구분자 짝을 찾는다. 못 찾으면 None이고 구분자는 글자 그대로 둔다.
fn find_emphasis_close(chars: &[char], from: usize, mark: char, run: usize) -> Option<usize> {
    let mut index = from;
    while index < chars.len() {
        let ch = chars[index];
        if ch == '\\' {
            index += 2;
            continue;
        }
        if ch == '`' {
            let start = index;
            while index < chars.len() && chars[index] == '`' {
                index += 1;
            }
            if let Some(close) = find_closing_backticks(chars, index, index - start) {
                index = close + (index - start);
            }
            continue;
        }
        if ch == mark {
            let start = index;
            while index < chars.len() && chars[index] == mark {
                index += 1;
            }
            let length = index - start;
            let before_ok = start > from && !chars[start - 1].is_whitespace();
            let after_alnum = chars.get(index).is_some_and(|c| c.is_alphanumeric());
            if length >= run && before_ok && !(mark == '_' && after_alnum) {
                return Some(start);
            }
            continue;
        }
        index += 1;
    }
    None
}

type BracketPairs = HashMap<usize, Option<usize>>;

/// 모든 `[`의 짝을 한 번에 구한다. 이스케이프된 `[`는 표에 넣지 않는다.
fn bracket_pairs(chars: &[char]) -> BracketPairs {
    let mut pairs = HashMap::new();
    let mut open = Vec::new();
    let mut index = 0;
    while index < chars.len() {
        match chars[index] {
            '\\' => index += 1,
            '[' => {
                pairs.insert(index, None);
                open.push(index);
            }
            ']' => {
                if let Some(start) = open.pop() {
                    pairs.insert(start, Some(index));
                }
            }
            _ => {}
        }
        index += 1;
    }
    pairs
}

fn next_char(cache: &mut Option<Option<usize>>, chars: &[char], target: char, from: usize) -> Option<usize> {
    match *cache {
        Some(None) => None,
        Some(Some(found)) if found >= from => Some(found),
        _ => {
            let found = chars[from..].iter().position(|c| *c == target).map(|offset| from + offset);
            *cache = Some(found);
            found
        }
    }
}

/// 한 구간을 왼쪽에서 오른쪽으로 읽는 동안 닫는 기호 탐색 결과를 재사용한다.
/// 닫히지 않은 기호가 아주 많은 문서에서도 글자마다 나머지를 다시 훑지 않기 위함이다.
struct InlineScan {
    brackets: Option<BracketPairs>,
    open_angle: Option<Option<usize>>,
    close_angle: Option<Option<usize>>,
    unclosed_code_runs: Vec<usize>,
    unclosed_emphasis: Vec<(char, usize)>,
    // 이스케이프와 코드 구간은 시작 위치에 따라 건너뛰는 범위가 달라 실패 결과를 재사용할 수 없다.
    emphasis_reusable: bool,
}

impl InlineScan {
    fn new(chars: &[char]) -> Self {
        Self {
            brackets: None,
            open_angle: None,
            close_angle: None,
            unclosed_code_runs: Vec::new(),
            unclosed_emphasis: Vec::new(),
            emphasis_reusable: !chars.iter().any(|c| *c == '`' || *c == '\\'),
        }
    }

    fn bracket_end(&mut self, chars: &[char], open: usize) -> Option<usize> {
        let pairs = self.brackets.get_or_insert_with(|| bracket_pairs(chars));
        match pairs.get(&open) {
            Some(close) => *close,
            None => find_bracket_end(chars, open),
        }
    }

    fn closing_backticks(&mut self, chars: &[char], from: usize, run: usize) -> Option<usize> {
        if self.unclosed_code_runs.contains(&run) {
            return None;
        }
        let found = find_closing_backticks(chars, from, run);
        if found.is_none() {
            self.unclosed_code_runs.push(run);
        }
        found
    }

    fn emphasis_close(&mut self, chars: &[char], from: usize, mark: char, run: usize) -> Option<usize> {
        if self.emphasis_reusable && self.unclosed_emphasis.contains(&(mark, run)) {
            return None;
        }
        let found = find_emphasis_close(chars, from, mark, run);
        if found.is_none() && self.emphasis_reusable {
            self.unclosed_emphasis.push((mark, run));
        }
        found
    }

    /// 다른 `<`를 사이에 두지 않은 가장 가까운 `>`를 찾는다.
    fn autolink_end(&mut self, chars: &[char], open: usize) -> Option<usize> {
        let close = next_char(&mut self.close_angle, chars, '>', open + 1)?;
        match next_char(&mut self.open_angle, chars, '<', open + 1) {
            Some(nested) if nested < close => None,
            _ => Some(close),
        }
    }
}

fn inline(out: &mut String, text: &str, ctx: &Ctx) {
    let chars: Vec<char> = text.chars().collect();
    inline_chars(out, &chars, ctx);
}

fn push_char(out: &mut String, ch: char) {
    let mut buffer = [0u8; 4];
    literal(out, ch.encode_utf8(&mut buffer));
}

fn inline_chars(out: &mut String, chars: &[char], ctx: &Ctx) {
    let mut scan = InlineScan::new(chars);
    let mut index = 0;
    while index < chars.len() {
        let ch = chars[index];
        if ch == '\\' && chars.get(index + 1).is_some_and(|c| is_punct(*c)) {
            push_char(out, chars[index + 1]);
            index += 2;
            continue;
        }
        if ch == '`' {
            let start = index;
            while index < chars.len() && chars[index] == '`' {
                index += 1;
            }
            let run = index - start;
            if let Some(close) = scan.closing_backticks(chars, index, run) {
                let mut code: String = chars[index..close].iter().collect();
                if code.len() > 2 && code.starts_with(' ') && code.ends_with(' ') && code.trim() != "" {
                    code = code[1..code.len() - 1].to_string();
                }
                out.push_str("{\\f1 ");
                literal(out, &code);
                out.push('}');
                index = close + run;
            } else {
                for _ in 0..run {
                    out.push('`');
                }
            }
            continue;
        }
        if ch == '!' && chars.get(index + 1) == Some(&'[') {
            if let Some(end) = scan.bracket_end(chars, index + 1) {
                if let Some((target, next)) = parse_destination(chars, end + 1) {
                    let alt: String = chars[index + 2..end].iter().collect();
                    image(out, &alt, &target, ctx);
                    index = next;
                    continue;
                }
            }
        }
        if ch == '[' {
            if let Some(end) = scan.bracket_end(chars, index) {
                if let Some((_target, next)) = parse_destination(chars, end + 1) {
                    out.push_str("{\\cf2 ");
                    inline_chars(out, &chars[index + 1..end], ctx);
                    out.push('}');
                    index = next;
                    continue;
                }
            }
        }
        if ch == '<' {
            if let Some(close) = scan.autolink_end(chars, index) {
                let inner: String = chars[index + 1..close].iter().collect();
                let scheme = inner.split_once(':').map(|(scheme, _)| scheme).unwrap_or("");
                let is_link = !inner.contains(' ')
                    && ((scheme.len() >= 2 && scheme.chars().all(|c| c.is_ascii_alphanumeric() || "+.-".contains(c)))
                        || (inner.contains('@') && inner.contains('.')));
                if is_link {
                    out.push_str("{\\cf2 ");
                    literal(out, &inner);
                    out.push('}');
                    index = close + 1;
                    continue;
                }
            }
        }
        if (ch == 'h' || ch == 'H' || ch == 'w' || ch == 'W') && starts_bare_url(chars, index) {
            let end = url_end(chars, index);
            let url: String = chars[index..end].iter().collect();
            out.push_str("{\\cf2 ");
            literal(out, &url);
            out.push('}');
            index = end;
            continue;
        }
        if ch == '*' || ch == '_' || ch == '~' {
            let start = index;
            while index < chars.len() && chars[index] == ch {
                index += 1;
            }
            let run = index - start;
            let opener_ok = chars.get(index).is_some_and(|c| !c.is_whitespace())
                && !(ch == '_' && start > 0 && chars[start - 1].is_alphanumeric());
            let wanted = if ch == '~' { run.min(2) } else { run.min(3) };
            if opener_ok && (ch != '~' || run <= 2) {
                if let Some(close) = scan.emphasis_close(chars, index, ch, wanted) {
                    let format = match (ch, wanted) {
                        ('~', _) => "\\strike",
                        (_, 1) => "\\i",
                        (_, 2) => "\\b",
                        _ => "\\b\\i",
                    };
                    let _ = write!(out, "{{{format} ");
                    // 여는 쪽이 더 길면 남는 구분자는 글자로 둔다.
                    for _ in wanted..run {
                        out.push(ch);
                    }
                    inline_chars(out, &chars[index..close], ctx);
                    out.push('}');
                    index = close + wanted;
                    continue;
                }
            }
            for _ in 0..run {
                out.push(ch);
            }
            continue;
        }
        push_char(out, ch);
        index += 1;
    }
}

fn image(out: &mut String, alt: &str, target: &str, ctx: &Ctx) {
    // 로더가 표시 크기로 줄인 DIB를 준다(이 Rich Edit는 PNG·JPEG blip을 읽지 못한다).
    if let Some(picture) = (ctx.images)(target) {
        let _ = write!(
            out,
            "{{\\pict\\dibitmap0\\picw{}\\pich{}\\picwgoal{}\\pichgoal{} ",
            picture.pixel_width,
            picture.pixel_height,
            picture.width as i32 * TWIPS_PER_PX,
            picture.height as i32 * TWIPS_PER_PX,
        );
        // 큰 그림은 수천만 글자가 되므로 바이트마다 서식 처리를 거치지 않는다.
        const HEX: &[u8; 16] = b"0123456789abcdef";
        out.reserve(picture.data.len() * 2 + picture.data.len() / 64 + 2);
        for row in picture.data.chunks(64) {
            out.push('\n');
            for byte in row {
                out.push(HEX[(byte >> 4) as usize] as char);
                out.push(HEX[(byte & 15) as usize] as char);
            }
        }
        out.push('}');
    } else {
        // 읽을 수 없는 이미지는 대체 문구를 흐린 강조색 없이 대괄호로 보여 준다.
        out.push('[');
        literal(out, if alt.trim().is_empty() { &ctx.style.image_placeholder } else { alt });
        out.push(']');
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum ListKind {
    Bullet,
    Ordered(char),
}

struct ListItem<'a> {
    indent: usize,
    content_column: usize,
    kind: ListKind,
    number: u64,
    body: &'a str,
}

/// 들여쓰기의 탭만 4칸 열로 펼친다. 본문 중간의 탭은 Qt 보기처럼 탭 간격으로 남긴다.
fn expanded(line: &str) -> String {
    let mut out = String::new();
    let mut indent = true;
    for ch in line.chars() {
        indent &= ch == ' ' || ch == '\t';
        if ch == '\t' && indent {
            let spaces = 4 - out.chars().count() % 4;
            out.extend(std::iter::repeat_n(' ', spaces));
        } else {
            out.push(ch);
        }
    }
    out
}

fn leading_spaces(text: &str) -> usize {
    text.len() - text.trim_start_matches(' ').len()
}

fn list_item(line: &str) -> Option<ListItem<'_>> {
    let indent = leading_spaces(line);
    let rest = &line[indent..];
    let (kind, marker_len, number) = if let Some(first) = rest.chars().next().filter(|c| "-+*".contains(*c)) {
        (ListKind::Bullet, first.len_utf8(), 0)
    } else {
        let digits = rest.bytes().take_while(u8::is_ascii_digit).count();
        if digits == 0 || digits > 9 {
            return None;
        }
        let delimiter = rest[digits..].chars().next().filter(|c| *c == '.' || *c == ')')?;
        (ListKind::Ordered(delimiter), digits + 1, rest[..digits].parse().ok()?)
    };
    let after = &rest[marker_len..];
    let gap = after.len() - after.trim_start_matches([' ', '\t']).len();
    if gap == 0 && !after.is_empty() {
        return None;
    }
    Some(ListItem {
        indent,
        content_column: indent + marker_len + gap.max(1),
        kind,
        number,
        body: after.trim_start_matches([' ', '\t']),
    })
}

fn heading(line: &str) -> Option<(usize, &str)> {
    let trimmed = line.trim_start_matches(' ');
    if line.len() - trimmed.len() > 3 {
        return None;
    }
    let level = trimmed.bytes().take_while(|b| *b == b'#').count();
    if level == 0 || level > 6 {
        return None;
    }
    let rest = &trimmed[level..];
    if !rest.is_empty() && !rest.starts_with([' ', '\t']) {
        return None;
    }
    let mut text = rest.trim();
    // 닫는 # 묶음(앞에 공백이 있을 때)은 제목에서 뺀다.
    let without = text.trim_end_matches('#');
    if without.len() != text.len() && (without.is_empty() || without.ends_with(' ')) {
        text = without.trim_end();
    }
    Some((level, text))
}

fn is_rule(line: &str) -> bool {
    let trimmed = line.trim_start_matches(' ');
    if line.len() - trimmed.len() > 3 {
        return false;
    }
    let marks: Vec<char> = trimmed.chars().filter(|c| !c.is_whitespace()).collect();
    marks.len() >= 3 && "-*_".contains(marks[0]) && marks.iter().all(|c| *c == marks[0])
}

fn setext_level(line: &str) -> Option<usize> {
    let trimmed = line.trim_start_matches(' ');
    if line.len() - trimmed.len() > 3 {
        return None;
    }
    let body = trimmed.trim_end();
    if !body.is_empty() && body.chars().all(|c| c == '=') {
        Some(1)
    } else if !body.is_empty() && body.chars().all(|c| c == '-') {
        Some(2)
    } else {
        None
    }
}

fn fence(line: &str) -> Option<(char, usize)> {
    let trimmed = line.trim_start_matches(' ');
    if line.len() - trimmed.len() > 3 {
        return None;
    }
    let mark = trimmed.chars().next().filter(|c| *c == '`' || *c == '~')?;
    let run = trimmed.chars().take_while(|c| *c == mark).count();
    (run >= 3 && !(mark == '`' && trimmed[run..].contains('`'))).then_some((mark, run))
}

fn table_cells(line: &str) -> Vec<String> {
    let mut text = line.trim();
    if let Some(rest) = text.strip_prefix('|') {
        text = rest;
    }
    if let Some(rest) = text.strip_suffix('|').filter(|_| !text.ends_with("\\|")) {
        text = rest;
    }
    let mut cells = vec![String::new()];
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '\\' && chars.peek() == Some(&'|') {
            cells.last_mut().unwrap().push('|');
            chars.next();
        } else if ch == '|' {
            cells.push(String::new());
        } else {
            cells.last_mut().unwrap().push(ch);
        }
    }
    cells.into_iter().map(|cell| cell.trim().to_string()).collect()
}

fn table_alignments(line: &str) -> Option<Vec<char>> {
    if !line.contains('-') || !line.chars().all(|c| "|:- \t".contains(c)) {
        return None;
    }
    let cells = table_cells(line);
    let mut alignments = Vec::new();
    for cell in cells {
        let core = cell.trim_matches(':');
        if core.is_empty() || !core.chars().all(|c| c == '-') {
            return None;
        }
        alignments.push(match (cell.starts_with(':'), cell.ends_with(':')) {
            (true, true) => 'c',
            (false, true) => 'r',
            _ => 'l',
        });
    }
    Some(alignments)
}

/// 표 열 너비(논리 px). 한글처럼 넓은 글자는 두 칸으로 센다.
fn column_widths(rows: &[Vec<String>], columns: usize, available_px: i32) -> Vec<i32> {
    let units = |text: &str| -> i32 {
        text.chars()
            .map(|c| if (c as u32) >= 0x1100 { 2 } else { 1 })
            .sum::<i32>()
    };
    let mut widths: Vec<i32> = (0..columns)
        .map(|column| {
            rows.iter()
                .filter_map(|row| row.get(column))
                .map(|cell| units(cell))
                .max()
                .unwrap_or(0)
                * 6
                + 12
        })
        .map(|width| width.max(28))
        .collect();
    let total: i32 = widths.iter().sum();
    let limit = available_px.max(columns as i32 * 28);
    if total > limit {
        for width in &mut widths {
            *width = (*width * limit / total).max(20);
        }
    }
    widths
}

fn table(out: &mut String, rows: &[Vec<String>], alignments: &[char], ctx: &Ctx) {
    let columns = alignments.len();
    let widths = column_widths(rows, columns, ctx.style.available_px);
    for (row_index, row) in rows.iter().enumerate() {
        let _ = write!(out, "\\trowd\\trgaph60\\trleft0\\trrh{TABLE_ROW_TWIPS}\\trpaddl60\\trpaddr60\\trpaddfl3\\trpaddfr3");
        let mut right = 0;
        for width in &widths {
            right += width * TWIPS_PER_PX;
            // Qt 표 칸은 위아래 4px 여백 안에서 글자가 가운데 온다.
            out.push_str("\\clvertalc");
            for side in ["t", "l", "b", "r"] {
                let _ = write!(out, "\\clbrdr{side}\\brdrs\\brdrw15\\brdrcf3");
            }
            let _ = write!(out, "\\cellx{right}");
        }
        out.push(' ');
        for (column, alignment) in alignments.iter().enumerate().take(columns) {
            let align = match alignment {
                'c' => "\\qc",
                'r' => "\\qr",
                _ => "\\ql",
            };
            let _ = write!(out, "\\pard\\intbl{align}\\sl{LINE_TWIPS}\\slmult0 ");
            let cell = row.get(column).map(String::as_str).unwrap_or("");
            if row_index == 0 {
                out.push_str("{\\b ");
                inline(out, cell, ctx);
                out.push('}');
            } else {
                inline(out, cell, ctx);
            }
            out.push_str("\\cell ");
        }
        out.push_str("\\row ");
    }
}

/// 문단 하나를 쓴다. 이전 문단과는 `\par`로 나눈다.
struct Writer {
    out: String,
    first: bool,
}

impl Writer {
    fn start(&mut self, props: &str) {
        if !self.first {
            self.out.push_str("\\par");
        }
        self.first = false;
        let _ = write!(self.out, "\\pard{props}\\sl{LINE_TWIPS}\\slmult0\\plain\\f0\\fs{{BODY}}\\cf1 ");
    }

    fn start_heading(&mut self, level: usize) {
        if !self.first {
            self.out.push_str("\\par");
        }
        self.first = false;
        let line = HEADING_LINE_PX[level - 1] * TWIPS_PER_PX;
        let _ = write!(self.out, "\\pard\\sl{line}\\slmult0\\plain\\f0\\fs{{BODY}}\\cf1 ");
    }
}

pub fn to_rtf(text: &str, style: &Style, images: &dyn Fn(&str) -> Option<LoadedImage>) -> String {
    let ctx = Ctx { style, images };
    let (ir, ig, ib) = rgb(style.ink);
    let (ar, ag, ab) = rgb(style.accent);
    let (rr, rg, rb) = rgb(style.rule);
    let mut writer = Writer {
        out: format!(
            "{{\\rtf1\\ansi\\uc1\\deff0\\deftab{}{{\\fonttbl{{\\f0 Pretendard Variable;}}{{\\f1 {CODE_FONT};}}}}{{\\colortbl;\\red{ir}\\green{ig}\\blue{ib};\\red{ar}\\green{ag}\\blue{ab};\\red{rr}\\green{rg}\\blue{rb};}}\\f0\\fs{}\\cf1 ",
            style.tab_twips, style.body_half_points
        ),
        first: true,
    };
    let lines: Vec<String> = text.lines().map(expanded).collect();
    let mut index = 0;
    // 목록 항목 본문이 시작하는 열과 단계별 번호. memo_window.py의 list_columns와 같은 규칙이다.
    let mut columns: Vec<usize> = Vec::new();
    let mut counters: Vec<(ListKind, u64)> = Vec::new();
    let mut fence_mark: Option<(char, usize)> = None;
    let mut in_indented_code = false;
    while index < lines.len() {
        let line = &lines[index];
        let blank = line.trim().is_empty();
        if let Some((mark, run)) = fence_mark {
            if fence(line).is_some_and(|(close, length)| close == mark && length >= run)
                && line.trim().chars().all(|c| c == mark)
            {
                fence_mark = None;
            } else {
                writer.start("");
                code_line(&mut writer.out, line);
            }
            index += 1;
            continue;
        }
        if blank {
            // 목록이 이어지면 빈 줄을 그리지 않는다(Qt 메모의 느슨한 목록).
            let next = lines[index + 1..].iter().find(|l| !l.trim().is_empty());
            let continues_list = !columns.is_empty()
                && next.is_some_and(|l| list_item(l).is_some() || leading_spaces(l) >= columns[0]);
            if !continues_list {
                columns.clear();
                counters.clear();
                in_indented_code = false;
                writer.start("");
            }
            index += 1;
            continue;
        }
        let indent = leading_spaces(line);
        let content_column = columns.last().copied().unwrap_or(0);
        let starts_paragraph = index == 0 || lines[index - 1].trim().is_empty();
        if indent >= content_column + 4 && (starts_paragraph || in_indented_code) {
            in_indented_code = true;
            writer.start("");
            code_line(&mut writer.out, &line[content_column + 4..]);
            index += 1;
            continue;
        }
        in_indented_code = false;
        if let Some(found) = fence(line) {
            fence_mark = Some(found);
            index += 1;
            continue;
        }
        if let Some(item) = list_item(line).filter(|_| !is_rule(line)) {
            while columns.last().is_some_and(|column| item.indent < *column) {
                columns.pop();
            }
            columns.push(item.content_column);
            let depth = columns.len();
            counters.truncate(depth);
            let number = match counters.get_mut(depth - 1) {
                Some((kind, next)) if *kind == item.kind => {
                    let number = *next;
                    *next += 1;
                    number
                }
                _ => {
                    counters.truncate(depth - 1);
                    counters.push((item.kind, item.number + 1));
                    item.number
                }
            };
            // 표시는 이미 RTF로 만든 문자열이다.
            let marker = match item.kind {
                // Qt의 원형 글머리는 본문보다 작은 채운 원이다.
                ListKind::Bullet => format!("{{\\fs{} \\u9679?}}", ctx.style.body_half_points * 3 / 5),
                ListKind::Ordered(delimiter) => format!("{number}{delimiter}"),
            };
            let (marker, body) = match item.body.get(..3) {
                Some("[ ]") if item.body.len() == 3 || item.body[3..].starts_with(' ') => ("\\u9744?".to_string(), item.body[3..].trim_start()),
                // Qt의 완료 표시는 X가 든 상자다.
                Some("[x]") | Some("[X]") if item.body.len() == 3 || item.body[3..].starts_with(' ') => {
                    ("\\u9746?".to_string(), item.body[3..].trim_start())
                }
                _ => (marker, item.body),
            };
            let left = depth as i32 * LIST_INDENT_PX * TWIPS_PER_PX;
            let marker_stop = left - MARKER_GAP_PX * TWIPS_PER_PX;
            writer.start(&format!("\\li{left}\\fi-{left}\\tqr\\tx{marker_stop}\\tx{left}"));
            let at = writer.out.rfind(&format!("\\sl{LINE_TWIPS}\\slmult0")).unwrap();
            writer.out.replace_range(at..at + format!("\\sl{LINE_TWIPS}").len(), &format!("\\sl{LIST_LINE_TWIPS}"));
            writer.out.push_str("\\tab ");
            writer.out.push_str(&marker);
            writer.out.push_str("\\tab ");
            inline(&mut writer.out, body, &ctx);
            index += 1;
            continue;
        }
        if !columns.is_empty() {
            if indent >= columns[0] {
                // 목록 항목의 이어지는 줄은 같은 항목 안의 새 줄이다.
                writer.out.push_str("\\line ");
                inline(&mut writer.out, line.trim_start(), &ctx);
                index += 1;
                continue;
            }
            // 메모의 일반 줄은 목록에 합치지 않는다(memo_window.py와 같은 규칙).
            columns.clear();
            counters.clear();
        }
        if let Some((level, title)) = heading(line) {
            heading_paragraph(&mut writer, level, title, &ctx);
            index += 1;
            continue;
        }
        if let Some(level) = lines.get(index + 1).and_then(|next| setext_level(next)) {
            if !is_rule(line) && !line.trim_start().starts_with('>') {
                heading_paragraph(&mut writer, level, line.trim(), &ctx);
                index += 2;
                continue;
            }
        }
        if is_rule(line) {
            // Rich Edit는 문단 테두리를 그리지 않으므로 1×1 화소 그림을 글 폭으로 늘려 선을 긋는다.
            writer.start("");
            rule_picture(&mut writer.out, ctx.style);
            index += 1;
            continue;
        }
        if line.contains('|') {
            if let Some(alignments) = lines.get(index + 1).and_then(|next| table_alignments(next)) {
                let header = table_cells(line);
                if header.len() == alignments.len() {
                    let mut rows = vec![header];
                    let mut next = index + 2;
                    while next < lines.len() && !lines[next].trim().is_empty() {
                        rows.push(table_cells(&lines[next]));
                        next += 1;
                    }
                    if !writer.first {
                        writer.out.push_str("\\par");
                    }
                    writer.first = false;
                    table(&mut writer.out, &rows, &alignments, &ctx);
                    // 표 뒤 문단은 표 밖에서 시작한다.
                    let _ = write!(writer.out, "\\pard\\sl{LINE_TWIPS}\\slmult0\\plain\\f0\\fs{{BODY}}\\cf1 ");
                    writer.first = true;
                    index = next;
                    continue;
                }
            }
        }
        let trimmed = line.trim_start_matches(' ');
        if line.len() - trimmed.len() <= 3 && trimmed.starts_with('>') {
            let mut depth = 0;
            let mut rest = trimmed;
            while let Some(after) = rest.strip_prefix('>') {
                depth += 1;
                rest = after.strip_prefix(' ').unwrap_or(after).trim_start_matches(' ');
                if !rest.starts_with('>') {
                    break;
                }
            }
            writer.start(&format!("\\li{}", depth * QUOTE_INDENT_PX * TWIPS_PER_PX));
            if let Some((level, title)) = heading(rest) {
                heading_text(&mut writer.out, level, title, &ctx);
            } else {
                inline(&mut writer.out, rest, &ctx);
            }
            index += 1;
            continue;
        }
        writer.start("");
        let mut body = line.as_str();
        // 줄 끝 역슬래시 강제 줄바꿈은 줄바꿈 자체로 이미 보인다.
        if body.ends_with('\\') && !body.ends_with("\\\\") {
            body = &body[..body.len() - 1];
        }
        inline(&mut writer.out, body, &ctx);
        index += 1;
    }
    writer.out.push('}');
    writer.out.replace("{BODY}", &style.body_half_points.to_string())
}

fn heading_text(out: &mut String, level: usize, title: &str, ctx: &Ctx) {
    let size = (ctx.style.body_half_points as f32 * HEADING_SCALE[level - 1]).round() as i32;
    let _ = write!(out, "{{\\b\\fs{size} ");
    inline(out, title, ctx);
    out.push('}');
}

fn code_line(out: &mut String, text: &str) {
    out.push_str("{\\f1 ");
    literal(out, text);
    out.push('}');
}

/// Qt 구분선은 글자색 1px 선이다(측정: 본문색).
fn rule_picture(out: &mut String, style: &Style) {
    let (r, g, b) = rgb(style.ink);
    // 1×1 24비트 DIB: BITMAPINFOHEADER 40바이트 + 4바이트로 맞춘 한 화소 행.
    let _ = write!(
        out,
        "{{\\pict\\dibitmap0\\picw1\\pich1\\picwgoal{}\\pichgoal{} 28000000010000000100000001001800{}{b:02x}{g:02x}{r:02x}00}}",
        (style.available_px + 16).max(1) * TWIPS_PER_PX,
        TWIPS_PER_PX,
        "0".repeat(48),
    );
}

fn heading_paragraph(writer: &mut Writer, level: usize, title: &str, ctx: &Ctx) {
    writer.start_heading(level);
    heading_text(&mut writer.out, level, title, ctx);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn style() -> Style {
        Style {
            ink: 0x030201,
            accent: 0x0a0b0c,
            rule: 0x808080,
            body_half_points: 18,
            tab_twips: 180,
            available_px: 200,
            image_placeholder: "이미지".into(),
        }
    }

    /// 한글 등은 RTF에서 부호 있는 16비트 `\uN?`로 적히므로 기대값도 literal()로 만든다.
    fn lit(text: &str) -> String {
        let mut out = String::new();
        literal(&mut out, text);
        out
    }

    fn render(text: &str) -> String {
        to_rtf(text, &style(), &|_| None)
    }

    #[test]
    fn heading_sizes_follow_qt_scale() {
        let rtf = render("# a\n## b\n### c\n#### d\n##### e\n###### f");
        for size in [36, 31, 20, 20, 20, 20] {
            assert!(rtf.contains(&format!("{{\\b\\fs{size} ")), "{size}: {rtf}");
        }
        assert!(render("#nope").contains("#nope"));
        assert!(render("# 닫는 #").contains(&format!("{{\\b\\fs36 {}}}", lit("닫는"))));
    }

    #[test]
    fn emphasis_strike_code_and_escapes() {
        let rtf = render("**굵게** *기울임* ~~취소~~ `코드` \\*별\\* snake_case_name ***둘다***");
        assert!(rtf.contains(&format!("{{\\b {}}}", lit("굵게"))), "{rtf}");
        assert!(rtf.contains(&format!("{{\\i {}", lit("기울임"))));
        assert!(rtf.contains("{\\strike "));
        assert!(!rtf.contains('`'));
        assert!(rtf.contains(&format!(" *{}* ", lit("별"))));
        assert!(rtf.contains("snake_case_name"));
        assert!(rtf.contains("{\\b\\i "));
    }

    #[test]
    fn links_use_accent_color_and_hide_markup() {
        let rtf = render("[링크](https://example.com \"t\") <https://a.b> https://x.y/z). www.q.r");
        assert_eq!(rtf.matches("{\\cf2 ").count(), 4, "{rtf}");
        assert!(!rtf.contains("example.com"));
        assert!(rtf.contains("{\\cf2 https://x.y/z})."));
        assert!(rtf.contains("\\red12\\green11\\blue10"));
    }

    #[test]
    fn lists_nest_renumber_and_show_task_boxes() {
        let rtf = render("- a\n  - b\n3. c\n4. d\n- [ ] todo\n- [x] done\n  continued");
        assert!(rtf.contains("\\li330\\fi-330"));
        assert!(rtf.contains("\\sl255\\slmult0"), "list line 17px");
        assert!(!rtf.contains("\\\\fs"), "marker must stay raw RTF");
        assert!(rtf.contains("\\li660\\fi-660"));
        assert!(rtf.contains("\\tab 3.\\tab c"));
        assert!(rtf.contains("\\tab 4.\\tab d"));
        assert!(rtf.contains("\\u9744?"));
        assert!(rtf.contains("\\u9746?"));
        assert!(rtf.contains("\\line continued"));
        assert_eq!(rtf.matches("\\u9679?").count(), 2);
    }

    #[test]
    fn plain_line_after_list_leaves_the_list() {
        let rtf = render("- a\nplain");
        assert!(rtf.contains("\\par\\pard\\sl240\\slmult0\\plain\\f0\\fs18\\cf1 plain"), "{rtf}");
        assert!(!rtf.contains("\\line plain"));
    }

    #[test]
    fn quote_rule_table_and_blank_lines() {
        let rtf = render("> 인용\n>> 둘\n\n---\n\n| 가 | 나 |\n|:--|--:|\n| 1 | 2 |\n\n끝");
        assert!(rtf.contains("\\pard\\li600\\sl240"));
        assert!(rtf.contains("\\pard\\li1200\\sl240"));
        assert!(rtf.contains("\\trrh345"));
        assert!(rtf.contains("\\picw1\\pich1\\picwgoal3240\\pichgoal15 "), "{rtf}");
        assert!(rtf.contains("03020100}"), "rule uses ink");
        assert_eq!(rtf.matches("\\row ").count(), 2);
        assert!(rtf.contains("\\qr\\sl240\\slmult0 "));
        assert!(rtf.contains(&format!("{{\\b {}}}", lit("가"))), "{rtf}");
        assert!(!rtf.contains("---"));
        assert!(rtf.ends_with(&format!("{}}}", lit("끝"))));
    }

    #[test]
    fn code_blocks_keep_text_and_hide_fences() {
        let rtf = render("```\n  **x**\n```\n\n    indented *y*");
        assert!(rtf.contains("{\\f1   **x**}"));
        assert!(rtf.contains("{\\f1 Courier New;}"));
        assert!(!rtf.contains("```"));
        assert!(rtf.contains("indented *y*"));
    }

    #[test]
    fn setext_headings_and_rtf_escaping() {
        // `\x`는 Markdown 이스케이프가 아니므로 역슬래시가 남고, `\}`는 괄호만 남는다.
        let rtf = render("Title\n===\nSub\n---\n{\\x\\}\t한");
        assert!(rtf.contains("{\\b\\fs36 Title}"));
        assert!(rtf.contains("{\\b\\fs31 Sub}"));
        assert!(rtf.contains(&format!("\\{{\\\\x\\}}\\tab {}", lit("한"))), "{rtf}");
    }

    #[test]
    fn images_embed_scaled_or_fall_back_to_alt_text() {
        let loader = |target: &str| {
            (target == "file:///a.png").then(|| LoadedImage { width: 200, height: 50, pixel_width: 400, pixel_height: 100, data: vec![0xab, 0xcd].into() })
        };
        let rtf = to_rtf("![그림](<file:///a.png>)\n![](missing.png)", &style(), &loader);
        assert!(rtf.contains("{\\pict\\dibitmap0\\picw400\\pich100\\picwgoal3000\\pichgoal750 "), "{rtf}");
        assert!(rtf.contains("abcd}"));
        assert!(rtf.contains(&format!("[{}]", lit("이미지"))));
    }

    fn assert_renders_quickly(source: &str) {
        let started = std::time::Instant::now();
        let rtf = to_rtf(source, &style(), &|_| None);
        assert!(rtf.len() >= source.len());
        let elapsed = started.elapsed();
        assert!(elapsed < std::time::Duration::from_secs(2), "{:?} for {} chars", elapsed, source.chars().count());
    }

    #[test]
    fn unclosed_brackets_render_without_rescanning() {
        assert_renders_quickly(&"[".repeat(100_000));
        assert_renders_quickly(&"![".repeat(50_000));
    }

    #[test]
    fn unclosed_angle_brackets_render_without_rescanning() {
        assert_renders_quickly(&"<".repeat(100_000));
        assert_renders_quickly(&format!("{}>", "<".repeat(100_000)));
    }

    #[test]
    fn unmatched_emphasis_and_code_render_without_rescanning() {
        assert_renders_quickly(&"*a ".repeat(40_000));
        assert_renders_quickly(&"_a ".repeat(40_000));
        assert_renders_quickly(&"~a ".repeat(40_000));
        let runs: String = (1..400).map(|run| format!("{} ", "`".repeat(run))).collect();
        assert_renders_quickly(&runs);
    }

    #[test]
    fn bracket_table_matches_direct_scan_for_every_short_input() {
        let alphabet = ['[', ']', '\\', 'a'];
        for length in 1..=7u32 {
            for mut code in 0..4usize.pow(length) {
                let mut chars = Vec::new();
                for _ in 0..length {
                    chars.push(alphabet[code % 4]);
                    code /= 4;
                }
                let pairs = bracket_pairs(&chars);
                for (open, close) in pairs {
                    assert_eq!(close, find_bracket_end(&chars, open), "{chars:?} at {open}");
                }
            }
        }
    }

    #[test]
    fn autolink_starts_at_the_innermost_angle_bracket() {
        let rtf = to_rtf("<<https://a.example>", &style(), &|_| None);
        assert!(rtf.contains("<{\\cf2 https://a.example}"), "{rtf}");
    }

    #[test]
    fn links_inside_unclosed_brackets_still_render() {
        let rtf = to_rtf("[[a](https://b.example)", &style(), &|_| None);
        assert!(rtf.contains("[{\\cf2 a}"), "{rtf}");
    }
}
