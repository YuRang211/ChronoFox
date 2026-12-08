use super::*;
use std::{
    os::windows::process::CommandExt,
    process::Command,
    time::{SystemTime, UNIX_EPOCH},
};

struct TempDir(PathBuf);

impl TempDir {
    fn new() -> Self {
        let nonce = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let path = std::env::temp_dir().join(format!("cf-memo-instance-{}-{nonce}", std::process::id()));
        fs::create_dir(&path).unwrap();
        Self(path)
    }
}

impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

struct MutexHandle(HANDLE);

impl MutexHandle {
    fn open(path: &Path) -> (Self, u32) {
        let name = memo_class(path).unwrap();
        let handle = unsafe { CreateMutexW(null(), 0, name.as_ptr()) };
        let error = unsafe { GetLastError() };
        assert!(!handle.is_null(), "CreateMutexW failed: {error}");
        (Self(handle), error)
    }
}

impl Drop for MutexHandle {
    fn drop(&mut self) {
        unsafe {
            CloseHandle(self.0);
        }
    }
}

fn check_in_child(path: &Path, already_exists: bool, directory: Option<&Path>) {
    let output = Command::new(std::env::current_exe().unwrap())
        .args([
            "--exact",
            "instance_tests::mutex_probe_child",
            "--ignored",
            "--nocapture",
        ])
        .env("CF_MEMO_MUTEX_TEST_PATH", path)
        .env("CF_MEMO_MUTEX_TEST_EXISTS", if already_exists { "yes" } else { "no" })
        .current_dir(directory.unwrap_or_else(|| Path::new(".")))
        .creation_flags(0x0800_0000)
        .output()
        .unwrap();
    assert!(
        output.status.success(),
        "alias {path:?}: {}{}",
        String::from_utf8_lossy(&output.stdout),
        String::from_utf8_lossy(&output.stderr)
    );
}

#[test]
#[ignore = "invoked by the parent test while its named mutex is held"]
fn mutex_probe_child() {
    let path = PathBuf::from(std::env::var_os("CF_MEMO_MUTEX_TEST_PATH").unwrap());
    let (_handle, error) = MutexHandle::open(&path);
    assert_eq!(
        error == ERROR_ALREADY_EXISTS,
        std::env::var("CF_MEMO_MUTEX_TEST_EXISTS").unwrap() == "yes"
    );
}

#[test]
fn equivalent_paths_share_single_writer_before_and_after_first_save() {
    let dir = TempDir::new();
    let body = dir.0.join("Memo.txt");
    let canonical_dir = fs::canonicalize(&dir.0).unwrap();
    fs::create_dir(dir.0.join("child")).unwrap();
    let aliases = [
        body.clone(),
        PathBuf::from(body.as_os_str().to_string_lossy().to_uppercase()),
        dir.0.join(".").join("Memo.txt"),
        dir.0.join("child").join("..").join("Memo.txt"),
        canonical_dir.join("Memo.txt"),
    ];
    let (first, error) = MutexHandle::open(&body);
    assert_ne!(error, ERROR_ALREADY_EXISTS);
    assert!(!body.exists(), "opening the mutex must not create the body");
    for alias in &aliases {
        check_in_child(alias, true, None);
    }
    check_in_child(Path::new("Memo.txt"), true, Some(&dir.0));
    fs::write(&body, "first writer").unwrap();
    for alias in &aliases {
        check_in_child(alias, true, None);
    }
    check_in_child(Path::new("Memo.txt"), true, Some(&dir.0));
    assert_eq!(fs::read_to_string(&body).unwrap(), "first writer");
    drop(first);
    check_in_child(&body, false, None);
}

#[test]
fn different_filenames_keep_independent_writers() {
    let dir = TempDir::new();
    let (_first, _) = MutexHandle::open(&dir.0.join("first.txt"));
    check_in_child(&dir.0.join("second.txt"), false, None);
    assert_eq!(fs::read_dir(&dir.0).unwrap().count(), 0);
}

#[test]
fn missing_parent_is_created_without_creating_memo_files() {
    let dir = TempDir::new();
    let parent = dir.0.join("new").join("nested");
    let body = parent.join("memo.txt");
    let (_first, _) = MutexHandle::open(&body);
    assert!(parent.is_dir());
    assert_eq!(fs::read_dir(parent).unwrap().count(), 0);
    check_in_child(&body, true, None);
}

#[test]
fn directory_junction_alias_shares_writer() {
    let dir = TempDir::new();
    let target = dir.0.join("target");
    let alias = dir.0.join("alias");
    fs::create_dir(&target).unwrap();
    let output = Command::new("cmd.exe")
        .args(["/d", "/c", "mklink", "/j"])
        .arg(&alias)
        .arg(&target)
        .creation_flags(0x0800_0000)
        .output()
        .unwrap();
    assert!(output.status.success(), "{}", String::from_utf8_lossy(&output.stderr));
    let (_first, _) = MutexHandle::open(&target.join("memo.txt"));
    check_in_child(&alias.join("memo.txt"), true, None);
    fs::remove_dir(&alias).unwrap();
}
