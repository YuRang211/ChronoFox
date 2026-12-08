#![windows_subsystem = "windows"]

//! 기존 Qt 스티커 메모(`chronofox/windows/memo_window.py`)와 같은 동작을 Win32로 구현한 시험 메모.
//! 결정과 알려진 차이는 `planning/PROJECT.md` §28(RM1~RM11)에 있다.

mod corners;
mod drop;
mod images;
mod markdown;
mod ole_callback;
mod store;

use std::{
    cell::{Cell, OnceCell, RefCell},
    collections::hash_map::DefaultHasher,
    ffi::OsStr,
    fs,
    hash::{Hash, Hasher},
    io,
    os::windows::ffi::OsStrExt,
    path::{Path, PathBuf},
    ptr::{null, null_mut},
};
use store::{Paths, Placement, Snapshot};
use windows_sys::Win32::{
    Foundation::*,
    Graphics::{
        Dwm::{DwmSetWindowAttribute, DWMWA_BORDER_COLOR, DWMWA_WINDOW_CORNER_PREFERENCE, DWMWCP_ROUND},
        Gdi::*,
    },
    System::{
        LibraryLoader::{GetModuleHandleW, LoadLibraryW},
        Ole::{OleInitialize, OleUninitialize},
        Shutdown::{ShutdownBlockReasonCreate, ShutdownBlockReasonDestroy},
        Threading::CreateMutexW,
    },
    UI::{
        Controls::{
            InitCommonControlsEx, DRAWITEMSTRUCT, EM_CANUNDO, EM_CHARFROMPOS, EM_GETLINECOUNT, EM_GETSEL, EM_LIMITTEXT,
            EM_LINEINDEX, EM_LINESCROLL, EM_POSFROMCHAR,
            EM_REPLACESEL, EM_SCROLL, EM_SETRECT, EM_SETSEL, EM_UNDO, ICC_WIN95_CLASSES, INITCOMMONCONTROLSEX, NMHDR,
            ODS_FOCUS, ODS_SELECTED, TOOLTIPS_CLASSW, TTF_IDISHWND, TTF_SUBCLASS, TTM_ADDTOOLW, TTM_NEWTOOLRECTW,
            TTM_POP, TTM_RELAYEVENT, TTS_ALWAYSTIP, TTS_NOPREFIX, TTTOOLINFOW, WM_MOUSELEAVE,
        },
        HiDpi::*,
        Input::KeyboardAndMouse::{
            GetFocus, GetKeyState, ReleaseCapture, SetCapture, SetFocus, TrackMouseEvent, TME_LEAVE, TME_NONCLIENT,
            TRACKMOUSEEVENT, VIRTUAL_KEY, VK_CONTROL, VK_ESCAPE, VK_MENU, VK_RETURN, VK_SHIFT,
        },
        Shell::{DefSubclassProc, SetWindowSubclass},
        WindowsAndMessaging::*,
    },
};

fn wide(value: impl AsRef<OsStr>) -> Vec<u16> {
    value.as_ref().encode_wide().chain([0]).collect()
}

fn memo_class(path: &Path) -> io::Result<Vec<u16>> {
    let filename = path.file_name().and_then(OsStr::to_str)
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidInput, "Memo path needs a valid Unicode filename"))?;
    let parent = path.parent().filter(|parent| !parent.as_os_str().is_empty()).unwrap_or_else(|| Path::new("."));
    // 본문은 아직 없을 수 있다. 부모만 생성·정규화해 첫 저장 전후에도 같은 잠금을 쓴다.
    fs::create_dir_all(parent)?;
    let parent = fs::canonicalize(parent)?;
    let mut hasher = DefaultHasher::new();
    (parent, filename.to_lowercase()).hash(&mut hasher);
    Ok(wide(format!("ChronoFoxRustTestMemo-{:016x}", hasher.finish())))
}

const CLOSE_ID: usize = 1;
const BODY_ID: usize = 2;
const PREVIEW_ID: usize = 3;
const SAVE_TIMER: usize = 1;
const RENDER_TIMER: usize = 2;
const CORNER_RESIZE_TIMER: usize = 3;
const CORNER_RESIZE_IDLE_MS: u32 = 120;
/// 기존 메모 `SAVE_DEBOUNCE_MS`.
const SAVE_DEBOUNCE_MS: u32 = 400;
/// 창 폭을 끄는 동안 RTF를 매번 다시 만들지 않도록 표·이미지 재배치를 늦춘다.
const RENDER_DEBOUNCE_MS: u32 = 60;

const APP_FONT: &[u8] = include_bytes!("../../../assets/fonts/PretendardVariable.ttf");
const BODY_FONT: &str = "Pretendard Variable";
/// Qt 메모 본문 9pt.
const BODY_HALF_POINTS: i32 = 18;
/// Qt 측정값: 9pt Pretendard 공백 네 칸 = 12px(`probe-memo-markdown-*.json` `space4`).
const TAB_TWIPS: i32 = 12 * markdown::TWIPS_PER_PX;
/// Qt 표 테두리·구분선 기본색(두 테마 공통 측정값).
const RULE_GRAY: u32 = 0x808080;

const HEADER: i32 = 34;
/// QSS `padding: 10px` + `documentMargin` 4 = 글자 시작 14px.
const FRAME_PADDING: i32 = 10;
const DOC_MARGIN: i32 = 4;
/// Qt 메모 창(280×260, 위치 420,120, 최소 180×160)은 사방 8px 그림자 여백을 포함한다.
/// 이 창에는 그림자가 없으므로 실제로 보이는 카드 크기·위치를 쓴다.
const QT_SHADOW: i32 = 8;
const DEFAULT_POS: (i32, i32) = (420 + QT_SHADOW, 120 + QT_SHADOW);
const DEFAULT_SIZE: (i32, i32) = (280 - 2 * QT_SHADOW, 260 - 2 * QT_SHADOW);
const MIN_SIZE: (i32, i32) = (180 - 2 * QT_SHADOW, 160 - 2 * QT_SHADOW);
/// `fancy_scrollbar_style`: 폭 12, 화살표 칸 13, 핸들 최소 28·좌우 여백 3·위아래 1.
const SCROLL_WIDTH: i32 = 12;
const SCROLL_ARROW: i32 = 13;
const SCROLL_HANDLE_MIN: i32 = 28;

// windows-sys에 없는 Rich Edit 메시지(Richedit.h, WM_USER 기준).
const EM_CANPASTE: u32 = WM_USER + 50;
const EM_PASTESPECIAL: u32 = WM_USER + 64;
const EM_SETBKGNDCOLOR: u32 = WM_USER + 67;
const EM_SETCHARFORMAT: u32 = WM_USER + 68;
const EM_SETEVENTMASK: u32 = WM_USER + 69;
const EM_SETPARAFORMAT: u32 = WM_USER + 71;
const EM_STREAMIN: u32 = WM_USER + 73;
const EM_REDO: u32 = WM_USER + 84;
const EM_CANREDO: u32 = WM_USER + 85;
const EM_SETTEXTMODE: u32 = WM_USER + 89;
const EM_GETTEXTLENGTHEX: u32 = WM_USER + 95;
const EM_GETSCROLLPOS: u32 = WM_USER + 221;
const GTL_PRECISE: u32 = 2;
const GTL_NUMCHARS: u32 = 8;
const EM_SETSCROLLPOS: u32 = WM_USER + 222;
const ENM_CHANGE: isize = 0x1;
const ENM_UPDATE: isize = 0x2;
const ENM_REQUESTRESIZE: isize = 0x40000;
const ENM_SELCHANGE: isize = 0x80000;
const EN_REQUESTRESIZE: u32 = 0x0701;
const EN_SELCHANGE: u32 = 0x0702;
const SF_TEXT: usize = 1;
const SF_RTF: usize = 2;
const SF_UNICODE: usize = 0x10;
const PFM_TABSTOPS: u32 = 0x10;
const PFM_LINESPACING: u32 = 0x100;
/// bLineSpacingRule 4: 정확히 dyLineSpacing(twip). 일반 텍스트 칸은 글꼴이 하나라 잘릴 일이 없다.
const LINE_EXACT: u8 = 4;
/// Windows Qt 편집 칸 줄 높이 17px(글꼴 줄 간격 포함).
const EDITOR_LINE_TWIPS: i32 = 17 * markdown::TWIPS_PER_PX;
const SPF_SETDEFAULT: usize = 0x4;

const MENU_UNDO: usize = 100;
const MENU_REDO: usize = 101;
const MENU_CUT: usize = 102;
const MENU_COPY: usize = 103;
const MENU_PASTE: usize = 104;
const MENU_DELETE: usize = 105;
const MENU_SELECT_ALL: usize = 106;

struct Strings {
    preview_tip: &'static str,
    title_tip: &'static str,
    image_alt: &'static str,
    /// Windows 종료 화면에 보이는 종료 보류 이유.
    save_blocked_shutdown: &'static str,
    menu: [&'static str; 7],
}

/// `locales/*.json`의 memo.* 문구와 같다. 메뉴는 Qt 기본 메뉴의 항목 순서를 따른다.
fn strings(lang: &str) -> Strings {
    if lang.eq_ignore_ascii_case("en") {
        Strings {
            preview_tip: "Click to edit",
            title_tip: "Double-click to rename",
            image_alt: "Image",
            save_blocked_shutdown: "The test memo could not be saved. Close it after fixing the problem.",
            menu: ["&Undo\tCtrl+Z", "&Redo\tCtrl+Y", "Cu&t\tCtrl+X", "&Copy\tCtrl+C", "&Paste\tCtrl+V", "Delete\tDel", "Select All\tCtrl+A"],
        }
    } else {
        Strings {
            preview_tip: "클릭해 편집",
            title_tip: "더블클릭해 제목 수정",
            image_alt: "이미지",
            save_blocked_shutdown: "테스트 메모를 저장하지 못했습니다. 문제를 해결한 뒤 닫아 주세요.",
            menu: [
                "실행 취소(&U)\tCtrl+Z",
                "다시 실행(&R)\tCtrl+Y",
                "잘라내기(&T)\tCtrl+X",
                "복사(&C)\tCtrl+C",
                "붙여넣기(&P)\tCtrl+V",
                "삭제(&D)\tDel",
                "모두 선택(&A)\tCtrl+A",
            ],
        }
    }
}

#[derive(Clone, Copy)]
struct Palette {
    background: COLORREF,
    header: COLORREF,
    ink: COLORREF,
    hover: COLORREF,
    track: COLORREF,
    handle: COLORREF,
    handle_hover: COLORREF,
    accent: COLORREF,
}

#[repr(C)]
struct CharFormat {
    size: u32,
    mask: u32,
    effects: u32,
    height: i32,
    offset: i32,
    color: COLORREF,
    charset: u8,
    pitch: u8,
    face: [u16; 32],
}

/// PARAFORMAT2(Richedit.h). 탭과 줄 간격만 쓴다.
#[repr(C)]
struct ParaFormat {
    size: u32,
    mask: u32,
    numbering: u16,
    effects: u16,
    start_indent: i32,
    right_indent: i32,
    offset: i32,
    alignment: u16,
    tab_count: i16,
    tabs: [i32; 32],
    space_before: i32,
    space_after: i32,
    line_spacing: i32,
    style: i16,
    line_spacing_rule: u8,
    outline_level: u8,
    shading_weight: u16,
    shading_style: u16,
    numbering_start: u16,
    numbering_style: u16,
    numbering_tab: u16,
    border_space: u16,
    border_width: u16,
    borders: u16,
}

#[repr(C)]
struct TextLength {
    flags: u32,
    codepage: u32,
}

#[repr(C, packed(4))]
struct EditStream {
    cookie: usize,
    error: u32,
    read: unsafe extern "system" fn(usize, *mut u8, i32, *mut i32) -> u32,
}

/// 원문은 평문 스트림으로 넣는다. 문서상 서식 모드 Rich Edit는 `{\rtf`로 시작하는 글을 RTF로 읽을 수 있다
/// (이 PC의 유니코드 WM_SETTEXT에서는 재현되지 않았지만 버전에 기대지 않는다).
unsafe fn stream_plain_text(edit: HWND, text: &str) {
    let bytes: Vec<u8> = text.encode_utf16().flat_map(u16::to_le_bytes).collect();
    let mut slice = bytes.as_slice();
    let mut stream = EditStream { cookie: (&mut slice as *mut &[u8]) as usize, error: 0, read: read_rtf };
    SendMessageW(edit, EM_STREAMIN, SF_TEXT | SF_UNICODE, (&mut stream as *mut EditStream) as LPARAM);
}

unsafe extern "system" fn read_rtf(cookie: usize, buf: *mut u8, max: i32, written: *mut i32) -> u32 {
    let bytes = &mut *(cookie as *mut &[u8]);
    let count = bytes.len().min(max.max(0) as usize);
    std::ptr::copy_nonoverlapping(bytes.as_ptr(), buf, count);
    *bytes = &bytes[count..];
    *written = count as i32;
    0
}

unsafe fn setup_body_font(hwnd: HWND, ink: COLORREF) {
    let mut format: CharFormat = std::mem::zeroed();
    format.size = std::mem::size_of::<CharFormat>() as u32;
    format.mask = 0xe000_0000; // CFM_SIZE | CFM_COLOR | CFM_FACE
    format.height = BODY_HALF_POINTS * 10;
    format.color = ink;
    let name = wide(BODY_FONT);
    format.face[..name.len()].copy_from_slice(&name);
    // 기존 글자(SCF_ALL)와 모두 지운 뒤 새로 입력할 글자(SCF_DEFAULT) 모두.
    for scope in [4, 0] {
        SendMessageW(hwnd, EM_SETCHARFORMAT, scope, (&format as *const CharFormat) as LPARAM);
    }
}

/// 탭 간격(공백 4칸)과 Qt와 같은 줄 높이(17px)를 기본 문단 서식과 현재 문단 모두에 둔다.
/// 기본값만 바꾸면 이미 있는 문단에, 선택 문단만 바꾸면 전체 교체로 새로 생긴 문단에 적용되지 않는다.
/// 탭 32개면 메모 폭을 넘는다.
unsafe fn setup_paragraphs(hwnd: HWND) {
    let mut format: ParaFormat = std::mem::zeroed();
    format.size = std::mem::size_of::<ParaFormat>() as u32;
    format.mask = PFM_TABSTOPS | PFM_LINESPACING;
    format.line_spacing = EDITOR_LINE_TWIPS;
    format.line_spacing_rule = LINE_EXACT;
    format.tab_count = 32;
    for (index, stop) in format.tabs.iter_mut().enumerate() {
        *stop = (index as i32 + 1) * TAB_TWIPS;
    }
    let (mut start, mut end) = (0u32, 0u32);
    SendMessageW(hwnd, EM_GETSEL, (&mut start as *mut u32) as usize, (&mut end as *mut u32) as LPARAM);
    SendMessageW(hwnd, EM_SETPARAFORMAT, SPF_SETDEFAULT, (&format as *const ParaFormat) as LPARAM);
    SendMessageW(hwnd, EM_SETSEL, 0, -1);
    SendMessageW(hwnd, EM_SETPARAFORMAT, 0, (&format as *const ParaFormat) as LPARAM);
    SendMessageW(hwnd, EM_SETSEL, start as usize, end as isize);
}

#[derive(Clone, Copy)]
struct Drag {
    edge: u32,
    rect: RECT,
    x: i32,
    y: i32,
}

#[derive(Clone, Copy)]
struct ScrollGeometry {
    column: RECT,
    up: RECT,
    down: RECT,
    handle: RECT,
    groove: (i32, i32),
    max: i32,
}

impl ScrollGeometry {
    fn key(&self) -> [i32; 8] {
        let (c, h) = (self.column, self.handle);
        [c.left, c.top, c.right, c.bottom, h.left, h.top, h.right, h.bottom]
    }
}

fn mouse_coords(value: LPARAM) -> (i32, i32) {
    (value as i16 as i32, (value >> 16) as i16 as i32)
}

fn contains(rect: &RECT, x: i32, y: i32) -> bool {
    x >= rect.left && x < rect.right && y >= rect.top && y < rect.bottom
}

unsafe fn read_text(edit: HWND) -> String {
    let length = GetWindowTextLengthW(edit);
    let mut buffer = vec![0; length as usize + 1];
    // Rich Edit의 길이 값은 상한일 수 있으므로 실제로 복사된 길이를 쓴다.
    let read = GetWindowTextW(edit, buffer.as_mut_ptr(), length + 1).max(0);
    String::from_utf16_lossy(&buffer[..read as usize])
}

fn color(value: Option<std::ffi::OsString>, fallback: u32) -> COLORREF {
    let rgb = value
        .as_deref()
        .and_then(OsStr::to_str)
        .and_then(|value| value.strip_prefix('#'))
        .filter(|value| value.len() == 6)
        .and_then(|hex| u32::from_str_radix(hex, 16).ok())
        .unwrap_or(fallback);
    ((rgb & 0xff) << 16) | (rgb & 0xff00) | (rgb >> 16)
}

unsafe fn dip(hwnd: HWND, value: i32) -> i32 {
    (value * GetDpiForWindow(hwnd).max(96) as i32 + 48) / 96
}

unsafe fn scroll_pos(view: HWND) -> POINT {
    let mut point = POINT { x: 0, y: 0 };
    SendMessageW(view, EM_GETSCROLLPOS, 0, (&mut point as *mut POINT) as LPARAM);
    point
}

/// Rich Edit의 EM_POSFROMCHAR는 POINTL 포인터를 받는다(일반 EDIT와 다름).
unsafe fn char_pos(view: HWND, index: isize) -> POINTL {
    let mut point = POINTL { x: 0, y: 0 };
    SendMessageW(view, EM_POSFROMCHAR, (&mut point as *mut POINTL) as usize, index);
    point
}

unsafe fn set_scroll_pos(view: HWND, y: i32) {
    let point = POINT { x: scroll_pos(view).x, y: y.max(0) };
    SendMessageW(view, EM_SETSCROLLPOS, 0, (&point as *const POINT) as LPARAM);
}

unsafe fn client_size(hwnd: HWND) -> (i32, i32) {
    let mut rect = std::mem::zeroed::<RECT>();
    GetClientRect(hwnd, &mut rect);
    (rect.right, rect.bottom)
}

struct Brushes {
    body: HBRUSH,
    header: HBRUSH,
    hover: HBRUSH,
    track: HBRUSH,
    handle: HBRUSH,
    handle_hover: HBRUSH,
}

struct Memo {
    paths: Paths,
    title: Vec<u16>,
    strings: Strings,
    palette: Palette,
    brushes: Brushes,
    hwnd: Cell<HWND>,
    edit: Cell<HWND>,
    title_edit: Cell<HWND>,
    preview: Cell<HWND>,
    close: Cell<HWND>,
    tooltip: Cell<HWND>,
    corners: OnceCell<corners::Corners>,
    display_title: RefCell<Vec<u16>>,
    drag: Cell<Option<Drag>>,
    size: Cell<(i32, i32)>,
    title_font: Cell<HFONT>,
    title_line: Cell<i32>,
    last_saved: RefCell<Option<Snapshot>>,
    ready: Cell<bool>,
    closing: Cell<bool>,
    preview_mode: Cell<bool>,
    rendered_width: Cell<i32>,
    wheel_delta: Cell<i32>,
    close_hover: Cell<bool>,
    /// 막은 단축키가 TranslateMessage로 만든 제어 문자(예: Ctrl+I → Tab)도 버린다.
    swallow_char: Cell<bool>,
    /// 칸별 최대 스크롤 위치. `None`이면 내용이나 크기가 바뀌어 다시 재야 한다.
    scroll_range: [Cell<Option<i32>>; 2],
    bar_visible: Cell<bool>,
    drawn_bar: Cell<Option<ScrollGeometry>>,
    scroll_drag: Cell<Option<i32>>,
    scroll_hover: Cell<bool>,
    tracking_client: Cell<bool>,
    tracking_frame: Cell<bool>,
}

impl Memo {
    unsafe fn finish_resize(&self) {
        if self.drag.take().is_some() {
            if let Some(corners) = self.corners.get() {
                corners.resume(self.hwnd.get(), self.palette);
            }
        }
    }

    fn view(&self) -> HWND {
        if self.preview_mode.get() { self.preview.get() } else { self.edit.get() }
    }

    unsafe fn editing_title(&self) -> bool {
        IsWindowVisible(self.title_edit.get()) != 0
    }

    unsafe fn placement(&self) -> Option<Placement> {
        let hwnd = self.hwnd.get();
        if IsIconic(hwnd) != 0 {
            return self.last_saved.borrow().as_ref().and_then(|saved| saved.placement);
        }
        let mut rect = std::mem::zeroed::<RECT>();
        GetWindowRect(hwnd, &mut rect);
        Some(Placement {
            x: rect.left,
            y: rect.top,
            width: rect.right - rect.left,
            height: rect.bottom - rect.top,
            dpi: GetDpiForWindow(hwnd).max(96),
        })
    }

    unsafe fn snapshot(&self) -> Snapshot {
        let body = read_text(self.edit.get()).replace("\r\n", "\n").replace('\r', "\n");
        Snapshot { body, title: read_text(self.title_edit.get()), placement: self.placement() }
    }

    unsafe fn save_now(&self) -> io::Result<()> {
        KillTimer(self.hwnd.get(), SAVE_TIMER);
        let snapshot = self.snapshot();
        let previous = self.last_saved.borrow().clone();
        store::save(&self.paths, &snapshot, previous.as_ref())?;
        *self.last_saved.borrow_mut() = Some(snapshot);
        Ok(())
    }

    unsafe fn queue_save(&self) {
        if self.ready.get() && !self.closing.get() {
            SetTimer(self.hwnd.get(), SAVE_TIMER, SAVE_DEBOUNCE_MS, None);
        }
    }

    unsafe fn edit_title(&self) {
        let entry = self.title_edit.get();
        let current = store::clean_title(&read_text(entry));
        SetWindowTextW(entry, wide(current).as_ptr());
        ShowWindow(entry, SW_SHOW);
        SetFocus(entry);
        SendMessageW(entry, EM_SETSEL, 0, -1);
        InvalidateRect(self.hwnd.get(), null(), 0);
    }

    unsafe fn finish_title(&self) {
        if !self.editing_title() {
            return;
        }
        let title = store::clean_title(&read_text(self.title_edit.get()));
        SetWindowTextW(self.title_edit.get(), wide(&title).as_ptr());
        // 제목을 지우면 기존 메모처럼 빈 머리줄로 둔다.
        *self.display_title.borrow_mut() = wide(&title);
        ShowWindow(self.title_edit.get(), SW_HIDE);
        InvalidateRect(self.hwnd.get(), null(), 0);
        self.queue_save();
    }

    /// Qt `fit_preview_images`와 같은 이미지·표 폭: 보기 칸 폭 − 28 논리 px(스크롤바가 보이면 그만큼 좁다).
    unsafe fn available_px(&self) -> i32 {
        let (width, _) = client_size(self.preview.get());
        let logical = width * 96 / GetDpiForWindow(self.hwnd.get()).max(96) as i32;
        (logical - 28).max(1)
    }

    unsafe fn render_preview(&self, keep_scroll: bool) {
        if self.closing.get() {
            return;
        }
        let preview = self.preview.get();
        let text = read_text(self.edit.get()).replace("\r\n", "\n").replace('\r', "\n");
        let style = markdown::Style {
            ink: self.palette.ink,
            accent: self.palette.accent,
            rule: color(None, RULE_GRAY),
            body_half_points: BODY_HALF_POINTS,
            tab_twips: TAB_TWIPS,
            available_px: self.available_px(),
            image_placeholder: self.strings.image_alt.to_string(),
        };
        let (max_width, dpi, background) = (style.available_px as u32, GetDpiForWindow(self.hwnd.get()), self.palette.background);
        let mut rtf = markdown::to_rtf(&text, &style, &|target| images::load(target, max_width, dpi, background));
        // 마지막 1pt 빈 문단: 끝 줄 높이를 일정하게 해 스크롤 끝을 계산한다(`scroll_max`).
        rtf.insert_str(rtf.len() - 1, "\\par\\pard\\plain\\fs2 ");
        let previous = scroll_pos(preview).y;
        let mut bytes = rtf.as_bytes();
        let mut stream = EditStream { cookie: (&mut bytes as *mut &[u8]) as usize, error: 0, read: read_rtf };
        SendMessageW(preview, EM_STREAMIN, SF_RTF, (&mut stream as *mut EditStream) as LPARAM);
        self.rendered_width.set(client_size(preview).0);
        self.scroll_range[1].set(None);
        if keep_scroll {
            set_scroll_pos(preview, previous);
        }
        self.refresh_scrollbar();
    }

    unsafe fn show_preview(&self) {
        if self.closing.get() || read_text(self.edit.get()).trim().is_empty() {
            return;
        }
        let was_preview = self.preview_mode.replace(true);
        self.render_preview(was_preview);
        if !was_preview {
            set_scroll_pos(self.preview.get(), 0);
            ShowWindow(self.preview.get(), SW_SHOW);
            ShowWindow(self.edit.get(), SW_HIDE);
            // 숨긴 편집 칸에 포커스가 남으면 보이지 않는 곳에 입력된다.
            if GetFocus() == self.edit.get() {
                SetFocus(self.hwnd.get());
            }
            self.refresh_scrollbar();
        }
    }

    unsafe fn show_editor(&self) {
        self.preview_mode.set(false);
        ShowWindow(self.edit.get(), SW_SHOW);
        ShowWindow(self.preview.get(), SW_HIDE);
        SetFocus(self.edit.get());
        self.refresh_scrollbar();
    }

    /// 파일을 복사하지 않고 원래 위치를 가리키는 Markdown 이미지를 넣는다(Qt `insert_image_references`).
    unsafe fn insert_images(&self, files: &[PathBuf], point: Option<POINTL>) {
        let edit = self.edit.get();
        let text = images::references(files, self.strings.image_alt);
        let position = match point {
            Some(point) => {
                let mut client = POINT { x: point.x, y: point.y };
                ScreenToClient(edit, &mut client);
                let local = POINTL { x: client.x, y: client.y };
                SendMessageW(edit, EM_CHARFROMPOS, 0, (&local as *const POINTL) as LPARAM)
            }
            None => {
                SendMessageW(edit, EM_SETSEL, 0, -1);
                let mut end = 0u32;
                SendMessageW(edit, EM_GETSEL, 0, (&mut end as *mut u32) as LPARAM);
                end as isize
            }
        };
        SendMessageW(edit, EM_SETSEL, position as usize, position);
        SendMessageW(edit, EM_REPLACESEL, 1, wide(text).as_ptr() as LPARAM);
        self.show_preview();
    }

    unsafe fn show_menu(&self, x: i32, y: i32) {
        let edit = self.edit.get();
        let (mut start, mut end) = (0u32, 0u32);
        SendMessageW(edit, EM_GETSEL, (&mut start as *mut u32) as usize, (&mut end as *mut u32) as LPARAM);
        let selected = start != end;
        let enabled = [
            SendMessageW(edit, EM_CANUNDO, 0, 0) != 0,
            SendMessageW(edit, EM_CANREDO, 0, 0) != 0,
            selected,
            selected,
            SendMessageW(edit, EM_CANPASTE, ole_callback::CF_UNICODETEXT as usize, 0) != 0,
            selected,
            GetWindowTextLengthW(edit) > 0,
        ];
        let menu = CreatePopupMenu();
        for (index, (label, enabled)) in self.strings.menu.iter().zip(enabled).enumerate() {
            if index == 2 || index == 6 {
                AppendMenuW(menu, MF_SEPARATOR, 0, null());
            }
            let flags = MF_STRING | if enabled { 0 } else { MF_GRAYED };
            AppendMenuW(menu, flags, MENU_UNDO + index, wide(label).as_ptr());
        }
        let command = TrackPopupMenu(menu, TPM_RETURNCMD | TPM_RIGHTBUTTON, x, y, 0, self.hwnd.get(), null()) as usize;
        DestroyMenu(menu);
        let message = match command {
            MENU_UNDO => EM_UNDO,
            MENU_REDO => EM_REDO,
            MENU_CUT => WM_CUT,
            MENU_COPY => WM_COPY,
            MENU_PASTE => {
                SendMessageW(edit, EM_PASTESPECIAL, ole_callback::CF_UNICODETEXT as usize, 0);
                return;
            }
            MENU_DELETE => WM_CLEAR,
            MENU_SELECT_ALL => {
                SendMessageW(edit, EM_SETSEL, 0, -1);
                return;
            }
            _ => return,
        };
        SendMessageW(edit, message, 0, 0);
    }

    unsafe fn scale_fonts(&self, dpi: u32) {
        let title = create_font(dpi, 9, FW_BOLD as i32);
        if title.is_null() {
            return;
        }
        SendMessageW(self.title_edit.get(), WM_SETFONT, title as usize, 0);
        let old = self.title_font.replace(title);
        if !old.is_null() {
            DeleteObject(old);
        }
        let dc = GetDC(self.hwnd.get());
        let previous = SelectObject(dc, title);
        let mut metrics = std::mem::zeroed::<TEXTMETRICW>();
        GetTextMetricsW(dc, &mut metrics);
        SelectObject(dc, previous);
        ReleaseDC(self.hwnd.get(), dc);
        self.title_line.set(metrics.tmHeight);
    }

    fn range_cell(&self, view: HWND) -> Option<&Cell<Option<i32>>> {
        if view == self.edit.get() {
            Some(&self.scroll_range[0])
        } else if view == self.preview.get() {
            Some(&self.scroll_range[1])
        } else {
            None
        }
    }

    fn invalidate_ranges(&self) {
        for cell in &self.scroll_range {
            cell.set(None);
        }
    }

    /// 문서 끝 줄까지 보이게 하는 최대 스크롤 위치.
    ///
    /// EN_REQUESTRESIZE의 높이는 긴 문서에서 실제보다 작게 나와(80줄에서 약 60%) 쓰지 않는다.
    /// EM_SETSCROLLPOS로 끝까지 밀어 재는 방법은 화면을 다시 그려야 하고 세 줄짜리 글에도 0보다
    /// 큰 값을 돌려줬다(2026-11-18 스모크). 그래서 문서 끝 위치에 마지막 줄 높이와 아래 여백을 더한다.
    unsafe fn scroll_max(&self) -> i32 {
        let view = self.view();
        let Some(cell) = self.range_cell(view) else { return 0 };
        if let Some(max) = cell.get() {
            return max;
        }
        let hwnd = self.hwnd.get();
        let length = TextLength { flags: GTL_PRECISE | GTL_NUMCHARS, codepage: 1200 };
        let count = SendMessageW(view, EM_GETTEXTLENGTHEX, (&length as *const TextLength) as usize, 0);
        let end = char_pos(view, count);
        let last_line = if view == self.edit.get() {
            // 일반 텍스트 칸은 모든 줄 높이가 같다.
            if SendMessageW(view, EM_GETLINECOUNT, 0, 0) >= 2 {
                char_pos(view, SendMessageW(view, EM_LINEINDEX, 1, 0)).y - char_pos(view, 0).y
            } else {
                0
            }
        } else {
            // 보기 RTF 끝에는 1pt 빈 문단을 붙여 마지막 줄 높이를 고정한다(`render_preview`).
            dip(hwnd, 2)
        };
        let (_, height) = client_size(view);
        let max = (end.y + scroll_pos(view).y + last_line + dip(hwnd, DOC_MARGIN) - height).max(0);
        cell.set(Some(max));
        max
    }

    /// 표시할 스크롤바 모양. 내용이 넘치지 않으면 `None`.
    unsafe fn scroll_geometry(&self) -> Option<ScrollGeometry> {
        let hwnd = self.hwnd.get();
        let max = self.scroll_max();
        if max <= 0 {
            return None;
        }
        let (width, height) = client_size(hwnd);
        // Qt QSS `padding: 10px` 안쪽에 붙는 세로 막대와 같은 자리.
        let padding = dip(hwnd, FRAME_PADDING);
        let column = RECT {
            left: width - padding - dip(hwnd, SCROLL_WIDTH),
            top: dip(hwnd, HEADER) + padding,
            right: width - padding,
            bottom: height - padding,
        };
        let arrow = dip(hwnd, SCROLL_ARROW);
        let up = RECT { bottom: column.top + arrow, ..column };
        let down = RECT { top: column.bottom - arrow, ..column };
        let groove = (up.bottom, down.top);
        let length = (groove.1 - groove.0).max(1);
        let (_, view_height) = client_size(self.view());
        let content = view_height + max;
        let handle_length = (length * view_height / content.max(1)).max(dip(hwnd, SCROLL_HANDLE_MIN)).min(length);
        let position = scroll_pos(self.view()).y.clamp(0, max);
        let top = groove.0 + (length - handle_length) * position / max;
        let handle = RECT {
            left: column.left + dip(hwnd, 3),
            top: top + dip(hwnd, 1),
            right: column.right - dip(hwnd, 3),
            bottom: top + handle_length - dip(hwnd, 1),
        };
        Some(ScrollGeometry { column, up, down, handle, groove, max })
    }

    /// Rich Edit는 마지막 줄이 맨 위에 올 때까지 더 내려가게 두지만 Qt 메모는 내용 끝에서 멈춘다.
    unsafe fn clamp_scroll(&self) {
        let view = self.view();
        let max = self.scroll_max();
        if scroll_pos(view).y > max {
            set_scroll_pos(view, max);
        }
    }

    unsafe fn refresh_scrollbar(&self) {
        let hwnd = self.hwnd.get();
        if hwnd.is_null() || self.closing.get() {
            return;
        }
        let geometry = self.scroll_geometry();
        if geometry.is_some() != self.bar_visible.get() {
            self.layout(true);
        }
        let previous = self.drawn_bar.replace(geometry);
        if previous.map(|bar| bar.key()) != geometry.map(|bar| bar.key()) {
            for bar in [previous, geometry].into_iter().flatten() {
                InvalidateRect(hwnd, &bar.column, 0);
            }
        }
    }

    unsafe fn scroll_to_handle(&self, top: i32) {
        let Some(bar) = self.scroll_geometry() else { return };
        let handle_length = bar.handle.bottom - bar.handle.top + 2 * dip(self.hwnd.get(), 1);
        let travel = (bar.groove.1 - bar.groove.0 - handle_length).max(1);
        let position = ((top - bar.groove.0).clamp(0, travel) as i64 * bar.max as i64 / travel as i64) as i32;
        set_scroll_pos(self.view(), position);
        self.refresh_scrollbar();
    }

    unsafe fn layout(&self, force: bool) {
        let hwnd = self.hwnd.get();
        let (width, height) = client_size(hwnd);
        if self.size.replace((width, height)) == (width, height) && !force {
            return;
        }
        let header = dip(hwnd, HEADER);
        let padding = dip(hwnd, FRAME_PADDING);
        let margin = dip(hwnd, DOC_MARGIN);
        let close_size = dip(hwnd, 24);
        self.invalidate_ranges();
        let bar = self.scroll_max() > 0;
        self.bar_visible.set(bar);
        // Qt처럼 막대가 보이면 글 칸이 막대 폭만큼 좁아진다. 좁아지면 내용이 길어질 뿐이라 표시 여부가 오가지 않는다.
        let view_right = if bar { width - padding - dip(hwnd, SCROLL_WIDTH) } else { width - padding };
        let view_width = (view_right - padding).max(1);
        let view_height = (height - header - 2 * padding).max(1);
        let title_box = self.title_box();
        let line = self.title_line.get().max(1);
        let children = [
            (self.edit.get(), padding, header + padding, view_width, view_height),
            (self.preview.get(), padding, header + padding, view_width, view_height),
            (
                self.title_edit.get(),
                title_box.left + dip(hwnd, 6),
                title_box.top + (title_box.bottom - title_box.top - line) / 2,
                (title_box.right - title_box.left - dip(hwnd, 12)).max(1),
                line,
            ),
            (self.close.get(), width - close_size - dip(hwnd, 8), (header - close_size) / 2, close_size, close_size),
        ];
        let mut batch = BeginDeferWindowPos(children.len() as i32);
        for (child, x, y, w, h) in children {
            if !child.is_null() && !batch.is_null() {
                batch = DeferWindowPos(batch, child, null_mut(), x, y, w, h, SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOREDRAW);
            }
        }
        if !batch.is_null() {
            EndDeferWindowPos(batch);
        }
        let format = RECT { left: margin, top: margin, right: view_width - margin, bottom: view_height - margin };
        for view in [self.edit.get(), self.preview.get()] {
            SendMessageW(view, EM_SETRECT, 0, (&format as *const RECT) as LPARAM);
        }
        // 크기를 바꾼 뒤의 범위로 다시 잰다(위의 측정은 스크롤바 표시 여부 판단용).
        self.invalidate_ranges();
        let label = self.title_rect();
        let tool = tool_info(hwnd, 1, label, null_mut());
        SendMessageW(self.tooltip.get(), TTM_NEWTOOLRECTW, 0, (&tool as *const TTTOOLINFOW) as LPARAM);
        RedrawWindow(hwnd, null(), null_mut(), RDW_INVALIDATE | RDW_ALLCHILDREN);
        if self.preview_mode.get() && self.rendered_width.get() != view_width {
            SetTimer(hwnd, RENDER_TIMER, RENDER_DEBOUNCE_MS, None);
        }
    }

    /// 제목 글자가 놓이는 머리줄 가운데 칸. 닫기 버튼과 왼쪽 같은 폭의 빈 칸을 뺀다.
    unsafe fn title_rect(&self) -> RECT {
        let hwnd = self.hwnd.get();
        let (width, _) = client_size(hwnd);
        RECT { left: dip(hwnd, 38), top: dip(hwnd, 5), right: (width - dip(hwnd, 38)).max(dip(hwnd, 39)), bottom: dip(hwnd, HEADER - 5) }
    }

    /// 제목 입력란의 둥근 배경(Qt `padding: 2px 6px; border-radius: 5px`).
    unsafe fn title_box(&self) -> RECT {
        let hwnd = self.hwnd.get();
        let label = self.title_rect();
        let height = self.title_line.get() + dip(hwnd, 6);
        let top = (dip(hwnd, HEADER) - height) / 2;
        RECT { top, bottom: top + height, ..label }
    }

    unsafe fn draw_label(&self, dc: HDC, mut rect: RECT, text: &[u16]) {
        let font = self.title_font.get();
        let old = if font.is_null() { null_mut() } else { SelectObject(dc, font) };
        SetBkMode(dc, TRANSPARENT as i32);
        SetTextColor(dc, self.palette.ink);
        DrawTextW(dc, text.as_ptr(), -1, &mut rect, DT_CENTER | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS | DT_NOPREFIX);
        if !old.is_null() {
            SelectObject(dc, old);
        }
    }

    unsafe fn paint(&self, dc: HDC) {
        let hwnd = self.hwnd.get();
        let mut rect = std::mem::zeroed::<RECT>();
        GetClientRect(hwnd, &mut rect);
        FillRect(dc, &rect, self.brushes.body);
        let old_pen = SelectObject(dc, GetStockObject(NULL_PEN));
        if let Some(bar) = self.scroll_geometry() {
            FillRect(dc, &bar.column, self.brushes.track);
            let old_brush = SelectObject(dc, self.brushes.handle);
            for (area, up) in [(bar.up, true), (bar.down, false)] {
                let cx = (area.left + area.right) / 2;
                let cy = (area.top + area.bottom) / 2;
                let (half, tall) = (dip(hwnd, 4), dip(hwnd, 5));
                let (tip, base) = if up { (cy - tall / 2, cy + (tall + 1) / 2) } else { (cy + (tall + 1) / 2, cy - tall / 2) };
                let points = [POINT { x: cx - half, y: base }, POINT { x: cx + half, y: base }, POINT { x: cx, y: tip }];
                Polygon(dc, points.as_ptr(), 3);
            }
            let hover = self.scroll_hover.get() || self.scroll_drag.get().is_some();
            SelectObject(dc, if hover { self.brushes.handle_hover } else { self.brushes.handle });
            let radius = dip(hwnd, 10);
            RoundRect(dc, bar.handle.left, bar.handle.top, bar.handle.right + 1, bar.handle.bottom + 1, radius, radius);
            SelectObject(dc, old_brush);
        }
        let dot = dip(hwnd, 2);
        for row in 0..3 {
            for col in 0..=row {
                let x = rect.right - dip(hwnd, 13 - 3 * col);
                let y = rect.bottom - dip(hwnd, 13 - 3 * row);
                FillRect(dc, &RECT { left: x, top: y, right: x + dot, bottom: y + dot }, self.brushes.hover);
            }
        }
        rect.bottom = dip(hwnd, HEADER);
        FillRect(dc, &rect, self.brushes.header);
        if self.editing_title() {
            let bx = self.title_box();
            let old_brush = SelectObject(dc, self.brushes.hover);
            let radius = dip(hwnd, 10);
            RoundRect(dc, bx.left, bx.top, bx.right + 1, bx.bottom + 1, radius, radius);
            SelectObject(dc, old_brush);
        } else {
            self.draw_label(dc, self.title_rect(), &self.display_title.borrow());
        }
        SelectObject(dc, old_pen);
    }

    unsafe fn draw_close(&self, item: &DRAWITEMSTRUCT) {
        let dc = item.hDC;
        FillRect(dc, &item.rcItem, self.brushes.header);
        if self.close_hover.get() || item.itemState & ODS_SELECTED != 0 {
            let old_pen = SelectObject(dc, GetStockObject(NULL_PEN));
            let old_brush = SelectObject(dc, self.brushes.hover);
            let radius = dip(self.hwnd.get(), 10);
            let r = item.rcItem;
            RoundRect(dc, r.left, r.top, r.right + 1, r.bottom + 1, radius, radius);
            SelectObject(dc, old_brush);
            SelectObject(dc, old_pen);
        }
        self.draw_label(dc, item.rcItem, &['x' as u16, 0]);
        if item.itemState & ODS_FOCUS != 0 && item.itemState & 0x0200 == 0 {
            // ODS_NOFOCUSRECT가 아니면 키보드로 이동했을 때만 초점 표시가 그려진다.
            DrawFocusRect(dc, &item.rcItem);
        }
    }

    /// 머리줄은 HTCAPTION이라 도움말 창이 마우스 이동을 직접 보지 못하므로 전달한다.
    unsafe fn relay_tooltip(&self, x: i32, y: i32) {
        let hwnd = self.hwnd.get();
        let message = MSG {
            hwnd,
            message: WM_MOUSEMOVE,
            wParam: 0,
            lParam: ((y as u16 as isize) << 16) | x as u16 as isize,
            time: 0,
            pt: POINT { x: 0, y: 0 },
        };
        SendMessageW(self.tooltip.get(), TTM_RELAYEVENT, 0, (&message as *const MSG) as LPARAM);
    }

    unsafe fn track_leave(&self, frame: bool) {
        let flag = if frame { &self.tracking_frame } else { &self.tracking_client };
        if flag.replace(true) {
            return;
        }
        let mut track = TRACKMOUSEEVENT {
            cbSize: std::mem::size_of::<TRACKMOUSEEVENT>() as u32,
            dwFlags: TME_LEAVE | if frame { TME_NONCLIENT } else { 0 },
            hwndTrack: self.hwnd.get(),
            dwHoverTime: 0,
        };
        TrackMouseEvent(&mut track);
    }

    unsafe fn scroll_press(&self, x: i32, y: i32) -> bool {
        let Some(bar) = self.scroll_geometry() else { return false };
        if !contains(&bar.column, x, y) {
            return false;
        }
        let view = self.view();
        if contains(&bar.up, x, y) {
            SendMessageW(view, EM_SCROLL, SB_LINEUP as usize, 0);
        } else if contains(&bar.down, x, y) {
            SendMessageW(view, EM_SCROLL, SB_LINEDOWN as usize, 0);
            self.clamp_scroll();
        } else if y < bar.handle.top {
            SendMessageW(view, EM_SCROLL, SB_PAGEUP as usize, 0);
        } else if y >= bar.handle.bottom {
            SendMessageW(view, EM_SCROLL, SB_PAGEDOWN as usize, 0);
            self.clamp_scroll();
        } else {
            self.scroll_drag.set(Some(y - bar.handle.top + dip(self.hwnd.get(), 1)));
            SetCapture(self.hwnd.get());
        }
        self.refresh_scrollbar();
        true
    }

    unsafe fn scroll_hover_at(&self, x: i32, y: i32) {
        let hover = self.scroll_geometry().is_some_and(|bar| contains(&bar.handle, x, y));
        if self.scroll_hover.replace(hover) != hover {
            if let Some(bar) = self.scroll_geometry() {
                InvalidateRect(self.hwnd.get(), &bar.column, 0);
            }
        }
    }

    unsafe fn close_now(&self) {
        let hwnd = self.hwnd.get();
        self.finish_title();
        match self.save_now() {
            Ok(()) => {
                self.closing.set(true);
                DestroyWindow(hwnd);
            }
            Err(error) => {
                MessageBoxW(hwnd, wide(error.to_string()).as_ptr(), self.title.as_ptr(), MB_ICONERROR);
            }
        }
    }
}

unsafe fn tool_info(hwnd: HWND, id: usize, rect: RECT, text: *mut u16) -> TTTOOLINFOW {
    let mut tool: TTTOOLINFOW = std::mem::zeroed();
    // comctl32 v5(매니페스트 없음)는 lpReserved가 없는 V2 크기만 받는다.
    tool.cbSize = std::mem::offset_of!(TTTOOLINFOW, lpReserved) as u32;
    tool.hwnd = hwnd;
    tool.uId = id;
    tool.rect = rect;
    tool.lpszText = text;
    tool
}

unsafe extern "system" fn memo_child_proc(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM, kind: usize, data: usize) -> LRESULT {
    let memo = &*(data as *const Memo);
    match (kind, msg) {
        (2, WM_KEYDOWN) if w == VK_RETURN as usize => {
            memo.finish_title();
            SetFocus(memo.hwnd.get());
            return 0;
        }
        (2, WM_KEYDOWN) if w == VK_ESCAPE as usize => {
            memo.finish_title();
            SetFocus(memo.hwnd.get());
            return 0;
        }
        (2, WM_CHAR) if w == 13 || w == 27 => return 0,
        (3, WM_LBUTTONDOWN | WM_RBUTTONDOWN) => {
            memo.show_editor();
            return 0;
        }
        (3, WM_SETCURSOR) => {
            SetCursor(LoadCursorW(null_mut(), IDC_HAND));
            return 1;
        }
        (4, WM_KEYDOWN) if formatting_shortcut(w) => {
            memo.swallow_char.set(true);
            return 0;
        }
        (4, WM_CHAR) if memo.swallow_char.replace(false) => return 0,
        // 서식 모드의 Shift+Enter는 문단 안 줄바꿈(U+000B)을 넣어 원문에 섞이므로 일반 줄바꿈으로 바꾼다.
        (4, WM_KEYDOWN) if w == VK_RETURN as usize && key_down(VK_SHIFT) => {
            SendMessageW(hwnd, EM_REPLACESEL, 1, wide("\r").as_ptr() as LPARAM);
            memo.swallow_char.set(true);
            return 0;
        }
        (4, WM_KEYDOWN) if w == VK_ESCAPE as usize => {
            memo.show_preview();
            return 0;
        }
        (4, WM_RBUTTONUP) => {
            let mut point = POINT { x: mouse_coords(l).0, y: mouse_coords(l).1 };
            ClientToScreen(hwnd, &mut point);
            memo.show_menu(point.x, point.y);
            return 0;
        }
        (4, WM_CONTEXTMENU) => {
            let (mut x, mut y) = mouse_coords(l);
            if l == -1 {
                // 키보드 메뉴 키: 캐럿 위치에 띄운다.
                let mut caret = POINT { x: 0, y: 0 };
                GetCaretPos(&mut caret);
                ClientToScreen(hwnd, &mut caret);
                (x, y) = (caret.x, caret.y + dip(hwnd, 16));
            }
            memo.show_menu(x, y);
            return 0;
        }
        (3 | 4, WM_MOUSEWHEEL) => {
            let delta = memo.wheel_delta.get() + ((w >> 16) as i16) as i32;
            memo.wheel_delta.set(delta % 120);
            let notches = delta / 120;
            if notches != 0 {
                SendMessageW(hwnd, EM_LINESCROLL, 0, (-3 * notches) as LPARAM);
                memo.clamp_scroll();
                memo.refresh_scrollbar();
            }
            return 0;
        }
        (5, WM_MOUSEMOVE) => {
            if !memo.close_hover.replace(true) {
                let mut track = TRACKMOUSEEVENT {
                    cbSize: std::mem::size_of::<TRACKMOUSEEVENT>() as u32,
                    dwFlags: TME_LEAVE,
                    hwndTrack: hwnd,
                    dwHoverTime: 0,
                };
                TrackMouseEvent(&mut track);
                InvalidateRect(hwnd, null(), 0);
            }
        }
        (5, WM_MOUSELEAVE) => {
            memo.close_hover.set(false);
            InvalidateRect(hwnd, null(), 0);
        }
        _ => {}
    }
    DefSubclassProc(hwnd, msg, w, l)
}

unsafe fn key_down(key: VIRTUAL_KEY) -> bool {
    GetKeyState(key as i32) < 0
}

/// 서식 모드 Rich Edit의 Ctrl 단축키(굵게·정렬·줄 간격·글자 크기 등)는 원문에 남지 않는 서식만 바꾸므로 막는다.
/// 편집에 필요한 단축키만 허용하고, AltGr(Ctrl+Alt) 입력은 건드리지 않는다.
unsafe fn formatting_shortcut(key: WPARAM) -> bool {
    if !key_down(VK_CONTROL) || key_down(VK_MENU) {
        return false;
    }
    let key = key as u16;
    let printable = (0x30..=0x5a).contains(&key) || (0xba..=0xe2).contains(&key);
    printable && !b"ACVXYZ".contains(&(key as u8))
}

unsafe fn create_font(dpi: u32, points: i32, weight: i32) -> HFONT {
    CreateFontW(-(points * dpi as i32 / 72), 0, 0, 0, weight, 0, 0, 0, DEFAULT_CHARSET as u32, 0, 0, 0, 0, wide(BODY_FONT).as_ptr())
}

unsafe fn hit_test(hwnd: HWND, point: LPARAM) -> LRESULT {
    let mut rect = std::mem::zeroed::<RECT>();
    GetWindowRect(hwnd, &mut rect);
    let (x, y) = mouse_coords(point);
    let grip = dip(hwnd, 15);
    if x >= rect.right - grip && y >= rect.bottom - grip {
        return HTBOTTOMRIGHT as LRESULT;
    }
    let edge = dip(hwnd, 7);
    let left = x < rect.left + edge;
    let right = x >= rect.right - edge;
    let top = y < rect.top + edge;
    let bottom = y >= rect.bottom - edge;
    (match (left, right, top, bottom) {
        (true, _, true, _) => HTTOPLEFT,
        (_, true, true, _) => HTTOPRIGHT,
        (true, _, _, true) => HTBOTTOMLEFT,
        (_, true, _, true) => HTBOTTOMRIGHT,
        (true, _, _, _) => HTLEFT,
        (_, true, _, _) => HTRIGHT,
        (_, _, true, _) => HTTOP,
        (_, _, _, true) => HTBOTTOM,
        _ if y < rect.top + dip(hwnd, HEADER) => HTCAPTION,
        _ => HTCLIENT,
    }) as LRESULT
}

unsafe fn screen_to_client(hwnd: HWND, l: LPARAM) -> (i32, i32) {
    let (x, y) = mouse_coords(l);
    let mut point = POINT { x, y };
    ScreenToClient(hwnd, &mut point);
    (point.x, point.y)
}

unsafe extern "system" fn window_proc(hwnd: HWND, msg: u32, w: WPARAM, l: LPARAM) -> LRESULT {
    if msg == WM_NCCREATE {
        let create = &*(l as *const CREATESTRUCTW);
        SetWindowLongPtrW(hwnd, GWLP_USERDATA, create.lpCreateParams as isize);
        return DefWindowProcW(hwnd, msg, w, l);
    }
    let ptr = GetWindowLongPtrW(hwnd, GWLP_USERDATA) as *const Memo;
    let Some(memo) = ptr.as_ref() else {
        return DefWindowProcW(hwnd, msg, w, l);
    };
    match msg {
        WM_NCCALCSIZE => return 0,
        WM_NCHITTEST => return hit_test(hwnd, l),
        WM_SETCURSOR => {
            let hit = l as u16 as u32;
            let cursor = match hit {
                HTLEFT | HTRIGHT => IDC_SIZEWE,
                HTTOP | HTBOTTOM => IDC_SIZENS,
                HTTOPLEFT | HTBOTTOMRIGHT => IDC_SIZENWSE,
                HTTOPRIGHT | HTBOTTOMLEFT => IDC_SIZENESW,
                HTCAPTION if !memo.editing_title() => {
                    let mut point = POINT { x: 0, y: 0 };
                    GetCursorPos(&mut point);
                    ScreenToClient(hwnd, &mut point);
                    if !contains(&memo.title_rect(), point.x, point.y) {
                        return DefWindowProcW(hwnd, msg, w, l);
                    }
                    IDC_HAND
                }
                _ => return DefWindowProcW(hwnd, msg, w, l),
            };
            SetCursor(LoadCursorW(null_mut(), cursor));
            return 1;
        }
        WM_NCLBUTTONDBLCLK if w == HTCAPTION as usize => {
            let (x, y) = screen_to_client(hwnd, l);
            if contains(&memo.title_rect(), x, y) {
                memo.edit_title();
            }
        }
        WM_NCMOUSEMOVE => {
            let (x, y) = screen_to_client(hwnd, l);
            memo.relay_tooltip(x, y);
            memo.track_leave(true);
            return DefWindowProcW(hwnd, msg, w, l);
        }
        WM_NCMOUSELEAVE => {
            memo.tracking_frame.set(false);
            SendMessageW(memo.tooltip.get(), TTM_POP, 0, 0);
        }
        WM_NCLBUTTONDOWN if (HTLEFT..=HTBOTTOMRIGHT).contains(&(w as u32)) => {
            let mut rect = std::mem::zeroed::<RECT>();
            GetWindowRect(hwnd, &mut rect);
            let (x, y) = mouse_coords(l);
            memo.drag.set(Some(Drag { edge: w as u32, rect, x, y }));
            SetCapture(hwnd);
        }
        WM_LBUTTONDOWN => {
            let (x, y) = mouse_coords(l);
            memo.scroll_press(x, y);
        }
        WM_MOUSEMOVE => {
            let (x, y) = mouse_coords(l);
            if let Some(drag) = memo.drag.get() {
                let mut cursor = std::mem::zeroed();
                GetCursorPos(&mut cursor);
                let mut rect = drag.rect;
                let dx = cursor.x - drag.x;
                let dy = cursor.y - drag.y;
                let (min_w, min_h) = (dip(hwnd, MIN_SIZE.0), dip(hwnd, MIN_SIZE.1));
                if [HTLEFT, HTTOPLEFT, HTBOTTOMLEFT].contains(&drag.edge) {
                    rect.left = (rect.left + dx).min(rect.right - min_w);
                }
                if [HTRIGHT, HTTOPRIGHT, HTBOTTOMRIGHT].contains(&drag.edge) {
                    rect.right = (rect.right + dx).max(rect.left + min_w);
                }
                if [HTTOP, HTTOPLEFT, HTTOPRIGHT].contains(&drag.edge) {
                    rect.top = (rect.top + dy).min(rect.bottom - min_h);
                }
                if [HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT].contains(&drag.edge) {
                    rect.bottom = (rect.bottom + dy).max(rect.top + min_h);
                }
                SetWindowPos(hwnd, null_mut(), rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top, SWP_NOZORDER | SWP_NOACTIVATE);
            } else if let Some(offset) = memo.scroll_drag.get() {
                memo.scroll_to_handle(y - offset);
            } else {
                memo.relay_tooltip(x, y);
                memo.scroll_hover_at(x, y);
                memo.track_leave(false);
            }
        }
        WM_MOUSELEAVE => {
            memo.tracking_client.set(false);
            memo.scroll_hover_at(-1, -1);
        }
        WM_LBUTTONUP if memo.drag.get().is_some() || memo.scroll_drag.get().is_some() => {
            ReleaseCapture();
            memo.finish_resize();
        }
        WM_CAPTURECHANGED => {
            memo.finish_resize();
            if memo.scroll_drag.take().is_some() {
                memo.refresh_scrollbar();
                InvalidateRect(hwnd, null(), 0);
            }
        }
        WM_MOUSEWHEEL => return SendMessageW(memo.view(), msg, w, l),
        WM_GETMINMAXINFO => {
            let info = &mut *(l as *mut MINMAXINFO);
            info.ptMinTrackSize.x = dip(hwnd, MIN_SIZE.0);
            info.ptMinTrackSize.y = dip(hwnd, MIN_SIZE.1);
        }
        WM_COMMAND if w & 0xffff == CLOSE_ID && l as HWND == memo.close.get() => {
            PostMessageW(hwnd, WM_CLOSE, 0, 0);
        }
        WM_COMMAND if l as HWND == memo.title_edit.get() && w >> 16 == EN_KILLFOCUS as usize => memo.finish_title(),
        WM_COMMAND if l as HWND == memo.edit.get() => match (w >> 16) as u32 {
            EN_CHANGE => {
                memo.queue_save();
                if memo.preview_mode.get() {
                    memo.render_preview(true);
                }
            }
            // 기존 메모: 편집 칸에서 포커스가 빠지면 내용이 있을 때 보기로 돌아간다.
            EN_KILLFOCUS if !memo.closing.get() && memo.ready.get() && IsWindowVisible(hwnd) != 0 => memo.show_preview(),
            EN_UPDATE => memo.refresh_scrollbar(),
            _ => {}
        },
        WM_COMMAND if l as HWND == memo.preview.get() && w >> 16 == EN_UPDATE as usize => memo.refresh_scrollbar(),
        WM_NOTIFY => {
            let header = &*(l as *const NMHDR);
            match header.code {
                // 높이 값은 부정확하지만 내용 높이가 바뀌었다는 신호로는 믿을 수 있다.
                EN_REQUESTRESIZE => {
                    if let Some(cell) = memo.range_cell(header.hwndFrom) {
                        cell.set(None);
                    }
                    memo.refresh_scrollbar();
                }
                EN_SELCHANGE => memo.refresh_scrollbar(),
                _ => return DefWindowProcW(hwnd, msg, w, l),
            }
        }
        WM_TIMER if w == SAVE_TIMER => {
            if let Err(error) = memo.save_now() {
                // 다음 변경이나 닫기에서 다시 시도한다. 닫기 실패는 대화상자로 알린다.
                eprintln!("Test memo autosave: {error}");
            }
        }
        WM_TIMER if w == RENDER_TIMER => {
            KillTimer(hwnd, RENDER_TIMER);
            if memo.preview_mode.get() {
                memo.render_preview(true);
            }
        }
        WM_TIMER if w == CORNER_RESIZE_TIMER => {
            KillTimer(hwnd, CORNER_RESIZE_TIMER);
            if memo.drag.get().is_none() {
                if let Some(corners) = memo.corners.get() {
                    corners.resume(hwnd, memo.palette);
                }
            }
        }
        WM_WINDOWPOSCHANGING => {
            let result = DefWindowProcW(hwnd, msg, w, l);
            let position = &mut *(l as *mut WINDOWPOS);
            if let Some(corners) = memo.corners.get() {
                if corners.suspend_for_resize(hwnd, position) {
                    // Discard client pixels copied from the old size. Paint once the window
                    // region and resized child controls both match the new bounds.
                    position.flags |= SWP_NOCOPYBITS | SWP_NOREDRAW;
                    if memo.drag.get().is_none() {
                        SetTimer(hwnd, CORNER_RESIZE_TIMER, CORNER_RESIZE_IDLE_MS, None);
                    }
                }
            }
            return result;
        }
        WM_WINDOWPOSCHANGED => {
            let flags = (*(l as *const WINDOWPOS)).flags;
            if let Some(corners) = memo.corners.get() {
                corners.sync(hwnd, memo.palette);
            }
            let result = DefWindowProcW(hwnd, msg, w, l);
            if flags & (SWP_NOSIZE | SWP_NOCOPYBITS | SWP_NOREDRAW) == (SWP_NOCOPYBITS | SWP_NOREDRAW) {
                RedrawWindow(hwnd, null(), null_mut(), RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW);
            }
            return result;
        }
        WM_MOVE => memo.queue_save(),
        WM_SIZE if w != SIZE_MINIMIZED as usize && !memo.edit.get().is_null() => {
            memo.layout(false);
            memo.refresh_scrollbar();
            memo.queue_save();
        }
        WM_ERASEBKGND => return 1,
        WM_PAINT => {
            let mut paint = std::mem::zeroed();
            let dc = BeginPaint(hwnd, &mut paint);
            memo.paint(dc);
            EndPaint(hwnd, &paint);
        }
        WM_CTLCOLOREDIT => {
            let dc = w as HDC;
            SetTextColor(dc, memo.palette.ink);
            if l as HWND == memo.title_edit.get() {
                SetBkColor(dc, memo.palette.hover);
                return memo.brushes.hover as LRESULT;
            }
            SetBkColor(dc, memo.palette.background);
            return memo.brushes.body as LRESULT;
        }
        WM_DRAWITEM if w == CLOSE_ID => {
            memo.draw_close(&*(l as *const DRAWITEMSTRUCT));
            return 1;
        }
        WM_SETFOCUS if !memo.edit.get().is_null() => {
            if !memo.preview_mode.get() && !memo.editing_title() {
                SetFocus(memo.edit.get());
            }
        }
        WM_DPICHANGED => {
            let rect = &*(l as *const RECT);
            memo.scale_fonts(w as u16 as u32);
            SetWindowPos(hwnd, null_mut(), rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top, SWP_NOZORDER | SWP_NOACTIVATE);
            memo.layout(true);
            if let Some(corners) = memo.corners.get() {
                corners.sync(hwnd, memo.palette);
            }
        }
        WM_QUERYENDSESSION => {
            memo.finish_title();
            // 저장하지 못한 채 종료에 동의하면 편집 내용이 사라진다. 종료를 보류하고 이유를 보여 준다.
            return match memo.save_now() {
                Ok(()) => {
                    ShutdownBlockReasonDestroy(hwnd);
                    1
                }
                Err(error) => {
                    eprintln!("Test memo session-end save: {error}");
                    ShutdownBlockReasonCreate(hwnd, wide(memo.strings.save_blocked_shutdown).as_ptr());
                    0
                }
            };
        }
        WM_ENDSESSION if w != 0 => {
            if let Err(error) = memo.save_now() {
                eprintln!("Test memo session-end save: {error}");
            }
        }
        WM_CLOSE => memo.close_now(),
        WM_DESTROY => {
            memo.closing.set(true);
            KillTimer(hwnd, SAVE_TIMER);
            KillTimer(hwnd, RENDER_TIMER);
            KillTimer(hwnd, CORNER_RESIZE_TIMER);
            drop::revoke(memo.edit.get());
            drop::revoke(memo.preview.get());
            PostQuitMessage(0);
        }
        _ => return DefWindowProcW(hwnd, msg, w, l),
    }
    0
}

/// 저장된 위치의 머리줄이 어느 모니터에도 보이지 않으면 기본 위치를 쓴다.
unsafe fn restored_rect(saved: Option<Placement>) -> Option<RECT> {
    let saved = saved?;
    let probe = POINT { x: saved.x + saved.width / 2, y: saved.y + saved.height.min(HEADER) / 2 };
    let monitor = MonitorFromPoint(probe, MONITOR_DEFAULTTONULL);
    if monitor.is_null() {
        return None;
    }
    let (mut dpi, mut _dpi_y) = (96u32, 96u32);
    GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, &mut dpi, &mut _dpi_y);
    let scale = |value: i32| (value as i64 * dpi as i64 / saved.dpi as i64) as i32;
    let width = scale(saved.width).max(MIN_SIZE.0 * dpi as i32 / 96);
    let height = scale(saved.height).max(MIN_SIZE.1 * dpi as i32 / 96);
    Some(RECT { left: saved.x, top: saved.y, right: saved.x + width, bottom: saved.y + height })
}

unsafe fn create_child(parent: HWND, class: &str, text: &str, style: u32, id: usize) -> io::Result<HWND> {
    let child = CreateWindowExW(
        0,
        wide(class).as_ptr(),
        wide(text).as_ptr(),
        WS_CHILD | style,
        0,
        0,
        0,
        0,
        parent,
        id as HMENU,
        GetModuleHandleW(null()),
        null(),
    );
    if child.is_null() { Err(io::Error::last_os_error()) } else { Ok(child) }
}

unsafe fn show_memo(memo: &Memo, class: &[u16]) -> io::Result<()> {
    let text = store::load_text(&memo.paths.body)?;
    let saved_title = store::clean_title(&store::load_text(&memo.paths.title)?);
    let saved_placement = store::load_placement(&memo.paths.window);
    let instance = GetModuleHandleW(null());
    let info = WNDCLASSW {
        style: CS_DBLCLKS,
        lpfnWndProc: Some(window_proc),
        hInstance: instance,
        hCursor: LoadCursorW(null_mut(), IDC_ARROW),
        lpszClassName: class.as_ptr(),
        ..std::mem::zeroed()
    };
    if RegisterClassW(&info) == 0 {
        return Err(io::Error::last_os_error());
    }
    let restored = restored_rect(saved_placement);
    let rect = restored.unwrap_or(RECT {
        left: DEFAULT_POS.0,
        top: DEFAULT_POS.1,
        right: DEFAULT_POS.0 + DEFAULT_SIZE.0,
        bottom: DEFAULT_POS.1 + DEFAULT_SIZE.1,
    });
    let hwnd = CreateWindowExW(
        WS_EX_APPWINDOW | WS_EX_COMPOSITED,
        class.as_ptr(),
        memo.title.as_ptr(),
        WS_POPUP | WS_SYSMENU | WS_MINIMIZEBOX | WS_CLIPCHILDREN,
        rect.left,
        rect.top,
        rect.right - rect.left,
        rect.bottom - rect.top,
        null_mut(),
        null_mut(),
        instance,
        (memo as *const Memo).cast(),
    );
    if hwnd.is_null() {
        return Err(io::Error::last_os_error());
    }
    memo.hwnd.set(hwnd);
    let result = build_children(memo, hwnd, &text, &saved_title, restored.is_some());
    if let Err(error) = result {
        memo.closing.set(true);
        DestroyWindow(hwnd);
        return Err(error);
    }
    *memo.last_saved.borrow_mut() = Some(Snapshot {
        body: text.replace("\r\n", "\n"),
        title: saved_title,
        placement: saved_placement.filter(|_| restored.is_some()),
    });
    ShowWindow(hwnd, SW_SHOWNORMAL);
    memo.ready.set(true);
    if text.trim().is_empty() {
        memo.show_editor();
    } else {
        memo.show_preview();
    }
    let mut msg: MSG = std::mem::zeroed();
    loop {
        match GetMessageW(&mut msg, null_mut(), 0, 0) {
            -1 => {
                let error = io::Error::last_os_error();
                memo.closing.set(true);
                DestroyWindow(hwnd);
                return Err(error);
            }
            0 => return Ok(()),
            _ => {
                TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
        }
    }
}

unsafe fn build_children(memo: &Memo, hwnd: HWND, text: &str, saved_title: &str, restored: bool) -> io::Result<()> {
    let rounded = DWMWCP_ROUND as u32;
    let result = DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE as u32, (&rounded as *const u32).cast(), std::mem::size_of::<u32>() as u32);
    if result >= 0 {
        let no_border = 0xffff_fffeu32;
        DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR as u32, (&no_border as *const u32).cast(), std::mem::size_of::<u32>() as u32);
    } else if let Some(frame) = corners::Corners::new(hwnd) {
        let _ = memo.corners.set(frame);
    }
    let view_style = ES_MULTILINE as u32 | ES_AUTOVSCROLL as u32;
    let edit = create_child(hwnd, "RICHEDIT50W", "", WS_VISIBLE | view_style | ES_WANTRETURN as u32, BODY_ID)?;
    let close = create_child(hwnd, "BUTTON", "x", WS_VISIBLE | BS_OWNERDRAW as u32, CLOSE_ID)?;
    let title = create_child(hwnd, "EDIT", saved_title, ES_CENTER as u32 | ES_AUTOHSCROLL as u32, 0)?;
    let preview = create_child(hwnd, "RICHEDIT50W", "", view_style | ES_READONLY as u32, PREVIEW_ID)?;
    ole_callback::install_preview(preview);
    ole_callback::install_editor(edit);
    memo.edit.set(edit);
    memo.close.set(close);
    memo.title_edit.set(title);
    memo.preview.set(preview);
    if !saved_title.is_empty() {
        *memo.display_title.borrow_mut() = wide(saved_title);
    }
    // 일반 텍스트 모드는 줄 간격 설정을 무시해(Qt 17px 대신 14px) 서식 모드로 둔다. 원문이 평문으로
    // 남도록 붙여넣기·끌어 놓기는 텍스트만 받고(ole_callback), 서식 단축키는 막는다(formatting_shortcut).
    SendMessageW(edit, EM_SETTEXTMODE, 2 | 8, 0); // TM_RICHTEXT | TM_MULTILEVELUNDO
    SendMessageW(edit, EM_SETEVENTMASK, 0, ENM_CHANGE | ENM_UPDATE | ENM_SELCHANGE | ENM_REQUESTRESIZE);
    SendMessageW(preview, EM_SETEVENTMASK, 0, ENM_UPDATE | ENM_SELCHANGE | ENM_REQUESTRESIZE);
    for control in [edit, preview] {
        SendMessageW(control, EM_SETBKGNDCOLOR, 0, memo.palette.background as LPARAM);
        setup_body_font(control, memo.palette.ink);
    }
    let data = (memo as *const Memo) as usize;
    for (control, kind) in [(title, 2), (preview, 3), (edit, 4), (close, 5)] {
        SetWindowSubclass(control, Some(memo_child_proc), kind, data);
    }
    SendMessageW(edit, EM_LIMITTEXT, 0, 0);
    stream_plain_text(edit, text);
    setup_paragraphs(edit);
    SendMessageW(edit, EM_SETSEL, 0, 0);
    let editor_drop: drop::DropCallback = Box::new(move |files, point| (*(data as *const Memo)).insert_images(files, Some(point)));
    let preview_drop: drop::DropCallback = Box::new(move |files, _| (*(data as *const Memo)).insert_images(files, None));
    drop::install(edit, images::is_supported_file, editor_drop);
    drop::install(preview, images::is_supported_file, preview_drop);

    let tooltip = CreateWindowExW(
        WS_EX_TOPMOST,
        TOOLTIPS_CLASSW,
        null(),
        WS_POPUP | TTS_ALWAYSTIP | TTS_NOPREFIX,
        CW_USEDEFAULT,
        CW_USEDEFAULT,
        CW_USEDEFAULT,
        CW_USEDEFAULT,
        hwnd,
        null_mut(),
        GetModuleHandleW(null()),
        null(),
    );
    memo.tooltip.set(tooltip);
    if !tooltip.is_null() {
        let mut title_tip = wide(memo.strings.title_tip);
        let label = tool_info(hwnd, 1, std::mem::zeroed(), title_tip.as_mut_ptr());
        SendMessageW(tooltip, TTM_ADDTOOLW, 0, (&label as *const TTTOOLINFOW) as LPARAM);
        let mut preview_tip = wide(memo.strings.preview_tip);
        let mut view = tool_info(hwnd, preview as usize, std::mem::zeroed(), preview_tip.as_mut_ptr());
        view.uFlags = TTF_IDISHWND | TTF_SUBCLASS;
        SendMessageW(tooltip, TTM_ADDTOOLW, 0, (&view as *const TTTOOLINFOW) as LPARAM);
    }

    memo.scale_fonts(GetDpiForWindow(hwnd));
    if !restored {
        SetWindowPos(
            hwnd,
            null_mut(),
            0,
            0,
            dip(hwnd, DEFAULT_SIZE.0),
            dip(hwnd, DEFAULT_SIZE.1),
            SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        );
    } else {
        SetWindowPos(hwnd, null_mut(), 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED);
    }
    memo.layout(true);
    Ok(())
}

fn main() {
    let mut args = std::env::args_os().skip(1);
    let (Some(path), Some(title)) = (args.next(), args.next()) else {
        return;
    };
    // 실행 인자 순서는 PROJECT §28. 빠진 값은 기본 라이트 메모 색을 쓴다.
    let palette = Palette {
        background: color(args.next(), 0xffffff),
        header: color(args.next(), 0xdce8eb),
        ink: color(args.next(), 0x122a31),
        hover: color(args.next(), 0xc9dce1),
        track: color(args.next(), 0xeef5f7),
        handle: color(args.next(), 0xa9bdc4),
        handle_hover: color(args.next(), 0x7f98a0),
        accent: color(args.next(), 0x2563eb),
    };
    let lang = args.next().and_then(|value| value.into_string().ok()).unwrap_or_default();
    let brushes = unsafe {
        Brushes {
            body: CreateSolidBrush(palette.background),
            header: CreateSolidBrush(palette.header),
            hover: CreateSolidBrush(palette.hover),
            track: CreateSolidBrush(palette.track),
            handle: CreateSolidBrush(palette.handle),
            handle_hover: CreateSolidBrush(palette.handle_hover),
        }
    };
    let memo = Memo {
        paths: Paths::new(PathBuf::from(path)),
        display_title: RefCell::new(wide("")),
        title: wide(title),
        strings: strings(&lang),
        palette,
        brushes,
        hwnd: Cell::new(null_mut()),
        edit: Cell::new(null_mut()),
        title_edit: Cell::new(null_mut()),
        preview: Cell::new(null_mut()),
        close: Cell::new(null_mut()),
        tooltip: Cell::new(null_mut()),
        corners: OnceCell::new(),
        drag: Cell::new(None),
        size: Cell::new((0, 0)),
        title_font: Cell::new(null_mut()),
        title_line: Cell::new(16),
        last_saved: RefCell::new(None),
        ready: Cell::new(false),
        closing: Cell::new(false),
        preview_mode: Cell::new(false),
        rendered_width: Cell::new(0),
        wheel_delta: Cell::new(0),
        close_hover: Cell::new(false),
        swallow_char: Cell::new(false),
        scroll_range: [Cell::new(None), Cell::new(None)],
        bar_visible: Cell::new(false),
        drawn_bar: Cell::new(None),
        scroll_drag: Cell::new(None),
        scroll_hover: Cell::new(false),
        tracking_client: Cell::new(false),
        tracking_frame: Cell::new(false),
    };
    let font_resource = unsafe {
        let mut count = 0;
        AddFontMemResourceEx(APP_FONT.as_ptr().cast(), APP_FONT.len() as u32, null(), std::ptr::addr_of_mut!(count))
    };
    let result = (|| unsafe {
        let class = memo_class(&memo.paths.body)?;
        if LoadLibraryW(wide("Msftedit.dll").as_ptr()).is_null() {
            std::process::exit(1);
        }
        SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
        let controls = INITCOMMONCONTROLSEX { dwSize: std::mem::size_of::<INITCOMMONCONTROLSEX>() as u32, dwICC: ICC_WIN95_CLASSES };
        InitCommonControlsEx(&controls);
        // Rich Edit는 OLE가 초기화된 스레드에서만 끌어 놓기 대상을 등록한다.
        let ole = OleInitialize(null());
        let mutex = CreateMutexW(null(), 0, class.as_ptr());
        let last_error = GetLastError();
        let result = if mutex.is_null() {
            Err(io::Error::from_raw_os_error(last_error as i32))
        } else {
            let result = if last_error == ERROR_ALREADY_EXISTS {
                let existing = FindWindowW(class.as_ptr(), null());
                if !existing.is_null() {
                    ShowWindow(existing, SW_RESTORE);
                    SetForegroundWindow(existing);
                }
                Ok(())
            } else {
                show_memo(&memo, &class)
            };
            CloseHandle(mutex);
            result
        };
        if ole >= 0 {
            OleUninitialize();
        }
        result
    })();
    unsafe {
        let b = &memo.brushes;
        for object in [memo.title_font.get(), b.body, b.header, b.hover, b.track, b.handle, b.handle_hover] {
            if !object.is_null() {
                DeleteObject(object);
            }
        }
        if !font_resource.is_null() {
            RemoveFontMemResourceEx(font_resource);
        }
        if let Err(error) = result {
            eprintln!("Test memo: {error}");
            MessageBoxW(null_mut(), wide(error.to_string()).as_ptr(), memo.title.as_ptr(), MB_ICONERROR);
            std::process::exit(1);
        }
    }
}

#[cfg(test)]
mod instance_tests;
