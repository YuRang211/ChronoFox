//! 메모에 끌어 놓은 로컬 이미지의 판독과 `file:` 주소 변환.
//!
//! 이 Windows의 Rich Edit는 RTF `\pngblip`·`\jpegblip`을 읽지 못하고(읽기가 그 자리에서 멈춘다)
//! `\dibitmap`만 표시한다. 그래서 Windows 기본 GDI+로 열어 표시 크기로 줄이고, 투명한 부분은
//! 메모 배경색과 합성한 24비트 DIB로 넘긴다. 파일은 복사하지 않고 원래 위치를 가리킨다(Qt 메모와 같음).

use std::{
    cell::RefCell,
    os::windows::ffi::OsStrExt,
    path::{Path, PathBuf},
    ptr::{null, null_mut},
    rc::Rc,
    time::SystemTime,
};
use windows_sys::Win32::Graphics::GdiPlus::{
    BitmapData, GdipBitmapLockBits, GdipBitmapUnlockBits, GdipCreateBitmapFromFile, GdipCreateBitmapFromScan0, GdipCreateImageAttributes,
    GdipDeleteGraphics, GdipDisposeImage, GdipDisposeImageAttributes, GdipDrawImageRectRectI, GdipGetImageGraphicsContext,
    GdipGetImageHeight, GdipGetImageWidth, GdipGraphicsClear, GdipSetImageAttributesWrapMode, GdipSetInterpolationMode,
    GdipSetPixelOffsetMode, GdiplusStartup, GdiplusStartupInput, GpBitmap, ImageLockModeRead, InterpolationModeHighQualityBicubic,
    PixelOffsetModeHalf, Rect, UnitPixel, WrapModeTileFlipXY, Ok as GDIP_OK,
};

/// 디코딩 전 파일 크기 상한. 표시용 DIB는 화면 폭으로 줄어 이보다 훨씬 작다.
const MAX_FILE_BYTES: u64 = 64 * 1024 * 1024;
const PIXEL_FORMAT_24BPP_RGB: i32 = 0x0002_1808;
const CACHE_ENTRIES: usize = 16;
const CACHE_BYTES: usize = 64 * 1024 * 1024;

#[derive(Clone, Debug)]
pub struct LoadedImage {
    /// 보기에 놓일 크기(논리 px).
    pub width: u32,
    pub height: u32,
    /// DIB 실제 픽셀 크기. 배율 125% 이상에서는 논리 크기보다 크다.
    pub pixel_width: u32,
    pub pixel_height: u32,
    /// BITMAPINFOHEADER + 아래에서 위로 쌓인 24비트 행.
    pub data: Rc<[u8]>,
}

/// GDI+가 읽을 수 있는 형식인지 앞부분으로만 판단한다(끌기 중 판단이 빨라야 한다).
pub fn sniff(bytes: &[u8]) -> bool {
    bytes.starts_with(b"\x89PNG\r\n\x1a\n")
        || bytes.starts_with(&[0xff, 0xd8, 0xff])
        || bytes.starts_with(b"BM")
        || bytes.starts_with(b"GIF87a")
        || bytes.starts_with(b"GIF89a")
        || bytes.starts_with(b"II*\0")
        || bytes.starts_with(b"MM\0*")
        || bytes.starts_with(&[0, 0, 1, 0])
}

pub fn is_supported_file(path: &Path) -> bool {
    let Ok(meta) = std::fs::metadata(path) else {
        return false;
    };
    if !meta.is_file() || meta.len() > MAX_FILE_BYTES {
        return false;
    }
    let mut head = [0u8; 8];
    use std::io::Read;
    std::fs::File::open(path).and_then(|mut file| file.read(&mut head)).is_ok_and(|read| sniff(&head[..read]))
}

thread_local! {
    static GDIPLUS: usize = unsafe {
        let input = GdiplusStartupInput { GdiplusVersion: 1, DebugEventCallback: 0, SuppressBackgroundThread: 0, SuppressExternalCodecs: 0 };
        let mut token = 0usize;
        // 프로세스가 끝날 때까지 쓰므로 GdiplusShutdown은 부르지 않는다.
        if GdiplusStartup(&mut token, &input, null_mut()) == GDIP_OK { token } else { 0 }
    };
    static CACHE: RefCell<Vec<(CacheKey, LoadedImage)>> = const { RefCell::new(Vec::new()) };
}

#[derive(Clone, PartialEq, Eq)]
struct CacheKey {
    path: PathBuf,
    modified: Option<SystemTime>,
    length: u64,
    max_width: u32,
    dpi: u32,
    background: u32,
}

/// Markdown 이미지 대상(`file:` 주소 또는 절대 경로)을 표시용 DIB로 읽는다. 원격·상대 경로는 읽지 않는다.
///
/// `max_width`는 논리 px(Qt 메모의 보기 폭 − 28), `background`는 COLORREF(0x00BBGGRR).
pub fn load(target: &str, max_width: u32, dpi: u32, background: u32) -> Option<LoadedImage> {
    let path = path_from_target(target)?;
    let meta = std::fs::metadata(&path).ok()?;
    if !meta.is_file() || meta.len() > MAX_FILE_BYTES {
        return None;
    }
    let key = CacheKey { path, modified: meta.modified().ok(), length: meta.len(), max_width, dpi, background };
    if let Some(hit) = CACHE.with(|cache| cache.borrow().iter().find(|(k, _)| *k == key).map(|(_, image)| image.clone())) {
        return Some(hit);
    }
    let image = unsafe { decode(&key.path, max_width.max(1), dpi.max(96), background)? };
    CACHE.with(|cache| store_in_cache(&mut cache.borrow_mut(), key, image.clone()));
    Some(image)
}

/// 창 폭을 끄는 동안 폭마다 큰 DIB가 쌓이지 않게 같은 그림은 최신 폭 하나만 남긴다.
fn store_in_cache(cache: &mut Vec<(CacheKey, LoadedImage)>, key: CacheKey, image: LoadedImage) {
    cache.retain(|(old, _)| {
        !(old.path == key.path && old.modified == key.modified && old.length == key.length && old.dpi == key.dpi && old.background == key.background)
    });
    if image.data.len() > CACHE_BYTES {
        return;
    }
    let mut used: usize = cache.iter().map(|(_, cached)| cached.data.len()).sum();
    while !cache.is_empty() && (cache.len() >= CACHE_ENTRIES || used + image.data.len() > CACHE_BYTES) {
        used -= cache.remove(0).1.data.len();
    }
    cache.push((key, image));
}

/// 표시 크기: 원본 크기를 넘지 않게 폭을 맞추고 비율을 지킨다(Qt `fit_preview_images`).
pub fn display_size(width: u32, height: u32, max_width: u32) -> (u32, u32) {
    let shown = width.min(max_width).max(1);
    let tall = ((height as u64 * shown as u64 + width as u64 / 2) / width.max(1) as u64).max(1) as u32;
    (shown, tall)
}

unsafe fn decode(path: &Path, max_width: u32, dpi: u32, background: u32) -> Option<LoadedImage> {
    if GDIPLUS.with(|token| *token) == 0 {
        return None;
    }
    let name: Vec<u16> = path.as_os_str().encode_wide().chain([0]).collect();
    let mut source = null_mut();
    if GdipCreateBitmapFromFile(name.as_ptr(), &mut source) != GDIP_OK {
        return None;
    }
    let result = render(source, max_width, dpi, background);
    GdipDisposeImage(source.cast());
    result
}

unsafe fn render(source: *mut GpBitmap, max_width: u32, dpi: u32, background: u32) -> Option<LoadedImage> {
    let (mut width, mut height) = (0u32, 0u32);
    GdipGetImageWidth(source.cast(), &mut width);
    GdipGetImageHeight(source.cast(), &mut height);
    if width == 0 || height == 0 {
        return None;
    }
    let (shown_w, shown_h) = display_size(width, height, max_width);
    // 고배율 화면에서는 논리 크기보다 촘촘하게 만들되 원본보다 키우지는 않는다.
    let pixel_w = ((shown_w as u64 * dpi as u64 + 48) / 96).min(width as u64).max(1) as i32;
    let pixel_h = ((shown_h as u64 * pixel_w as u64 + shown_w as u64 / 2) / shown_w as u64).max(1) as i32;
    let mut target = null_mut();
    if GdipCreateBitmapFromScan0(pixel_w, pixel_h, 0, PIXEL_FORMAT_24BPP_RGB, null(), &mut target) != GDIP_OK {
        return None;
    }
    let mut graphics = null_mut();
    let mut attributes = null_mut();
    let drawn = GdipGetImageGraphicsContext(target.cast(), &mut graphics) == GDIP_OK && {
        let (r, g, b) = (background & 0xff, (background >> 8) & 0xff, (background >> 16) & 0xff);
        GdipGraphicsClear(graphics, 0xff00_0000 | (r << 16) | (g << 8) | b);
        GdipSetInterpolationMode(graphics, InterpolationModeHighQualityBicubic);
        GdipSetPixelOffsetMode(graphics, PixelOffsetModeHalf);
        // 축소 시 가장자리에 바깥 투명색이 번지지 않게 한다.
        GdipCreateImageAttributes(&mut attributes);
        GdipSetImageAttributesWrapMode(attributes, WrapModeTileFlipXY, 0, 0);
        GdipDrawImageRectRectI(
            graphics,
            source.cast(),
            0,
            0,
            pixel_w,
            pixel_h,
            0,
            0,
            width as i32,
            height as i32,
            UnitPixel,
            attributes,
            0,
            null_mut(),
        ) == GDIP_OK
    };
    if !attributes.is_null() {
        GdipDisposeImageAttributes(attributes);
    }
    if !graphics.is_null() {
        GdipDeleteGraphics(graphics);
    }
    let result = if drawn { dib(target, pixel_w, pixel_h) } else { None };
    GdipDisposeImage(target.cast());
    result.map(|data| LoadedImage { width: shown_w, height: shown_h, pixel_width: pixel_w as u32, pixel_height: pixel_h as u32, data: data.into() })
}

unsafe fn dib(bitmap: *mut GpBitmap, width: i32, height: i32) -> Option<Vec<u8>> {
    let rect = Rect { X: 0, Y: 0, Width: width, Height: height };
    let mut locked: BitmapData = std::mem::zeroed();
    if GdipBitmapLockBits(bitmap, &rect, ImageLockModeRead as u32, PIXEL_FORMAT_24BPP_RGB, &mut locked) != GDIP_OK {
        return None;
    }
    let row = (width as usize * 3).div_ceil(4) * 4;
    let mut data = Vec::with_capacity(40 + row * height as usize);
    for value in [40u32, width as u32, height as u32] {
        data.extend(value.to_le_bytes());
    }
    data.extend(1u16.to_le_bytes());
    data.extend(24u16.to_le_bytes());
    data.extend([0u8; 24]);
    // DIB는 아래 행부터 쌓는다. GDI+ 잠금 버퍼는 위에서 아래(Stride>0)다.
    for y in (0..height as isize).rev() {
        let line = (locked.Scan0 as *const u8).offset(y * locked.Stride as isize);
        data.extend_from_slice(std::slice::from_raw_parts(line, width as usize * 3));
        data.resize(data.len() + row - width as usize * 3, 0);
    }
    GdipBitmapUnlockBits(bitmap, &mut locked);
    Some(data)
}

fn percent_decode(text: &str) -> Option<String> {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' {
            let hex = text.get(index + 1..index + 3)?;
            out.push(u8::from_str_radix(hex, 16).ok()?);
            index += 3;
        } else {
            out.push(bytes[index]);
            index += 1;
        }
    }
    String::from_utf8(out).ok()
}

fn is_drive_path(text: &str) -> bool {
    let bytes = text.as_bytes();
    bytes.len() >= 3 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' && (bytes[2] == b'\\' || bytes[2] == b'/')
}

pub fn path_from_target(target: &str) -> Option<PathBuf> {
    let target = target.trim();
    let lower = target.get(..5).map(str::to_ascii_lowercase);
    if lower.as_deref() == Some("file:") {
        let rest = percent_decode(&target[5..])?;
        let rest = rest.strip_prefix("//")?;
        // file:///C:/x → C:/x, file://server/share/x → \\server\share\x
        let path = match rest.strip_prefix('/') {
            Some(local) if is_drive_path(local) => local.to_string(),
            Some(_) => return None,
            None if rest.to_ascii_lowercase().starts_with("localhost/") => rest[10..].to_string(),
            None => format!("//{rest}"),
        };
        return Some(PathBuf::from(path.replace('/', "\\")));
    }
    (is_drive_path(target) || target.starts_with("\\\\")).then(|| PathBuf::from(target))
}

/// Qt `QUrl::fromLocalFile(...).toString(QUrl::FullyEncoded)`와 같은 모양의 주소.
pub fn file_uri(path: &Path) -> String {
    let text = path.to_string_lossy().replace('\\', "/");
    let (prefix, body) = match text.strip_prefix("//") {
        Some(unc) => ("file://", unc.to_string()),
        None => ("file:///", text),
    };
    let mut out = String::from(prefix);
    for byte in body.bytes() {
        if byte.is_ascii_alphanumeric() || b"-._~/:!$&'()*+,;=@".contains(&byte) {
            out.push(byte as char);
        } else {
            out.push_str(&format!("%{byte:02X}"));
        }
    }
    out
}

/// 끌어 놓은 파일들을 기존 메모와 같은 Markdown 이미지 문단으로 만든다(`insert_image_references`).
pub fn references(files: &[PathBuf], alt: &str) -> String {
    let lines: Vec<String> = files.iter().map(|path| format!("![{alt}](<{}>)", file_uri(path))).collect();
    format!("\r\n\r\n{}\r\n\r\n", lines.join("\r\n\r\n"))
}

#[cfg(test)]
mod tests {
    fn cache_key(name: &str, max_width: u32) -> CacheKey {
        CacheKey { path: PathBuf::from(name), modified: None, length: 1, max_width, dpi: 96, background: 0 }
    }

    fn picture(bytes: usize) -> LoadedImage {
        LoadedImage { width: 1, height: 1, pixel_width: 1, pixel_height: 1, data: vec![0; bytes].into() }
    }

    #[test]
    fn resizing_keeps_only_the_latest_width_of_an_image() {
        let mut cache = Vec::new();
        for width in [500, 650, 690] {
            store_in_cache(&mut cache, cache_key("a.png", width), picture(10));
        }
        store_in_cache(&mut cache, cache_key("b.png", 500), picture(10));
        let widths: Vec<_> = cache.iter().map(|(key, _)| (key.path.clone(), key.max_width)).collect();
        assert_eq!(widths, vec![(PathBuf::from("a.png"), 690), (PathBuf::from("b.png"), 500)]);
    }

    #[test]
    fn cache_evicts_oldest_images_over_the_byte_budget() {
        let mut cache = Vec::new();
        for name in ["a.png", "b.png", "c.png"] {
            store_in_cache(&mut cache, cache_key(name, 500), picture(CACHE_BYTES / 2));
        }
        let names: Vec<_> = cache.iter().map(|(key, _)| key.path.clone()).collect();
        assert_eq!(names, vec![PathBuf::from("b.png"), PathBuf::from("c.png")]);
    }

    #[test]
    fn image_larger_than_the_budget_is_not_retained() {
        let mut cache: Vec<(CacheKey, LoadedImage)> = Vec::new();
        store_in_cache(&mut cache, cache_key("a.png", 500), picture(10));
        store_in_cache(&mut cache, cache_key("huge.png", 500), picture(CACHE_BYTES + 1));
        assert_eq!(cache.len(), 1);
        assert_eq!(cache[0].0.path, PathBuf::from("a.png"));
    }

    use super::*;

    /// PIL로 만든 3×2 반투명 빨강(255,0,0,128) PNG.
    const PNG_3X2_HALF_RED: &str = "89504e470d0a1a0a0000000d49484452000000030000000208060000009d74661a0000001449444154789c63fccfc0d0c000054c3006880600243501830f2895080000000049454e44ae426082";

    fn hex(text: &str) -> Vec<u8> {
        (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap()).collect()
    }

    struct TempDir(PathBuf);
    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    fn temp(name: &str) -> TempDir {
        let dir = std::env::temp_dir().join(format!("cf-memo-img-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        TempDir(dir)
    }

    #[test]
    fn sniffs_formats_gdiplus_can_read() {
        for head in [&b"\x89PNG\r\n\x1a\n"[..], &[0xff, 0xd8, 0xff, 0xe0], b"BM\0\0", b"GIF89a", b"II*\0", &[0, 0, 1, 0]] {
            assert!(sniff(head), "{head:?}");
        }
        assert!(!sniff(b"RIFF\0\0\0\0WEBP"));
        assert!(!sniff(b"plain text"));
    }

    #[test]
    fn display_size_fits_width_without_upscaling() {
        assert_eq!(display_size(900, 300, 212), (212, 71));
        assert_eq!(display_size(100, 50, 212), (100, 50));
        assert_eq!(display_size(1, 1000, 212), (1, 1000));
    }

    #[test]
    fn file_uris_round_trip_like_qt() {
        let path = Path::new(r"C:\Users\a b\사진#1.png");
        let uri = file_uri(path);
        assert_eq!(uri, "file:///C:/Users/a%20b/%EC%82%AC%EC%A7%84%231.png");
        assert_eq!(path_from_target(&uri), Some(PathBuf::from(r"C:\Users\a b\사진#1.png")));
        assert_eq!(file_uri(Path::new(r"\\server\share\x.png")), "file://server/share/x.png");
        assert_eq!(path_from_target("file://server/share/x.png"), Some(PathBuf::from(r"\\server\share\x.png")));
        assert_eq!(path_from_target("FILE:///D:/x.jpg"), Some(PathBuf::from(r"D:\x.jpg")));
        assert_eq!(path_from_target(r"C:\x.png"), Some(PathBuf::from(r"C:\x.png")));
    }

    #[test]
    fn remote_and_relative_targets_are_not_read() {
        for target in ["https://example.com/a.png", "a.png", "./a.png", "file:///relative", "file:///C:/bad%zz"] {
            assert_eq!(path_from_target(target), None, "{target}");
        }
    }

    #[test]
    fn references_match_qt_insertion_text() {
        let text = references(&[PathBuf::from(r"C:\a b.png"), PathBuf::from(r"D:\c.jpg")], "이미지");
        assert_eq!(text, "\r\n\r\n![이미지](<file:///C:/a%20b.png>)\r\n\r\n![이미지](<file:///D:/c.jpg>)\r\n\r\n");
    }

    #[test]
    fn decodes_png_blending_alpha_over_background() {
        let dir = temp("png");
        let path = dir.0.join("반투명 그림.png");
        std::fs::write(&path, hex(PNG_3X2_HALF_RED)).unwrap();
        assert!(is_supported_file(&path));
        let image = load(&file_uri(&path), 200, 96, 0x00ff_ffff).unwrap();
        assert_eq!((image.width, image.height, image.pixel_width, image.pixel_height), (3, 2, 3, 2));
        assert_eq!(&image.data[..12], &[40, 0, 0, 0, 3, 0, 0, 0, 2, 0, 0, 0]);
        assert_eq!(image.data.len(), 40 + 12 * 2);
        // 첫 화소(BGR): 빨강 50%를 흰 배경에 합성 → 파랑·초록 약 127.
        let (b, g, r) = (image.data[40], image.data[41], image.data[42]);
        assert!(r == 255 && (120..=135).contains(&g) && (120..=135).contains(&b), "{r} {g} {b}");
        // 두 번째 호출은 캐시에서 같은 값을 돌려준다.
        assert_eq!(load(&file_uri(&path), 200, 96, 0x00ff_ffff).unwrap().data, image.data);
    }

    #[test]
    fn scales_down_to_width_and_keeps_hidpi_detail() {
        let dir = temp("scale");
        let path = dir.0.join("wide.bmp");
        let (width, height) = (40u32, 10u32);
        let row = (width * 3).div_ceil(4) * 4;
        let mut bmp = b"BM".to_vec();
        bmp.extend((54 + row * height).to_le_bytes());
        bmp.extend([0u8; 4]);
        bmp.extend(54u32.to_le_bytes());
        for value in [40u32, width, height] {
            bmp.extend(value.to_le_bytes());
        }
        bmp.extend(1u16.to_le_bytes());
        bmp.extend(24u16.to_le_bytes());
        bmp.extend([0u8; 24]);
        bmp.resize(54 + (row * height) as usize, 0x40);
        std::fs::write(&path, bmp).unwrap();
        let image = load(path.to_str().unwrap(), 20, 192, 0).unwrap();
        assert_eq!((image.width, image.height), (20, 5));
        assert_eq!((image.pixel_width, image.pixel_height), (40, 10));
        let normal = load(path.to_str().unwrap(), 20, 96, 0).unwrap();
        assert_eq!((normal.pixel_width, normal.pixel_height), (20, 5));
    }

    #[test]
    fn unreadable_files_fall_back() {
        let dir = temp("bad");
        let path = dir.0.join("t.png");
        std::fs::write(&path, "not an image").unwrap();
        assert!(!is_supported_file(&path));
        assert!(load(path.to_str().unwrap(), 100, 96, 0).is_none());
        assert!(load("file:///C:/definitely/missing.png", 100, 96, 0).is_none());
    }
}
