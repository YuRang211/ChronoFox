//! 편집·보기 칸의 IRichEditOleCallback.
//!
//! - 보기: Rich Edit는 RTF `\pict`를 정적 OLE 개체로 만들며 그 저장소를 `GetNewStorage`로만 얻는다.
//!   콜백이 없으면 그림에서 RTF 읽기가 멈춰 그 뒤 문단까지 사라진다(2026-11-18 스모크에서 확인).
//! - 편집: 줄 간격 때문에 서식 모드로 쓰지만 원문은 평문이다. 붙여넣기·끌어 놓기를 유니코드 텍스트로만
//!   받아 서식·그림이 섞이지 않게 한다(Qt 메모 `setAcceptRichText(False)`와 같음).

use std::{ffi::c_void, ptr::null_mut};
use windows_sys::{
    core::{GUID, HRESULT},
    Win32::{
        Foundation::{E_FAIL, E_NOINTERFACE, E_NOTIMPL, HWND, S_OK},
        System::Com::{
            StructuredStorage::{CreateILockBytesOnHGlobal, StgCreateDocfileOnILockBytes},
            FORMATETC, STGM_CREATE, STGM_READWRITE, STGM_SHARE_EXCLUSIVE,
        },
        UI::WindowsAndMessaging::{SendMessageW, WM_USER},
    },
};

const EM_SETOLECALLBACK: u32 = WM_USER + 70;
const IID_IUNKNOWN: GUID = GUID::from_u128(0x00000000_0000_0000_c000_000000000046);
const IID_IRICHEDITOLECALLBACK: GUID = GUID::from_u128(0x00020d03_0000_0000_c000_000000000046);
pub const CF_UNICODETEXT: u16 = 13;

type This = *mut c_void;

#[repr(C)]
struct Vtbl {
    query_interface: unsafe extern "system" fn(This, *const GUID, *mut *mut c_void) -> HRESULT,
    add_ref: unsafe extern "system" fn(This) -> u32,
    release: unsafe extern "system" fn(This) -> u32,
    get_new_storage: unsafe extern "system" fn(This, *mut *mut c_void) -> HRESULT,
    get_in_place_context: unsafe extern "system" fn(This, *mut c_void, *mut c_void, *mut c_void) -> HRESULT,
    show_container_ui: unsafe extern "system" fn(This, i32) -> HRESULT,
    query_insert_object: unsafe extern "system" fn(This, *mut GUID, *mut c_void, i32) -> HRESULT,
    delete_object: unsafe extern "system" fn(This, *mut c_void) -> HRESULT,
    query_accept_data: unsafe extern "system" fn(This, *mut c_void, *mut u16, u32, i32, *mut c_void) -> HRESULT,
    context_sensitive_help: unsafe extern "system" fn(This, i32) -> HRESULT,
    get_clipboard_data: unsafe extern "system" fn(This, *mut c_void, u32, *mut *mut c_void) -> HRESULT,
    get_drag_drop_effect: unsafe extern "system" fn(This, i32, u32, *mut u32) -> HRESULT,
    get_context_menu: unsafe extern "system" fn(This, u16, *mut c_void, *mut c_void, *mut *mut c_void) -> HRESULT,
}

fn same(a: &GUID, b: &GUID) -> bool {
    a.data1 == b.data1 && a.data2 == b.data2 && a.data3 == b.data3 && a.data4 == b.data4
}

unsafe extern "system" fn query_interface(this: This, iid: *const GUID, out: *mut *mut c_void) -> HRESULT {
    if same(&*iid, &IID_IUNKNOWN) || same(&*iid, &IID_IRICHEDITOLECALLBACK) {
        *out = this;
        S_OK
    } else {
        *out = null_mut();
        E_NOINTERFACE
    }
}

/// 정적 객체라 참조 수를 세지 않는다.
unsafe extern "system" fn add_ref(_: This) -> u32 {
    1
}

unsafe extern "system" fn release(_: This) -> u32 {
    1
}

unsafe extern "system" fn get_new_storage(_: This, storage: *mut *mut c_void) -> HRESULT {
    let mut bytes = null_mut();
    let result = CreateILockBytesOnHGlobal(null_mut(), 1, &mut bytes);
    if result < 0 {
        return result;
    }
    let result = StgCreateDocfileOnILockBytes(bytes, STGM_SHARE_EXCLUSIVE | STGM_CREATE | STGM_READWRITE, 0, storage);
    // 저장소가 ILockBytes 참조를 따로 잡으므로 여기서 만든 참조는 놓는다.
    let vtbl = *(bytes as *const *const [unsafe extern "system" fn(This) -> u32; 3]);
    ((*vtbl)[2])(bytes);
    result
}

unsafe extern "system" fn not_implemented3(_: This, _: *mut c_void, _: *mut c_void, _: *mut c_void) -> HRESULT {
    E_NOTIMPL
}

unsafe extern "system" fn ok_flag(_: This, _: i32) -> HRESULT {
    S_OK
}

unsafe extern "system" fn query_insert_object(_: This, _: *mut GUID, _: *mut c_void, _: i32) -> HRESULT {
    S_OK
}

unsafe extern "system" fn delete_object(_: This, _: *mut c_void) -> HRESULT {
    S_OK
}

unsafe extern "system" fn accept_any(_: This, _: *mut c_void, _: *mut u16, _: u32, _: i32, _: *mut c_void) -> HRESULT {
    S_OK
}

/// 유니코드 텍스트가 있으면 그 형식으로만 받고, 없으면(그림만 있는 클립보드 등) 거부한다.
unsafe extern "system" fn accept_plain_text(_: This, data: *mut c_void, format: *mut u16, _: u32, _: i32, _: *mut c_void) -> HRESULT {
    if data.is_null() || format.is_null() {
        return E_FAIL;
    }
    // IDataObject::QueryGetData는 IUnknown 세 슬롯, GetData, GetDataHere 다음이다.
    type QueryGetData = unsafe extern "system" fn(*mut c_void, *const FORMATETC) -> HRESULT;
    let query: QueryGetData = *(*(data as *const *const QueryGetData)).add(5);
    let wanted = FORMATETC { cfFormat: CF_UNICODETEXT, ptd: null_mut(), dwAspect: 1, lindex: -1, tymed: 1 };
    if query(data, &wanted) != S_OK {
        return E_FAIL;
    }
    *format = CF_UNICODETEXT;
    S_OK
}

unsafe extern "system" fn get_clipboard_data(_: This, _: *mut c_void, _: u32, _: *mut *mut c_void) -> HRESULT {
    E_NOTIMPL
}

unsafe extern "system" fn get_drag_drop_effect(_: This, _: i32, _: u32, _: *mut u32) -> HRESULT {
    E_NOTIMPL
}

unsafe extern "system" fn get_context_menu(_: This, _: u16, _: *mut c_void, _: *mut c_void, menu: *mut *mut c_void) -> HRESULT {
    *menu = null_mut();
    E_NOTIMPL
}

const fn vtbl(query_accept_data: unsafe extern "system" fn(This, *mut c_void, *mut u16, u32, i32, *mut c_void) -> HRESULT) -> Vtbl {
    Vtbl {
        query_interface,
        add_ref,
        release,
        get_new_storage,
        get_in_place_context: not_implemented3,
        show_container_ui: ok_flag,
        query_insert_object,
        delete_object,
        query_accept_data,
        context_sensitive_help: ok_flag,
        get_clipboard_data,
        get_drag_drop_effect,
        get_context_menu,
    }
}

static PREVIEW_VTBL: Vtbl = vtbl(accept_any);
static EDITOR_VTBL: Vtbl = vtbl(accept_plain_text);

struct Callback {
    _vtbl: &'static Vtbl,
}

// SAFETY: 메서드는 Rich Edit가 UI 스레드에서만 부르고 객체는 상태가 없다.
unsafe impl Sync for Callback {}

static PREVIEW: Callback = Callback { _vtbl: &PREVIEW_VTBL };
static EDITOR: Callback = Callback { _vtbl: &EDITOR_VTBL };

pub unsafe fn install_preview(hwnd: HWND) {
    SendMessageW(hwnd, EM_SETOLECALLBACK, 0, (&PREVIEW as *const Callback) as isize);
}

pub unsafe fn install_editor(hwnd: HWND) {
    SendMessageW(hwnd, EM_SETOLECALLBACK, 0, (&EDITOR as *const Callback) as isize);
}
