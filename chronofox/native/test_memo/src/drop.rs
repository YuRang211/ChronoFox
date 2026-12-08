//! 편집·보기 칸의 OLE 끌어 놓기 대상.
//!
//! Rich Edit가 스스로 등록한 대상을 감싼다. 파일 목록(CF_HDROP)은 직접 받아 이미지만
//! 허용하고(기존 메모 `dropped_image_urls`처럼 이미지가 아닌 파일은 거부), 그 밖의 끌기는
//! 원래 Rich Edit 대상으로 넘겨 텍스트 끌어 놓기·선택 이동을 그대로 유지한다.

use std::{
    cell::{Cell, RefCell},
    ffi::c_void,
    path::PathBuf,
    ptr::null_mut,
};
use windows_sys::{
    core::{GUID, HRESULT},
    Win32::{
        Foundation::{E_NOINTERFACE, HWND, POINTL, S_OK},
        System::{
            Com::{FORMATETC, STGMEDIUM},
            Ole::{RegisterDragDrop, ReleaseStgMedium, RevokeDragDrop, CF_HDROP, DROPEFFECT_COPY, DROPEFFECT_NONE},
        },
        UI::{Shell::{DragQueryFileW, HDROP}, WindowsAndMessaging::GetPropW},
    },
};

const IID_IUNKNOWN: GUID = GUID::from_u128(0x00000000_0000_0000_c000_000000000046);
const IID_IDROPTARGET: GUID = GUID::from_u128(0x00000122_0000_0000_c000_000000000046);
const TYMED_HGLOBAL: u32 = 1;
const DVASPECT_CONTENT: u32 = 1;

pub type DropCallback = Box<dyn Fn(&[PathBuf], POINTL)>;

/// IUnknown 다음의 IDropTarget 슬롯. 원래 대상 호출과 자기 vtable이 같은 모양을 쓴다.
#[repr(C)]
struct Vtbl {
    query_interface: unsafe extern "system" fn(*mut c_void, *const GUID, *mut *mut c_void) -> HRESULT,
    add_ref: unsafe extern "system" fn(*mut c_void) -> u32,
    release: unsafe extern "system" fn(*mut c_void) -> u32,
    drag_enter: unsafe extern "system" fn(*mut c_void, *mut c_void, u32, POINTL, *mut u32) -> HRESULT,
    drag_over: unsafe extern "system" fn(*mut c_void, u32, POINTL, *mut u32) -> HRESULT,
    drag_leave: unsafe extern "system" fn(*mut c_void) -> HRESULT,
    drop: unsafe extern "system" fn(*mut c_void, *mut c_void, u32, POINTL, *mut u32) -> HRESULT,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Mode {
    Idle,
    Images,
    Reject,
    Forward,
}

#[repr(C)]
pub struct DropTarget {
    vtbl: *const Vtbl,
    refs: Cell<u32>,
    inner: *mut c_void,
    mode: Cell<Mode>,
    images: RefCell<Vec<PathBuf>>,
    accept: fn(&std::path::Path) -> bool,
    on_drop: DropCallback,
}

static VTBL: Vtbl = Vtbl { query_interface, add_ref, release, drag_enter, drag_over, drag_leave, drop };

unsafe fn inner_vtbl(inner: *mut c_void) -> &'static Vtbl {
    &**(inner as *const *const Vtbl)
}

unsafe extern "system" fn query_interface(this: *mut c_void, iid: *const GUID, out: *mut *mut c_void) -> HRESULT {
    let iid = &*iid;
    let same = |a: &GUID| a.data1 == iid.data1 && a.data2 == iid.data2 && a.data3 == iid.data3 && a.data4 == iid.data4;
    if same(&IID_IUNKNOWN) || same(&IID_IDROPTARGET) {
        add_ref(this);
        *out = this;
        S_OK
    } else {
        *out = null_mut();
        E_NOINTERFACE
    }
}

unsafe extern "system" fn add_ref(this: *mut c_void) -> u32 {
    let target = &*(this as *const DropTarget);
    target.refs.set(target.refs.get() + 1);
    target.refs.get()
}

unsafe extern "system" fn release(this: *mut c_void) -> u32 {
    let target = &*(this as *const DropTarget);
    let refs = target.refs.get() - 1;
    target.refs.set(refs);
    if refs == 0 {
        let target = Box::from_raw(this as *mut DropTarget);
        if !target.inner.is_null() {
            (inner_vtbl(target.inner).release)(target.inner);
        }
    }
    refs
}

/// 파일 목록을 읽는다. 파일 끌기가 아니면 `None`.
unsafe fn dropped_files(data: *mut c_void) -> Option<Vec<PathBuf>> {
    if data.is_null() {
        return None;
    }
    // IDataObject::GetData는 IUnknown 세 슬롯 다음이다.
    type GetData = unsafe extern "system" fn(*mut c_void, *const FORMATETC, *mut STGMEDIUM) -> HRESULT;
    let get_data: GetData = *(*(data as *const *const GetData)).add(3);
    let format = FORMATETC { cfFormat: CF_HDROP, ptd: null_mut(), dwAspect: DVASPECT_CONTENT, lindex: -1, tymed: TYMED_HGLOBAL };
    let mut medium: STGMEDIUM = std::mem::zeroed();
    if get_data(data, &format, &mut medium) != S_OK {
        return None;
    }
    let drop = medium.u.hGlobal as HDROP;
    let count = DragQueryFileW(drop, u32::MAX, null_mut(), 0);
    let mut files = Vec::with_capacity(count as usize);
    for index in 0..count {
        let length = DragQueryFileW(drop, index, null_mut(), 0);
        let mut buffer = vec![0u16; length as usize + 1];
        let copied = DragQueryFileW(drop, index, buffer.as_mut_ptr(), length + 1);
        files.push(PathBuf::from(String::from_utf16_lossy(&buffer[..copied as usize])));
    }
    ReleaseStgMedium(&mut medium);
    Some(files)
}

unsafe fn forward(target: &DropTarget) -> Option<&'static Vtbl> {
    (!target.inner.is_null()).then(|| inner_vtbl(target.inner))
}

unsafe extern "system" fn drag_enter(this: *mut c_void, data: *mut c_void, keys: u32, point: POINTL, effect: *mut u32) -> HRESULT {
    let target = &*(this as *const DropTarget);
    if let Some(files) = dropped_files(data) {
        let images: Vec<PathBuf> = files.into_iter().filter(|path| (target.accept)(path)).collect();
        target.mode.set(if images.is_empty() { Mode::Reject } else { Mode::Images });
        *target.images.borrow_mut() = images;
        *effect = if target.mode.get() == Mode::Images { DROPEFFECT_COPY } else { DROPEFFECT_NONE };
        return S_OK;
    }
    match forward(target) {
        Some(vtbl) => {
            target.mode.set(Mode::Forward);
            (vtbl.drag_enter)(target.inner, data, keys, point, effect)
        }
        None => {
            target.mode.set(Mode::Reject);
            *effect = DROPEFFECT_NONE;
            S_OK
        }
    }
}

unsafe extern "system" fn drag_over(this: *mut c_void, keys: u32, point: POINTL, effect: *mut u32) -> HRESULT {
    let target = &*(this as *const DropTarget);
    match target.mode.get() {
        Mode::Forward => (inner_vtbl(target.inner).drag_over)(target.inner, keys, point, effect),
        Mode::Images => {
            *effect = DROPEFFECT_COPY;
            S_OK
        }
        _ => {
            *effect = DROPEFFECT_NONE;
            S_OK
        }
    }
}

unsafe extern "system" fn drag_leave(this: *mut c_void) -> HRESULT {
    let target = &*(this as *const DropTarget);
    let mode = target.mode.replace(Mode::Idle);
    target.images.borrow_mut().clear();
    if mode == Mode::Forward {
        return (inner_vtbl(target.inner).drag_leave)(target.inner);
    }
    S_OK
}

unsafe extern "system" fn drop(this: *mut c_void, data: *mut c_void, keys: u32, point: POINTL, effect: *mut u32) -> HRESULT {
    let target = &*(this as *const DropTarget);
    match target.mode.replace(Mode::Idle) {
        Mode::Forward => (inner_vtbl(target.inner).drop)(target.inner, data, keys, point, effect),
        Mode::Images => {
            let images = std::mem::take(&mut *target.images.borrow_mut());
            *effect = DROPEFFECT_COPY;
            (target.on_drop)(&images, point);
            S_OK
        }
        _ => {
            *effect = DROPEFFECT_NONE;
            S_OK
        }
    }
}

fn new_target(inner: *mut c_void, accept: fn(&std::path::Path) -> bool, on_drop: DropCallback) -> *mut c_void {
    Box::into_raw(Box::new(DropTarget {
        vtbl: &VTBL,
        refs: Cell::new(1),
        inner,
        mode: Cell::new(Mode::Idle),
        images: RefCell::new(Vec::new()),
        accept,
        on_drop,
    }))
    .cast()
}

/// Rich Edit의 대상을 감싼 새 대상을 등록한다. 창이 사라지기 전에 `revoke`해야 한다.
pub unsafe fn install(hwnd: HWND, accept: fn(&std::path::Path) -> bool, on_drop: DropCallback) -> bool {
    let name: Vec<u16> = "OleDropTargetInterface\0".encode_utf16().collect();
    let inner = GetPropW(hwnd, name.as_ptr());
    if !inner.is_null() {
        // RevokeDragDrop이 등록 참조를 놓으므로 감싸는 동안 쓸 참조를 먼저 잡는다.
        (inner_vtbl(inner).add_ref)(inner);
        RevokeDragDrop(hwnd);
    }
    let target = new_target(inner, accept, on_drop);
    let ok = RegisterDragDrop(hwnd, target) == S_OK;
    release(target);
    ok
}

pub unsafe fn revoke(hwnd: HWND) {
    RevokeDragDrop(hwnd);
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::rc::Rc;
    use windows_sys::Win32::{
        Foundation::HGLOBAL,
        System::Memory::{GlobalAlloc, GlobalLock, GlobalUnlock, GMEM_MOVEABLE},
    };

    /// GetData만 구현한 가짜 IDataObject. `files`가 없으면 파일 끌기가 아니다.
    #[repr(C)]
    struct FakeData {
        vtbl: *const [Option<GetData>; 4],
        files: Option<Vec<String>>,
    }

    type GetData = unsafe extern "system" fn(*mut c_void, *const FORMATETC, *mut STGMEDIUM) -> HRESULT;

    unsafe extern "system" fn fake_get_data(this: *mut c_void, format: *const FORMATETC, medium: *mut STGMEDIUM) -> HRESULT {
        let fake = &*(this as *const FakeData);
        let (Some(files), CF_HDROP) = (&fake.files, (*format).cfFormat) else {
            return -2147221404; // DV_E_FORMATETC
        };
        let mut wide: Vec<u16> = files.iter().flat_map(|f| f.encode_utf16().chain([0])).collect();
        wide.push(0);
        let header = 20usize; // DROPFILES
        let global: HGLOBAL = GlobalAlloc(GMEM_MOVEABLE, header + wide.len() * 2);
        let base = GlobalLock(global) as *mut u8;
        std::ptr::write_bytes(base, 0, header);
        *(base as *mut u32) = header as u32;
        *(base.add(16) as *mut u32) = 1; // fWide
        std::ptr::copy_nonoverlapping(wide.as_ptr() as *const u8, base.add(header), wide.len() * 2);
        GlobalUnlock(global);
        (*medium).tymed = TYMED_HGLOBAL;
        (*medium).u.hGlobal = global;
        (*medium).pUnkForRelease = null_mut();
        S_OK
    }

    fn fake(files: Option<&[&str]>) -> FakeData {
        static FAKE_VTBL: [Option<GetData>; 4] = [None, None, None, Some(fake_get_data)];
        FakeData { vtbl: &FAKE_VTBL, files: files.map(|f| f.iter().map(|s| s.to_string()).collect()) }
    }

    fn accept_png(path: &std::path::Path) -> bool {
        path.extension().is_some_and(|e| e == "png")
    }

    #[test]
    fn image_files_are_accepted_and_others_rejected() {
        let seen: Rc<RefCell<Vec<(Vec<PathBuf>, i32)>>> = Rc::default();
        let log = seen.clone();
        let target = new_target(null_mut(), accept_png, Box::new(move |files, point| log.borrow_mut().push((files.to_vec(), point.x))));
        let point = POINTL { x: 7, y: 9 };
        unsafe {
            let mut data = fake(Some(&[r"C:\a.png", r"C:\b.txt"]));
            let mut effect = 7;
            assert_eq!(drag_enter(target, (&mut data as *mut FakeData).cast(), 0, point, &mut effect), S_OK);
            assert_eq!(effect, DROPEFFECT_COPY);
            drag_over(target, 0, point, &mut effect);
            assert_eq!(effect, DROPEFFECT_COPY);
            drop(target, (&mut data as *mut FakeData).cast(), 0, point, &mut effect);
            assert_eq!(*seen.borrow(), vec![(vec![PathBuf::from(r"C:\a.png")], 7)]);

            let mut text_files = fake(Some(&[r"C:\only.txt"]));
            drag_enter(target, (&mut text_files as *mut FakeData).cast(), 0, point, &mut effect);
            assert_eq!(effect, DROPEFFECT_NONE);
            drop(target, (&mut text_files as *mut FakeData).cast(), 0, point, &mut effect);
            assert_eq!(seen.borrow().len(), 1);

            // 원래 대상이 없으면 텍스트 끌기는 받지 않는다.
            let mut text = fake(None);
            drag_enter(target, (&mut text as *mut FakeData).cast(), 0, point, &mut effect);
            assert_eq!(effect, DROPEFFECT_NONE);
            drag_leave(target);
            assert_eq!(release(target), 0);
        }
    }
}
