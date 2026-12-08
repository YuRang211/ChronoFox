//! 시험 메모 파일 저장. 본문·제목·창 기하를 각각 원자 쓰기한다.
//!
//! 본문과 제목이 모두 비면 세 파일을 지운다. 기존 메모의 `save_now()`가 빈 메모를
//! `memo_store.delete` + `forget_open_memo`로 정리하는 것과 같은 결과다.

use std::{
    fs::{self, OpenOptions},
    io::{self, Write},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

/// 기존 메모가 제목 입력란의 안내 문구를 실제 제목으로 저장하지 않도록 거르던 값.
const PLACEHOLDER_TITLE: &str = "제목 없음";

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Paths {
    pub body: PathBuf,
    pub title: PathBuf,
    pub window: PathBuf,
}

impl Paths {
    pub fn new(body: PathBuf) -> Self {
        Self { title: body.with_extension("title.txt"), window: body.with_extension("window.txt"), body }
    }
}

/// 창 기하(물리 px)와 저장 당시 DPI. 다른 배율 모니터에서 열면 크기를 환산한다.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Placement {
    pub x: i32,
    pub y: i32,
    pub width: i32,
    pub height: i32,
    pub dpi: u32,
}

impl Placement {
    pub fn parse(text: &str) -> Option<Self> {
        let values: Vec<i64> = text.split_whitespace().map(str::parse).collect::<Result<_, _>>().ok()?;
        let [x, y, width, height, dpi] = values[..] else {
            return None;
        };
        let fits = |value: i64| i32::try_from(value).ok();
        let placement = Self {
            x: fits(x)?,
            y: fits(y)?,
            width: fits(width)?,
            height: fits(height)?,
            dpi: u32::try_from(dpi).ok().filter(|dpi| (48..=960).contains(dpi))?,
        };
        (placement.width > 0 && placement.height > 0).then_some(placement)
    }

    pub fn format(&self) -> String {
        format!("{} {} {} {} {}", self.x, self.y, self.width, self.height, self.dpi)
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Snapshot {
    pub body: String,
    pub title: String,
    pub placement: Option<Placement>,
}

pub fn write_atomic(path: &Path, bytes: &[u8]) -> io::Result<()> {
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_nanos();
    let temp = path.with_extension(format!("{}.{}.tmp", std::process::id(), nonce));
    let mut file = OpenOptions::new().write(true).create_new(true).open(&temp)?;
    let result = file.write_all(bytes).and_then(|()| file.sync_all());
    drop(file);
    if let Err(error) = result.and_then(|()| fs::rename(&temp, path)) {
        let _ = fs::remove_file(temp);
        return Err(error);
    }
    Ok(())
}

/// 파일이 없으면 빈 문자열. 편집기가 쓰는 CRLF로 바꿔 돌려준다.
pub fn load_text(path: &Path) -> io::Result<String> {
    match fs::read_to_string(path) {
        Ok(text) => Ok(text.replace("\r\n", "\n").replace('\n', "\r\n")),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(String::new()),
        Err(error) => Err(error),
    }
}

pub fn load_placement(path: &Path) -> Option<Placement> {
    Placement::parse(&fs::read_to_string(path).ok()?)
}

pub fn clean_title(title: &str) -> String {
    let title = title.trim();
    if title == PLACEHOLDER_TITLE { String::new() } else { title.to_string() }
}

fn remove_if_present(path: &Path) -> io::Result<()> {
    match fs::remove_file(path) {
        Err(error) if error.kind() != io::ErrorKind::NotFound => Err(error),
        _ => Ok(()),
    }
}

/// 원문을 LF로 정규화해 저장한다. `previous`와 같은 부분은 다시 쓰지 않는다.
pub fn save(paths: &Paths, snapshot: &Snapshot, previous: Option<&Snapshot>) -> io::Result<()> {
    let body = snapshot.body.replace("\r\n", "\n");
    let title = clean_title(&snapshot.title);
    if body.trim().is_empty() && title.is_empty() {
        // 빈 상태로 연 창은 다른 작성자의 저장을 지우면 안 된다. 실제 내용 삭제만 반영한다.
        if previous.is_some_and(|old| old.body.replace("\r\n", "\n") == body && clean_title(&old.title) == title) {
            return Ok(());
        }
        for path in [&paths.body, &paths.title, &paths.window] {
            remove_if_present(path)?;
        }
        return Ok(());
    }
    let changed = |pick: fn(&Snapshot) -> String| previous.is_none_or(|old| pick(old) != pick(snapshot));
    if changed(|s| s.body.replace("\r\n", "\n")) || !paths.body.exists() {
        write_atomic(&paths.body, body.as_bytes())?;
    }
    if changed(|s| clean_title(&s.title)) || title.is_empty() == paths.title.exists() {
        if title.is_empty() {
            remove_if_present(&paths.title)?;
        } else {
            write_atomic(&paths.title, title.as_bytes())?;
        }
    }
    if let Some(placement) = snapshot.placement {
        if previous.is_none_or(|old| old.placement != snapshot.placement) || !paths.window.exists() {
            write_atomic(&paths.window, placement.format().as_bytes())?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    struct TempDir(PathBuf);
    impl Drop for TempDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn temp(name: &str) -> (TempDir, Paths) {
        let dir = std::env::temp_dir().join(format!("cf-memo-store-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let paths = Paths::new(dir.join("memo.txt"));
        (TempDir(dir), paths)
    }

    fn snap(body: &str, title: &str, placement: Option<Placement>) -> Snapshot {
        Snapshot { body: body.into(), title: title.into(), placement }
    }

    const PLACE: Placement = Placement { x: -1200, y: 40, width: 420, height: 390, dpi: 144 };

    #[test]
    fn paths_sit_beside_the_body_file() {
        let paths = Paths::new(PathBuf::from(r"C:\x\memo.txt"));
        assert_eq!(paths.title, PathBuf::from(r"C:\x\memo.title.txt"));
        assert_eq!(paths.window, PathBuf::from(r"C:\x\memo.window.txt"));
    }

    #[test]
    fn saves_lf_body_trimmed_title_and_geometry() {
        let (_dir, paths) = temp("save");
        save(&paths, &snap("a\r\nb", "  제목  ", Some(PLACE)), None).unwrap();
        assert_eq!(fs::read_to_string(&paths.body).unwrap(), "a\nb");
        assert_eq!(fs::read_to_string(&paths.title).unwrap(), "제목");
        assert_eq!(load_placement(&paths.window), Some(PLACE));
        assert_eq!(load_text(&paths.body).unwrap(), "a\r\nb");
    }

    #[test]
    fn clearing_title_removes_its_file_and_placeholder_is_not_a_title() {
        let (_dir, paths) = temp("title");
        let first = snap("body", "t", None);
        save(&paths, &first, None).unwrap();
        save(&paths, &snap("body", "제목 없음", None), Some(&first)).unwrap();
        assert!(!paths.title.exists());
        assert!(paths.body.exists());
    }

    #[test]
    fn empty_body_and_title_delete_every_file() {
        let (_dir, paths) = temp("empty");
        let first = snap("x", "t", Some(PLACE));
        save(&paths, &first, None).unwrap();
        save(&paths, &snap(" \r\n ", "", Some(PLACE)), Some(&first)).unwrap();
        assert!(!paths.body.exists() && !paths.title.exists() && !paths.window.exists());
        // 이미 지워진 상태에서 다시 저장해도 오류가 아니다.
        save(&paths, &snap("", "", None), None).unwrap();
    }

    #[test]
    fn unchanged_empty_snapshot_does_not_delete_another_writers_files() {
        let (_dir, paths) = temp("unchanged-empty");
        let blank = snap("", "", None);
        let authored = snap("new draft in window A", "saved title", Some(PLACE));
        save(&paths, &authored, Some(&blank)).unwrap();
        save(&paths, &snap("", "", Some(PLACE)), Some(&blank)).unwrap();
        assert_eq!(fs::read_to_string(&paths.body).unwrap(), "new draft in window A");
        assert_eq!(fs::read_to_string(&paths.title).unwrap(), "saved title");
        assert_eq!(load_placement(&paths.window), Some(PLACE));
    }

    #[test]
    fn deliberately_clearing_whitespace_still_deletes_the_body() {
        let (_dir, paths) = temp("clear-whitespace");
        fs::write(&paths.body, " \n").unwrap();
        save(&paths, &snap("", "", None), Some(&snap(" \r\n", "", None))).unwrap();
        assert!(!paths.body.exists());
    }

    #[test]
    fn title_only_memo_keeps_an_empty_body_file() {
        let (_dir, paths) = temp("title-only");
        save(&paths, &snap("", "제목만", None), None).unwrap();
        assert_eq!(fs::read_to_string(&paths.body).unwrap(), "");
        assert_eq!(fs::read_to_string(&paths.title).unwrap(), "제목만");
    }

    #[test]
    fn unchanged_parts_are_rewritten_only_when_missing() {
        let (_dir, paths) = temp("skip");
        let first = snap("x", "", Some(PLACE));
        save(&paths, &first, None).unwrap();
        fs::write(&paths.body, "edited elsewhere").unwrap();
        save(&paths, &first, Some(&first)).unwrap();
        assert_eq!(fs::read_to_string(&paths.body).unwrap(), "edited elsewhere");
        fs::remove_file(&paths.window).unwrap();
        save(&paths, &first, Some(&first)).unwrap();
        assert!(paths.window.exists());
    }

    #[test]
    fn placement_parsing_rejects_bad_values() {
        assert_eq!(Placement::parse(" -5 6 300 200 96\n"), Some(Placement { x: -5, y: 6, width: 300, height: 200, dpi: 96 }));
        for text in ["", "1 2 3 4", "1 2 0 4 96", "1 2 3 4 5", "a b c d e", "1 2 3 4 96 7", "1 2 99999999999 4 96"] {
            assert_eq!(Placement::parse(text), None, "{text:?}");
        }
    }

    #[test]
    fn leftover_temp_file_is_not_created_on_success() {
        let (dir, paths) = temp("atomic");
        write_atomic(&paths.body, b"ok").unwrap();
        let names: Vec<_> = fs::read_dir(&dir.0).unwrap().map(|e| e.unwrap().file_name()).collect();
        assert_eq!(names, vec![std::ffi::OsString::from("memo.txt")]);
    }
}
